from datetime import date, datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .domain.compliance import somente_digitos
from .domain.enums import (
    Categoria,
    Certificacao,
    Complexidade,
    StatusChamado,
    StatusCobranca,
    StatusEscrow,
    StatusNota,
    TipoEvidencia,
    TipoNota,
    Urgencia,
)


class Saida(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class _ComCnpj(BaseModel):
    cnpj: str

    @field_validator("cnpj")
    @classmethod
    def _normaliza(cls, v: str) -> str:
        return somente_digitos(v)


# ---------- Cliente ----------

class Credenciais(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    senha: str


class ClienteIn(_ComCnpj, Credenciais):
    """Cadastro da empresa + seu gestor (primeiro solicitante, sem limite de alçada)."""

    razao_social: str
    faturamento_consolidado: bool = False
    responsavel: str


class ClienteOut(Saida):
    id: int
    cnpj: str
    razao_social: str
    faturamento_consolidado: bool


class SolicitanteIn(Credenciais):
    nome: str
    limite_centavos: int | None = Field(None, ge=0, description="None = sem limite de alçada")


class SolicitanteOut(Saida):
    id: int
    cliente_id: int
    nome: str
    limite_centavos: int | None


class AtivoIn(BaseModel):
    categoria: Categoria
    descricao: str
    filial: str
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class AtivoOut(Saida):
    id: int
    cliente_id: int
    codigo_qr: str
    categoria: Categoria
    descricao: str
    filial: str
    lat: float
    lng: float


class IntervencaoOut(Saida):
    id: int
    status: StatusChamado
    descricao: str
    laudo: str | None
    pecas: list[str]
    tecnico_id: int | None
    aberto_em: datetime
    concluido_em: datetime | None
    garantia_de_id: int | None


class HistoricoAtivoOut(BaseModel):
    ativo: AtivoOut
    intervencoes: list[IntervencaoOut]


# ---------- Técnico ----------

class TecnicoIn(_ComCnpj, Credenciais):
    nome: str
    categorias: list[Categoria]
    parceiro_ancora: bool = False


class TecnicoOut(Saida):
    id: int
    cnpj: str
    nome: str
    categorias: list[Categoria]
    parceiro_ancora: bool
    carteira_id: str | None
    disponivel: bool
    lat: float | None
    lng: float | None


class CertificacaoIn(BaseModel):
    tipo: Certificacao
    numero: str
    validade: date


class CertificacaoOut(Saida):
    id: int
    tipo: Certificacao
    numero: str
    validade: date


class ComplianceOut(BaseModel):
    tecnico_id: int
    categoria: Categoria
    homologado: bool
    pendencias: list[str]


class PresencaIn(BaseModel):
    disponivel: bool
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


# ---------- Chamado / OS ----------

class ChamadoIn(BaseModel):
    ativo_id: int
    urgencia: Urgencia
    complexidade: Complexidade = Complexidade.MEDIA
    descricao: str


class OfertaOut(Saida):
    tecnico_id: int
    distancia_km: float
    recusada: bool


class EvidenciaOut(Saida):
    id: int
    tipo: TipoEvidencia
    url: str
    lat: float
    lng: float
    capturada_em: datetime


class PagamentoOut(Saida):
    valor_cliente: int
    taxa_plataforma: int
    seguro_rc: int
    repasse_tecnico: int
    repasse_imediato: int
    retencao_escrow: int
    status_escrow: StatusEscrow
    liberacao_escrow_em: datetime


class TecnicoResumo(Saida):
    id: int
    nome: str


class AtivoResumo(Saida):
    id: int
    descricao: str
    filial: str
    categoria: Categoria


class ChamadoOut(Saida):
    """Visão compartilhada da OS. O OTP fica fora: só o cliente o vê (GET /chamados/{id}/otp)."""

    id: int
    ativo_id: int
    solicitante_id: int
    urgencia: Urgencia
    complexidade: Complexidade
    descricao: str
    status: StatusChamado
    nivel_contingencia: int
    suporte_remoto: bool
    preco_centavos: int
    detalhe_preco: dict
    tecnico_id: int | None
    tecnico: TecnicoResumo | None
    ativo: AtivoResumo
    garantia_de_id: int | None
    pecas: list[str]
    laudo: str | None
    aberto_em: datetime
    atribuido_em: datetime | None
    checkin_em: datetime | None
    concluido_em: datetime | None
    ofertas: list[OfertaOut]
    evidencias: list[EvidenciaOut]
    pagamento: PagamentoOut | None


class AtivoLocal(AtivoResumo):
    lat: float
    lng: float
    codigo_qr: str


class ChamadoTecnicoOut(ChamadoOut):
    """Visão do técnico: local do equipamento e quanto ele recebe."""

    ativo: AtivoLocal
    repasse_estimado_centavos: int
    retencao_estimada_centavos: int


class CheckinIn(BaseModel):
    lat: float
    lng: float


def utc_sem_fuso(v: datetime) -> datetime:
    """O banco guarda UTC sem fuso; datas com fuso (ex.: 2026-12-01T14:00:00Z) são convertidas."""
    return v.astimezone(timezone.utc).replace(tzinfo=None) if v.tzinfo else v


class EvidenciaIn(BaseModel):
    tipo: TipoEvidencia
    url: str
    lat: float
    lng: float
    capturada_em: datetime
    origem: Literal["CAMERA", "GALERIA"]

    @field_validator("capturada_em")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return utc_sem_fuso(v)


class ConclusaoIn(BaseModel):
    otp: str
    laudo: str
    pecas: list[str] = []


class GarantiaIn(BaseModel):
    descricao: str


class LoginIn(BaseModel):
    email: str
    senha: str


class UsuarioOut(Saida):
    id: int
    email: str
    papel: str
    solicitante_id: int | None
    tecnico_id: int | None
    cliente_id: int | None = None
    nome: str | None = None
    limite_centavos: int | None = None


class LoginOut(BaseModel):
    token: str
    usuario: UsuarioOut


class AdminTecnicoIn(BaseModel):
    parceiro_ancora: bool | None = None
    carteira_id: str | None = Field(None, description="walletId de uma conta Asaas que o técnico já tenha")


class CotacaoOut(BaseModel):
    preco_centavos: int
    detalhe_preco: dict
    nivel_contingencia: int
    tecnicos_disponiveis: int
    distancia_km_mais_proximo: float | None
    precisa_aprovacao: bool


class CobrancaOut(Saida):
    id: int
    cliente_id: int
    referencia: str
    descricao: str
    valor_centavos: int
    vencimento: date
    status: StatusCobranca
    link_pagamento: str | None
    erro: str | None
    criada_em: datetime
    paga_em: datetime | None
    chamados: list[int] = []


class FecharMesIn(BaseModel):
    cliente_id: int
    mes: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$", description="AAAA-MM")


class ContaRecebimentoIn(BaseModel):
    tipo_empresa: Literal["MEI", "LIMITED", "INDIVIDUAL", "ASSOCIATION"] = "MEI"
    celular: str = Field(min_length=10)
    faturamento_mensal_centavos: int = Field(gt=0)
    endereco: str
    numero: str
    bairro: str
    cep: str = Field(pattern=r"^\d{5}-?\d{3}$")


class EscrowOut(BaseModel):
    liberados: list[PagamentoOut]
    transferencias_feitas: int = 0
    transferencias_com_erro: int = 0


class NotaOut(Saida):
    id: int
    cobranca_id: int
    tipo: TipoNota
    emitente: str = ""
    tecnico_id: int | None
    valor_centavos: int
    descricao: str
    status: StatusNota
    numero: str | None
    chave_acesso: str | None
    pdf_url: str | None
    erro: str | None
    criada_em: datetime
    emitida_em: datetime | None


class Tomador(BaseModel):
    razao_social: str
    cnpj: str
    email: str | None


class NotaTecnicoOut(NotaOut):
    """O que o técnico precisa para emitir a nota no Emissor Nacional de NFS-e."""

    tomador: Tomador
    codigo_servico_sugerido: str
    referencia_cobranca: str


class InformarNotaIn(BaseModel):
    numero: str = Field(min_length=1, max_length=32)
    chave_acesso: str | None = Field(None, pattern=r"^\d{50}$", description="Chave de acesso de 50 dígitos da NFS-e nacional")
