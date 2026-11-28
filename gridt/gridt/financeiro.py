"""Cobrança, conciliação e movimentação do escrow através do gateway.

Princípio: nenhuma falha do gateway desfaz uma OS. Se o envio falhar, a cobrança fica em
ERRO_ENVIO com o motivo e pode ser reenviada; transferências que falham ficam pendentes e
voltam a ser tentadas na próxima rodada do job diário.
"""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models as m
from .domain import cobranca as plano
from .domain.enums import StatusChamado, StatusCobranca, StatusEscrow
from .gateway import ErroGateway, EventoPagamento, Gateway
from .services import RegraNegocio, obter

ENVIAVEIS = {StatusCobranca.AGUARDANDO_ENVIO, StatusCobranca.ERRO_ENVIO}
# Um webhook atrasado nunca faz a cobrança "voltar" (ex.: VENCIDA chegando depois de PAGA).
FINAIS = {StatusCobranca.PAGA, StatusCobranca.ESTORNADA, StatusCobranca.CANCELADA}


def _nova_cobranca(session, cliente, pagamentos, referencia, descricao, vencimento, agora) -> m.Cobranca:
    cobranca = m.Cobranca(
        cliente=cliente,
        referencia=referencia,
        descricao=descricao,
        valor_centavos=sum(p.valor_cliente for p in pagamentos),
        vencimento=vencimento,
        status=StatusCobranca.AGUARDANDO_ENVIO,
        criada_em=agora,
    )
    cobranca.pagamentos.extend(pagamentos)
    session.add(cobranca)
    session.commit()
    return cobranca


def cobrar_os(session: Session, gw: Gateway, chamado: m.Chamado, agora: datetime) -> m.Cobranca | None:
    """Cobrança avulsa logo após a conclusão. Clientes com fatura consolidada esperam o fechamento do mês."""
    pagamento = chamado.pagamento
    cliente = chamado.ativo.cliente
    if pagamento is None or pagamento.valor_cliente == 0 or cliente.faturamento_consolidado:
        return None
    cobranca = _nova_cobranca(
        session, cliente, [pagamento], f"OS-{chamado.id}",
        f"gridT · OS #{chamado.id} · {chamado.ativo.descricao} ({chamado.ativo.filial})",
        agora.date() + timedelta(days=gw.dias_vencimento), agora,
    )
    return enviar(session, gw, cobranca)


def fechar_mes(session: Session, gw: Gateway, cliente_id: int, ano: int, mes: int, agora: datetime) -> m.Cobranca:
    cliente = obter(session, m.Cliente, cliente_id)
    inicio = datetime(ano, mes, 1)
    fim = datetime(ano + (mes == 12), mes % 12 + 1, 1)
    pagamentos = session.scalars(
        select(m.Pagamento).join(m.Chamado).join(m.Ativo).where(
            m.Ativo.cliente_id == cliente_id,
            m.Chamado.status == StatusChamado.CONCLUIDO,
            m.Chamado.concluido_em >= inicio,
            m.Chamado.concluido_em < fim,
            m.Pagamento.valor_cliente > 0,
            m.Pagamento.cobranca_id.is_(None),
        )
    ).all()
    if not pagamentos:
        raise RegraNegocio("Nenhuma OS a faturar neste mês")
    referencia = f"FATURA-{cliente_id}-{ano}-{mes:02d}"
    if session.scalar(select(m.Cobranca).where(m.Cobranca.referencia == referencia)):
        referencia += f"-{agora:%d%H%M%S}"  # OS concluída depois do fechamento entra numa fatura complementar
    cobranca = _nova_cobranca(
        session, cliente, list(pagamentos), referencia,
        f"gridT · Fatura {mes:02d}/{ano} · {len(pagamentos)} {'ordem' if len(pagamentos) == 1 else 'ordens'} de serviço",
        agora.date() + timedelta(days=gw.dias_vencimento), agora,
    )
    return enviar(session, gw, cobranca)


def enviar(session: Session, gw: Gateway, cobranca: m.Cobranca) -> m.Cobranca:
    if cobranca.status not in ENVIAVEIS:
        raise RegraNegocio(f"Cobrança já enviada (status {cobranca.status.value})")
    try:
        sem_conta = sorted({p.chamado.tecnico.nome for p in cobranca.pagamentos if not p.chamado.tecnico.carteira_id})
        if sem_conta:
            raise ErroGateway(f"Técnico sem conta de recebimento: {', '.join(sem_conta)}")
        cliente = cobranca.cliente
        if not cliente.gateway_cliente_id:
            gestor = next((s for s in cliente.solicitantes if s.limite_centavos is None), None)
            email = session.scalar(select(m.Usuario.email).where(m.Usuario.solicitante_id == gestor.id)) if gestor else None
            cliente.gateway_cliente_id = gw.criar_cliente(cliente.razao_social, cliente.cnpj, email, f"CLIENTE-{cliente.id}")
            session.commit()

        itens = [plano.ItemCobranca(p.chamado.tecnico.carteira_id, p.valor_cliente, p.repasse_imediato, p.retencao_escrow)
                 for p in cobranca.pagamentos]
        divisao = plano.montar(itens, gw.carteira_escrow)
        criada = gw.criar_cobranca(cliente.gateway_cliente_id, divisao.valor_total, cobranca.vencimento,
                                   cobranca.descricao, cobranca.referencia, divisao.destinos)
    except ErroGateway as e:
        cobranca.status, cobranca.erro = StatusCobranca.ERRO_ENVIO, str(e)
        session.commit()
        return cobranca

    cobranca.gateway_id, cobranca.link_pagamento = criada.id, criada.link
    cobranca.status, cobranca.erro = criada.status, None
    session.commit()
    return cobranca


def aplicar_evento(session: Session, evento: EventoPagamento, agora: datetime) -> m.Cobranca | None:
    cobranca = session.scalar(select(m.Cobranca).where(m.Cobranca.gateway_id == evento.cobranca_gateway_id))
    if cobranca is None:
        return None  # cobrança criada fora da gridT: ignorar
    estorno_de_paga = cobranca.status == StatusCobranca.PAGA and evento.status == StatusCobranca.ESTORNADA
    if cobranca.status in FINAIS and not estorno_de_paga:
        return cobranca
    cobranca.status = evento.status
    if evento.status == StatusCobranca.PAGA:
        cobranca.paga_em = agora
    session.commit()
    return cobranca


def movimentar_escrow(session: Session, gw: Gateway) -> dict:
    """Transfere da subconta de escrow o que já pode sair. Só mexe em dinheiro que entrou de fato."""
    feitas, erros = 0, 0

    def transferir(pagamento: m.Pagamento, carteira: str | None, valor: int, descricao: str):
        nonlocal feitas, erros
        if not carteira:
            pagamento.transferencia_erro = "Técnico sem conta de recebimento"
            erros += 1
            return
        try:
            pagamento.transferencia_id = gw.transferir_do_escrow(carteira, valor, descricao)
            pagamento.transferencia_erro = None
            feitas += 1
        except ErroGateway as e:
            pagamento.transferencia_erro = str(e)
            erros += 1
        session.commit()  # uma transferência feita nunca se perde por erro na seguinte

    pendentes = session.scalars(select(m.Pagamento).where(m.Pagamento.transferencia_id.is_(None))).all()
    for p in pendentes:
        chamado = p.chamado
        if chamado.garantia_de_id is None:
            # Liberação da retenção ao próprio técnico após 90 dias sem reatendimento.
            if p.status_escrow == StatusEscrow.LIBERADO and p.retencao_escrow > 0 and _paga(p):
                transferir(p, chamado.tecnico.carteira_id, p.retencao_escrow,
                           f"gridT · liberação da garantia da OS #{chamado.id}")
        elif p.repasse_tecnico > 0:
            # Reatendimento por outro técnico: recebe a retenção do original, se ela entrou.
            original = obter(session, m.Chamado, chamado.garantia_de_id).pagamento
            if _paga(original):
                transferir(p, chamado.tecnico.carteira_id, p.repasse_tecnico,
                           f"gridT · reatendimento em garantia da OS #{original.chamado_id}")
    return {"transferencias_feitas": feitas, "transferencias_com_erro": erros}


def _paga(p: m.Pagamento) -> bool:
    return p.cobranca is not None and p.cobranca.status == StatusCobranca.PAGA

