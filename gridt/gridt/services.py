"""Casos de uso: orquestram as regras de domínio sobre o banco."""

import secrets
from dataclasses import asdict
from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import gateway
from . import models as m
from .domain import compliance, matching, payments, pricing
from .domain.enums import Categoria, StatusChamado, StatusEscrow, TipoEvidencia
from .domain.geo import distancia_km

RAIO_CHECKIN_KM = 0.3
TOLERANCIA_FOTO = timedelta(minutes=15)
RELOGIO_ADIANTADO = timedelta(minutes=2)  # celular com relógio um pouco à frente do servidor


class RegraNegocio(Exception):
    def __init__(self, mensagem: str, status: int = 409):
        super().__init__(mensagem)
        self.mensagem, self.status = mensagem, status


def obter(session: Session, modelo, id_: int):
    obj = session.get(modelo, id_)
    if obj is None:
        raise RegraNegocio(f"{modelo.__name__} {id_} não encontrado", 404)
    return obj


# ---------- Técnicos ----------

def pendencias_tecnico(tecnico: m.Tecnico, categoria: Categoria, hoje: date) -> list[str]:
    certs = [compliance.CertificacaoValida(c.tipo, c.validade) for c in tecnico.certificacoes]
    faltas = compliance.pendencias(tecnico.cnpj, certs, categoria, hoje)
    if gateway.configurado() and not tecnico.carteira_id:
        faltas.append("Conta de recebimento não cadastrada")
    return faltas


def categorias_homologadas(tecnico: m.Tecnico, hoje: date) -> frozenset[Categoria]:
    return frozenset(
        Categoria(c) for c in tecnico.categorias if not pendencias_tecnico(tecnico, Categoria(c), hoje)
    )


def _tecnicos_para_match(session: Session, hoje: date) -> list[matching.TecnicoDisponivel]:
    query = select(m.Tecnico).where(m.Tecnico.disponivel, m.Tecnico.lat.is_not(None))
    return [
        matching.TecnicoDisponivel(
            id=t.id,
            lat=t.lat,
            lng=t.lng,
            categorias_homologadas=categorias_homologadas(t, hoje),
            disponivel=t.disponivel,
            parceiro_ancora=t.parceiro_ancora,
        )
        for t in session.scalars(query)
    ]


# ---------- Abertura e match ----------

def _rodar_match(session: Session, chamado: m.Chamado, agora: datetime) -> matching.ResultadoMatch:
    ativo = chamado.ativo
    tecnico_garantia = None
    if chamado.garantia_de_id:
        tecnico_garantia = obter(session, m.Chamado, chamado.garantia_de_id).tecnico_id
    return matching.encontrar(
        ativo.categoria,
        chamado.urgencia,
        ativo.lat,
        ativo.lng,
        _tecnicos_para_match(session, agora.date()),
        tecnico_garantia_id=tecnico_garantia,
    )


def _publicar_ofertas(session: Session, chamado: m.Chamado, resultado: matching.ResultadoMatch):
    ja_ofertados = {o.tecnico_id for o in chamado.ofertas}
    for c in resultado.candidatos:
        if c.tecnico_id not in ja_ofertados:
            chamado.ofertas.append(m.Oferta(tecnico_id=c.tecnico_id, distancia_km=round(c.distancia_km, 2)))
    chamado.nivel_contingencia = int(resultado.nivel)
    chamado.suporte_remoto = not resultado.candidatos
    chamado.status = StatusChamado.ABERTO


def cotar(session: Session, dados, solicitante: m.Solicitante, agora: datetime) -> dict:
    """Preço e cobertura de rede para um chamado, sem criá-lo."""
    ativo = obter(session, m.Ativo, dados.ativo_id)
    if ativo.cliente_id != solicitante.cliente_id:
        raise RegraNegocio("Ativo não pertence ao cliente do solicitante", 422)
    resultado = matching.encontrar(
        ativo.categoria, dados.urgencia, ativo.lat, ativo.lng, _tecnicos_para_match(session, agora.date())
    )
    mais_perto = resultado.candidatos[0].distancia_km if resultado.candidatos else 0.0
    preco = pricing.calcular_preco(
        ativo.categoria, dados.complexidade, dados.urgencia, agora, mais_perto, resultado.bonus_pct
    )
    limite = solicitante.limite_centavos
    return {
        "preco_centavos": preco.total,
        "detalhe_preco": asdict(preco),
        "nivel_contingencia": int(resultado.nivel),
        "tecnicos_disponiveis": len(resultado.candidatos),
        "distancia_km_mais_proximo": round(mais_perto, 1) if resultado.candidatos else None,
        "precisa_aprovacao": limite is not None and preco.total > limite,
    }


def abrir_chamado(session: Session, dados, solicitante: m.Solicitante, agora: datetime) -> m.Chamado:
    ativo = obter(session, m.Ativo, dados.ativo_id)
    if ativo.cliente_id != solicitante.cliente_id:
        raise RegraNegocio("Ativo não pertence ao cliente do solicitante", 422)

    chamado = m.Chamado(
        ativo=ativo,
        solicitante=solicitante,
        urgencia=dados.urgencia,
        complexidade=dados.complexidade,
        descricao=dados.descricao,
        status=StatusChamado.ABERTO,
        preco_centavos=0,
        otp=f"{secrets.randbelow(10**6):06d}",
        aberto_em=agora,
    )
    session.add(chamado)
    resultado = _rodar_match(session, chamado, agora)

    mais_perto = resultado.candidatos[0].distancia_km if resultado.candidatos else 0.0
    preco = pricing.calcular_preco(
        ativo.categoria, dados.complexidade, dados.urgencia, agora, mais_perto, resultado.bonus_pct
    )
    chamado.preco_centavos = preco.total
    chamado.detalhe_preco = asdict(preco)

    limite = solicitante.limite_centavos
    if limite is not None and preco.total > limite:
        chamado.status = StatusChamado.AGUARDANDO_APROVACAO
        chamado.nivel_contingencia = int(resultado.nivel)
    else:
        _publicar_ofertas(session, chamado, resultado)
    session.commit()
    return chamado


def aprovar_chamado(session: Session, chamado_id: int, aprovador: m.Solicitante, agora: datetime) -> m.Chamado:
    chamado = obter(session, m.Chamado, chamado_id)
    if chamado.status != StatusChamado.AGUARDANDO_APROVACAO:
        raise RegraNegocio("Chamado não está aguardando aprovação")
    if aprovador.cliente_id != chamado.solicitante.cliente_id:
        raise RegraNegocio("Aprovador é de outro cliente", 403)
    if aprovador.limite_centavos is not None and chamado.preco_centavos > aprovador.limite_centavos:
        raise RegraNegocio("Valor acima da alçada do aprovador", 403)
    _publicar_ofertas(session, chamado, _rodar_match(session, chamado, agora))
    session.commit()
    return chamado


def refazer_match(session: Session, chamado_id: int, agora: datetime) -> m.Chamado:
    """Visita prioritária: tenta de novo um chamado que caiu no suporte remoto."""
    chamado = obter(session, m.Chamado, chamado_id)
    if chamado.status != StatusChamado.ABERTO:
        raise RegraNegocio("Só chamados abertos podem refazer o match")
    _publicar_ofertas(session, chamado, _rodar_match(session, chamado, agora))
    session.commit()
    return chamado


def abrir_garantia(session: Session, chamado_id: int, descricao: str, agora: datetime) -> m.Chamado:
    original = obter(session, m.Chamado, chamado_id)
    if original.status != StatusChamado.CONCLUIDO:
        raise RegraNegocio("Garantia só vale para OS concluída")
    if agora > original.concluido_em + timedelta(days=payments.GARANTIA_DIAS):
        raise RegraNegocio("Prazo de garantia de 90 dias expirado")

    chamado = m.Chamado(
        ativo=original.ativo,
        solicitante=original.solicitante,
        urgencia=original.urgencia,
        complexidade=original.complexidade,
        descricao=descricao,
        status=StatusChamado.ABERTO,
        preco_centavos=0,
        detalhe_preco={"garantia": True},
        otp=f"{secrets.randbelow(10**6):06d}",
        garantia_de_id=original.id,
        aberto_em=agora,
    )
    session.add(chamado)
    session.flush()
    _publicar_ofertas(session, chamado, _rodar_match(session, chamado, agora))
    session.commit()
    return chamado


# ---------- Execução pelo técnico ----------

def _oferta(chamado: m.Chamado, tecnico_id: int) -> m.Oferta:
    for o in chamado.ofertas:
        if o.tecnico_id == tecnico_id:
            return o
    raise RegraNegocio("Chamado não foi oferecido a este técnico", 403)


def aceitar(session: Session, chamado_id: int, tecnico_id: int, agora: datetime) -> m.Chamado:
    chamado = obter(session, m.Chamado, chamado_id)
    oferta = _oferta(chamado, tecnico_id)
    if oferta.recusada:
        raise RegraNegocio("Oferta já recusada por este técnico")
    if chamado.status != StatusChamado.ABERTO:
        raise RegraNegocio("Chamado não está mais disponível")
    chamado.status = StatusChamado.ATRIBUIDO
    chamado.tecnico_id = tecnico_id
    chamado.atribuido_em = agora
    session.commit()
    return chamado


def recusar(session: Session, chamado_id: int, tecnico_id: int) -> None:
    chamado = obter(session, m.Chamado, chamado_id)
    _oferta(chamado, tecnico_id).recusada = True
    session.commit()


def _do_tecnico(chamado: m.Chamado, tecnico_id: int, status: StatusChamado):
    if chamado.tecnico_id != tecnico_id:
        raise RegraNegocio("Chamado atribuído a outro técnico", 403)
    if chamado.status != status:
        raise RegraNegocio(f"Chamado precisa estar {status.value}")


def checkin(session: Session, chamado_id: int, tecnico_id: int, lat: float, lng: float, agora: datetime):
    chamado = obter(session, m.Chamado, chamado_id)
    _do_tecnico(chamado, tecnico_id, StatusChamado.ATRIBUIDO)
    if distancia_km(lat, lng, chamado.ativo.lat, chamado.ativo.lng) > RAIO_CHECKIN_KM:
        raise RegraNegocio("Check-in fora do local do ativo", 422)
    chamado.status = StatusChamado.EM_ATENDIMENTO
    chamado.checkin_em = agora
    session.commit()
    return chamado


def registrar_evidencia(session: Session, chamado_id: int, tecnico_id: int, dados, agora: datetime) -> m.Evidencia:
    chamado = obter(session, m.Chamado, chamado_id)
    _do_tecnico(chamado, tecnico_id, StatusChamado.EM_ATENDIMENTO)
    if dados.origem != "CAMERA":
        raise RegraNegocio("Somente fotos tiradas pela câmera do app (galeria bloqueada)", 422)
    if (
        not (chamado.checkin_em - RELOGIO_ADIANTADO <= dados.capturada_em <= agora + RELOGIO_ADIANTADO)
        or agora - dados.capturada_em > TOLERANCIA_FOTO
    ):
        raise RegraNegocio("Horário da foto fora da janela do atendimento", 422)
    if distancia_km(dados.lat, dados.lng, chamado.ativo.lat, chamado.ativo.lng) > RAIO_CHECKIN_KM:
        raise RegraNegocio("Foto tirada fora do local do ativo", 422)
    evidencia = m.Evidencia(
        tipo=dados.tipo, url=dados.url, lat=dados.lat, lng=dados.lng, capturada_em=dados.capturada_em
    )
    chamado.evidencias.append(evidencia)
    session.commit()
    return evidencia


def concluir(session: Session, chamado_id: int, tecnico_id: int, dados, agora: datetime) -> m.Chamado:
    chamado = obter(session, m.Chamado, chamado_id)
    _do_tecnico(chamado, tecnico_id, StatusChamado.EM_ATENDIMENTO)
    tipos = {e.tipo for e in chamado.evidencias}
    if not {TipoEvidencia.ANTES, TipoEvidencia.DEPOIS} <= tipos:
        raise RegraNegocio("OS exige ao menos uma foto de antes e uma de depois", 422)
    if not secrets.compare_digest(dados.otp, chamado.otp):
        raise RegraNegocio("Código OTP do cliente inválido", 422)

    chamado.status = StatusChamado.CONCLUIDO
    chamado.concluido_em = agora
    chamado.laudo = dados.laudo
    chamado.pecas = dados.pecas
    session.add(_gerar_pagamento(session, chamado, agora))
    session.commit()
    return chamado


def _gerar_pagamento(session: Session, chamado: m.Chamado, agora: datetime) -> m.Pagamento:
    if chamado.garantia_de_id is None:
        s = payments.calcular_split(chamado.preco_centavos, agora)
        return m.Pagamento(
            chamado=chamado,
            tecnico_id=chamado.tecnico_id,
            valor_cliente=s.valor_cliente,
            taxa_plataforma=s.taxa_plataforma,
            seguro_rc=s.seguro_rc,
            repasse_tecnico=s.repasse_tecnico,
            repasse_imediato=s.repasse_imediato,
            retencao_escrow=s.retencao_escrow,
            status_escrow=StatusEscrow.RETIDO,
            liberacao_escrow_em=s.liberacao_escrow_em,
        )

    # Reatendimento: cliente não paga. Se outro técnico atendeu, ele recebe a
    # retenção do técnico original; se foi o próprio, ela segue retida.
    original = obter(session, m.Chamado, chamado.garantia_de_id).pagamento
    pago = 0
    if chamado.tecnico_id != original.tecnico_id and original.status_escrow == StatusEscrow.RETIDO:
        pago = original.retencao_escrow
        original.status_escrow = StatusEscrow.USADO_EM_GARANTIA
    return m.Pagamento(
        chamado=chamado,
        tecnico_id=chamado.tecnico_id,
        valor_cliente=0,
        taxa_plataforma=0,
        seguro_rc=0,
        repasse_tecnico=pago,
        repasse_imediato=pago,
        retencao_escrow=0,
        status_escrow=StatusEscrow.LIBERADO,
        liberacao_escrow_em=agora,
    )


def liberar_escrow(session: Session, agora: datetime) -> list[m.Pagamento]:
    vencidos = session.scalars(
        select(m.Pagamento).where(
            m.Pagamento.status_escrow == StatusEscrow.RETIDO, m.Pagamento.liberacao_escrow_em <= agora
        )
    ).all()
    for p in vencidos:
        p.status_escrow = StatusEscrow.LIBERADO
    session.commit()
    return list(vencidos)


# ---------- Cliente ----------

def cancelar(session: Session, chamado_id: int) -> m.Chamado:
    chamado = obter(session, m.Chamado, chamado_id)
    if chamado.status not in {
        StatusChamado.AGUARDANDO_APROVACAO,
        StatusChamado.ABERTO,
        StatusChamado.ATRIBUIDO,
    }:
        raise RegraNegocio("Chamado em atendimento ou encerrado não pode ser cancelado")
    chamado.status = StatusChamado.CANCELADO
    session.commit()
    return chamado


def fatura(session: Session, cliente_id: int, inicio: date, fim: date) -> dict:
    obter(session, m.Cliente, cliente_id)
    chamados = session.scalars(
        select(m.Chamado)
        .join(m.Ativo)
        .where(
            m.Ativo.cliente_id == cliente_id,
            m.Chamado.status == StatusChamado.CONCLUIDO,
            m.Chamado.concluido_em >= datetime.combine(inicio, datetime.min.time()),
            m.Chamado.concluido_em < datetime.combine(fim + timedelta(days=1), datetime.min.time()),
        )
        .order_by(m.Chamado.concluido_em)
    ).all()
    por_filial: dict[str, list[m.Chamado]] = defaultdict(list)
    for c in chamados:
        por_filial[c.ativo.filial].append(c)
    filiais = [
        {
            "filial": filial,
            "subtotal_centavos": sum(c.preco_centavos for c in lista),
            "ordens": [
                {
                    "chamado_id": c.id,
                    "ativo": c.ativo.descricao,
                    "concluido_em": c.concluido_em,
                    "valor_centavos": c.preco_centavos,
                    "garantia": c.garantia_de_id is not None,
                }
                for c in lista
            ],
        }
        for filial, lista in sorted(por_filial.items())
    ]
    return {
        "cliente_id": cliente_id,
        "inicio": inicio,
        "fim": fim,
        "total_centavos": sum(f["subtotal_centavos"] for f in filiais),
        "filiais": filiais,
    }
