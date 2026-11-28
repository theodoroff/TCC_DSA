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
from .domain.enums import StatusChamado, StatusCobranca, StatusEscrow, StatusNota, TipoNota
from .gateway import ErroGateway, Evento, Gateway
from .services import RegraNegocio, obter

ENVIAVEIS = {StatusCobranca.AGUARDANDO_ENVIO, StatusCobranca.ERRO_ENVIO}

# Transições aceitas a partir de cada status. Webhooks chegam fora de ordem e repetidos:
# um VENCIDA atrasado nunca desfaz um PAGA, mas um chargeback sobre PAGA é aceito.
_ABERTA = {StatusCobranca.CONFIRMADA, StatusCobranca.PAGA, StatusCobranca.VENCIDA,
           StatusCobranca.CONTESTADA, StatusCobranca.ESTORNADA, StatusCobranca.CANCELADA}
TRANSICOES = {
    StatusCobranca.PENDENTE: _ABERTA,
    StatusCobranca.VENCIDA: _ABERTA - {StatusCobranca.VENCIDA},
    StatusCobranca.CONFIRMADA: {StatusCobranca.PAGA, StatusCobranca.CONTESTADA, StatusCobranca.ESTORNADA},
    StatusCobranca.PAGA: {StatusCobranca.CONTESTADA, StatusCobranca.ESTORNADA},
    StatusCobranca.CONTESTADA: {StatusCobranca.PAGA, StatusCobranca.ESTORNADA},
}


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
        try:
            divisao = plano.montar(itens, gw.carteira_escrow)
        except ValueError as e:
            raise ErroGateway(str(e)) from e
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


def processar_evento(session: Session, evento: Evento, agora: datetime, gw: Gateway | None = None) -> str:
    """Aplica um evento do gateway uma única vez. Retorna o que foi feito, para o log."""
    if session.get(m.EventoGateway, evento.id):
        return "repetido"
    session.add(m.EventoGateway(id=evento.id, tipo=evento.tipo, recurso_id=evento.recurso_id, recebido_em=agora))

    if evento.tipo == "TRANSFERENCIA":
        pagamento = session.scalar(select(m.Pagamento).where(m.Pagamento.transferencia_id == evento.recurso_id))
        resultado = "ignorado"
        if pagamento and evento.transferencia_falhou:
            # Volta para a fila: o job diário tenta de novo.
            pagamento.transferencia_id, pagamento.transferencia_erro = None, evento.mensagem
            resultado = "transferencia_reaberta"
        elif pagamento:
            resultado = "transferencia_confirmada"
        session.commit()
        return resultado

    if evento.tipo == "NOTA":
        resultado = _aplicar_nota(session, evento, agora)
        session.commit()
        return resultado

    cobranca = session.scalar(select(m.Cobranca).where(m.Cobranca.gateway_id == evento.recurso_id))
    if cobranca is None:
        session.commit()
        return "ignorado"  # cobrança criada fora da gridT
    if evento.tipo == "ALERTA_COBRANCA":
        cobranca.erro = evento.mensagem
        resultado = "alerta"
    elif evento.status in TRANSICOES.get(cobranca.status, set()):
        cobranca.status = evento.status
        if evento.status == StatusCobranca.PAGA and cobranca.paga_em is None:
            cobranca.paga_em = agora
        resultado = "atualizado"
    else:
        resultado = "fora_de_ordem"
    session.commit()
    if cobranca.status == StatusCobranca.PAGA and gw is not None:
        gerar_notas(session, gw, cobranca, agora)
    return resultado


# ---------- Notas fiscais ----------
#
# Cada cobrança paga gera uma nota da gridT (soma das taxas) e uma por técnico (soma do que é
# dele: repasse + retenção). A soma das notas é o valor pago pelo cliente, e a gridT só é
# tributada sobre a própria taxa (PRD, risco 2).
#
# A nota do técnico é emitida por ele no Emissor Nacional de NFS-e e informada no app: emitir
# em nome da subconta dele pela API exige operação BaaS aprovada pelo Asaas.

CODIGO_SERVICO_TECNICO = "14.01"  # LC 116: manutenção e conservação de máquinas e equipamentos. Confirmar com a contabilidade.


def gerar_notas(session: Session, gw: Gateway, cobranca: m.Cobranca, agora: datetime) -> list[m.NotaFiscal]:
    if cobranca.notas:
        return cobranca.notas  # idempotente: o webhook de pagamento pode chegar repetido
    ordens = ", ".join(f"#{p.chamado_id}" for p in cobranca.pagamentos)
    taxa = sum(p.taxa_plataforma for p in cobranca.pagamentos)
    plataforma = m.NotaFiscal(
        cobranca=cobranca, tipo=TipoNota.PLATAFORMA, valor_centavos=taxa, criada_em=agora,
        status=StatusNota.AGUARDANDO_EMISSAO,
        descricao=f"Intermediação de serviços de manutenção técnica pela plataforma gridT. OS {ordens}.",
    )
    session.add(plataforma)
    por_tecnico: dict[int, list[m.Pagamento]] = {}
    for p in cobranca.pagamentos:
        por_tecnico.setdefault(p.tecnico_id, []).append(p)
    for tecnico_id, pags in por_tecnico.items():
        session.add(m.NotaFiscal(
            cobranca=cobranca, tipo=TipoNota.SERVICO, tecnico_id=tecnico_id, criada_em=agora,
            valor_centavos=sum(p.repasse_tecnico for p in pags), status=StatusNota.AGUARDANDO_EMISSAO,
            descricao="Manutenção técnica: " + "; ".join(
                f"OS #{p.chamado_id} {p.chamado.ativo.descricao} ({p.chamado.ativo.filial})" for p in pags),
        ))
    session.commit()
    emitir_nota_plataforma(session, gw, plataforma, agora)
    return cobranca.notas


def emitir_nota_plataforma(session: Session, gw: Gateway, nota: m.NotaFiscal, agora: datetime) -> m.NotaFiscal:
    if nota.tipo != TipoNota.PLATAFORMA:
        raise RegraNegocio("A nota do técnico é emitida por ele")
    if nota.status not in {StatusNota.AGUARDANDO_EMISSAO, StatusNota.SEM_CONFIGURACAO,
                           StatusNota.ERRO_ENVIO, StatusNota.ERRO}:
        raise RegraNegocio(f"Nota já enviada (status {nota.status.value})")
    if getattr(gw, "fiscal", None) is None:
        nota.status, nota.erro = StatusNota.SEM_CONFIGURACAO, "Configure os dados fiscais da gridT (GRIDT_NF_*)"
        session.commit()
        return nota
    cobranca = nota.cobranca
    try:
        agendada = gw.emitir_nota(
            cobranca.cliente.gateway_cliente_id, nota.valor_centavos, nota.descricao,
            f"Referente à cobrança {cobranca.referencia}. O serviço técnico é faturado pelo(s) técnico(s) em nota própria.",
            f"NF-{nota.id}", agora.date(),
        )
    except ErroGateway as e:
        nota.status, nota.erro = StatusNota.ERRO_ENVIO, str(e)
        session.commit()
        return nota
    nota.gateway_id, nota.status, nota.erro = agendada.id, agendada.status, None
    session.commit()
    return nota


def _aplicar_nota(session: Session, evento: Evento, agora: datetime) -> str:
    nota = session.scalar(select(m.NotaFiscal).where(m.NotaFiscal.gateway_id == evento.recurso_id))
    if nota is None:
        return "ignorado"
    if nota.status in {StatusNota.AUTORIZADA, StatusNota.CANCELADA} and evento.status_nota != StatusNota.CANCELADA:
        return "fora_de_ordem"
    nota.status = evento.status_nota
    if evento.status_nota == StatusNota.AUTORIZADA:
        nota.numero, nota.pdf_url, nota.emitida_em, nota.erro = evento.numero, evento.pdf_url, agora, None
    elif evento.status_nota == StatusNota.ERRO:
        nota.erro = evento.mensagem or "Erro na emissão pela prefeitura"
    return "nota_atualizada"


def informar_nota_tecnico(session: Session, nota_id: int, tecnico_id: int, numero: str,
                          chave_acesso: str | None, agora: datetime) -> m.NotaFiscal:
    nota = obter(session, m.NotaFiscal, nota_id)
    if nota.tipo != TipoNota.SERVICO or nota.tecnico_id != tecnico_id:
        raise RegraNegocio("Nota de outro emitente", 403)
    if nota.status == StatusNota.CANCELADA:
        raise RegraNegocio("Nota cancelada")
    nota.numero, nota.chave_acesso = numero, chave_acesso
    nota.status, nota.emitida_em, nota.erro = StatusNota.AUTORIZADA, agora, None
    session.commit()
    return nota


def _nota_do_tecnico_emitida(p: m.Pagamento) -> bool:
    cobranca = p.cobranca
    return cobranca is not None and any(
        n.tipo == TipoNota.SERVICO and n.tecnico_id == p.tecnico_id and n.status == StatusNota.AUTORIZADA
        for n in cobranca.notas
    )


def movimentar_escrow(session: Session, gw: Gateway) -> dict:
    """Transfere da subconta de escrow o que já pode sair. Só mexe em dinheiro que entrou de fato."""
    feitas, erros = 0, 0

    def transferir(pagamento: m.Pagamento, carteira: str | None, valor: int):
        nonlocal feitas, erros
        if not carteira:
            pagamento.transferencia_erro = "Técnico sem conta de recebimento"
            erros += 1
            return
        try:
            pagamento.transferencia_id = gw.transferir_do_escrow(carteira, valor, f"gridT-PG-{pagamento.id}")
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
            if (p.status_escrow == StatusEscrow.LIBERADO and p.retencao_escrow > 0 and _paga(p)
                    and _nota_do_tecnico_emitida(p)):
                transferir(p, chamado.tecnico.carteira_id, p.retencao_escrow)
        elif p.repasse_tecnico > 0:
            # Reatendimento por outro técnico: recebe a retenção do original, se ela entrou.
            original = obter(session, m.Chamado, chamado.garantia_de_id).pagamento
            if _paga(original):
                transferir(p, chamado.tecnico.carteira_id, p.repasse_tecnico)
    return {"transferencias_feitas": feitas, "transferencias_com_erro": erros}


def _paga(p: m.Pagamento) -> bool:
    return p.cobranca is not None and p.cobranca.status == StatusCobranca.PAGA

