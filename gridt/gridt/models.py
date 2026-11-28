"""Modelo de dados. Datas em UTC sem fuso (naive); valores em centavos."""

from datetime import date, datetime

from sqlalchemy import JSON, Enum, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base
from .domain.enums import (
    Categoria,
    Certificacao,
    Complexidade,
    Papel,
    StatusChamado,
    StatusCobranca,
    StatusEscrow,
    StatusNota,
    TipoEvidencia,
    TipoNota,
    Urgencia,
)


class Cliente(Base):
    """Estabelecimento contratante (CNPJ). Uma rede pode ter várias filiais."""

    __tablename__ = "clientes"
    id: Mapped[int] = mapped_column(primary_key=True)
    cnpj: Mapped[str] = mapped_column(String(14), unique=True)
    razao_social: Mapped[str]
    faturamento_consolidado: Mapped[bool] = mapped_column(default=False)
    gateway_cliente_id: Mapped[str | None] = mapped_column(String(64))

    solicitantes: Mapped[list["Solicitante"]] = relationship(back_populates="cliente")
    ativos: Mapped[list["Ativo"]] = relationship(back_populates="cliente")


class Solicitante(Base):
    """Pessoa que abre chamados. Limite None = sem alçada (aprova qualquer valor)."""

    __tablename__ = "solicitantes"
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("clientes.id"))
    nome: Mapped[str]
    limite_centavos: Mapped[int | None]

    cliente: Mapped[Cliente] = relationship(back_populates="solicitantes")


class Ativo(Base):
    """Equipamento adesivado com QR Code: a base do histórico de compliance."""

    __tablename__ = "ativos"
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("clientes.id"))
    codigo_qr: Mapped[str] = mapped_column(String(32), unique=True)
    categoria: Mapped[Categoria] = mapped_column(Enum(Categoria))
    descricao: Mapped[str]
    filial: Mapped[str]
    lat: Mapped[float]
    lng: Mapped[float]

    cliente: Mapped[Cliente] = relationship(back_populates="ativos")
    chamados: Mapped[list["Chamado"]] = relationship(back_populates="ativo")


class Tecnico(Base):
    __tablename__ = "tecnicos"
    id: Mapped[int] = mapped_column(primary_key=True)
    cnpj: Mapped[str] = mapped_column(String(14), unique=True)
    nome: Mapped[str]
    categorias: Mapped[list[str]] = mapped_column(JSON, default=list)
    parceiro_ancora: Mapped[bool] = mapped_column(default=False)
    disponivel: Mapped[bool] = mapped_column(default=False)
    carteira_id: Mapped[str | None] = mapped_column(String(64))  # walletId no gateway
    lat: Mapped[float | None]
    lng: Mapped[float | None]

    certificacoes: Mapped[list["CertificacaoTecnico"]] = relationship(back_populates="tecnico")


class CertificacaoTecnico(Base):
    __tablename__ = "certificacoes"
    id: Mapped[int] = mapped_column(primary_key=True)
    tecnico_id: Mapped[int] = mapped_column(ForeignKey("tecnicos.id"))
    tipo: Mapped[Certificacao] = mapped_column(Enum(Certificacao))
    numero: Mapped[str]
    validade: Mapped[date]

    tecnico: Mapped[Tecnico] = relationship(back_populates="certificacoes")


class Chamado(Base):
    """O chamado é também a Ordem de Serviço digital."""

    __tablename__ = "chamados"
    id: Mapped[int] = mapped_column(primary_key=True)
    ativo_id: Mapped[int] = mapped_column(ForeignKey("ativos.id"))
    solicitante_id: Mapped[int] = mapped_column(ForeignKey("solicitantes.id"))
    urgencia: Mapped[Urgencia] = mapped_column(Enum(Urgencia))
    complexidade: Mapped[Complexidade] = mapped_column(Enum(Complexidade))
    descricao: Mapped[str]
    status: Mapped[StatusChamado] = mapped_column(Enum(StatusChamado))
    nivel_contingencia: Mapped[int] = mapped_column(default=0)
    suporte_remoto: Mapped[bool] = mapped_column(default=False)
    preco_centavos: Mapped[int]
    detalhe_preco: Mapped[dict] = mapped_column(JSON, default=dict)
    otp: Mapped[str] = mapped_column(String(6))
    tecnico_id: Mapped[int | None] = mapped_column(ForeignKey("tecnicos.id"))
    garantia_de_id: Mapped[int | None] = mapped_column(ForeignKey("chamados.id"))
    pecas: Mapped[list[str]] = mapped_column(JSON, default=list)
    laudo: Mapped[str | None]

    aberto_em: Mapped[datetime]
    atribuido_em: Mapped[datetime | None]
    checkin_em: Mapped[datetime | None]
    concluido_em: Mapped[datetime | None]

    ativo: Mapped[Ativo] = relationship(back_populates="chamados")
    solicitante: Mapped[Solicitante] = relationship()
    tecnico: Mapped[Tecnico | None] = relationship()
    ofertas: Mapped[list["Oferta"]] = relationship(back_populates="chamado")
    evidencias: Mapped[list["Evidencia"]] = relationship(back_populates="chamado")
    pagamento: Mapped["Pagamento | None"] = relationship(back_populates="chamado")


class Oferta(Base):
    """Chamado oferecido a um técnico. Recusa é registrada, mas nunca pontua contra ele."""

    __tablename__ = "ofertas"
    __table_args__ = (UniqueConstraint("chamado_id", "tecnico_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    chamado_id: Mapped[int] = mapped_column(ForeignKey("chamados.id"))
    tecnico_id: Mapped[int] = mapped_column(ForeignKey("tecnicos.id"))
    distancia_km: Mapped[float]
    recusada: Mapped[bool] = mapped_column(default=False)

    chamado: Mapped[Chamado] = relationship(back_populates="ofertas")


class Evidencia(Base):
    __tablename__ = "evidencias"
    id: Mapped[int] = mapped_column(primary_key=True)
    chamado_id: Mapped[int] = mapped_column(ForeignKey("chamados.id"))
    tipo: Mapped[TipoEvidencia] = mapped_column(Enum(TipoEvidencia))
    url: Mapped[str]
    lat: Mapped[float]
    lng: Mapped[float]
    capturada_em: Mapped[datetime]

    chamado: Mapped[Chamado] = relationship(back_populates="evidencias")


class Pagamento(Base):
    __tablename__ = "pagamentos"
    id: Mapped[int] = mapped_column(primary_key=True)
    chamado_id: Mapped[int] = mapped_column(ForeignKey("chamados.id"), unique=True)
    tecnico_id: Mapped[int] = mapped_column(ForeignKey("tecnicos.id"))
    valor_cliente: Mapped[int]
    taxa_plataforma: Mapped[int]
    seguro_rc: Mapped[int]
    repasse_tecnico: Mapped[int]
    repasse_imediato: Mapped[int]
    retencao_escrow: Mapped[int]
    status_escrow: Mapped[StatusEscrow] = mapped_column(Enum(StatusEscrow))
    liberacao_escrow_em: Mapped[datetime]
    cobranca_id: Mapped[int | None] = mapped_column(ForeignKey("cobrancas.id"))
    # Transferência a partir da subconta de escrow: liberação da retenção, ou pagamento
    # do técnico substituto num reatendimento de garantia.
    transferencia_id: Mapped[str | None] = mapped_column(String(64))
    transferencia_erro: Mapped[str | None]

    chamado: Mapped[Chamado] = relationship(back_populates="pagamento")
    cobranca: Mapped["Cobranca | None"] = relationship(back_populates="pagamentos")


class Usuario(Base):
    """Login. Um usuário é admin, ou é um solicitante de cliente, ou é um técnico."""

    __tablename__ = "usuarios"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    senha_hash: Mapped[str]
    papel: Mapped[Papel] = mapped_column(Enum(Papel))
    solicitante_id: Mapped[int | None] = mapped_column(ForeignKey("solicitantes.id"))
    tecnico_id: Mapped[int | None] = mapped_column(ForeignKey("tecnicos.id"))

    solicitante: Mapped[Solicitante | None] = relationship()
    tecnico: Mapped[Tecnico | None] = relationship()


class Token(Base):
    """Token de sessão. Guardamos só o hash: um vazamento do banco não dá acesso."""

    __tablename__ = "tokens"
    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    expira_em: Mapped[datetime]

    usuario: Mapped[Usuario] = relationship()


class Cobranca(Base):
    """Cobrança enviada ao gateway. Cobre uma OS ou a fatura mensal de um cliente."""

    __tablename__ = "cobrancas"
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("clientes.id"))
    referencia: Mapped[str] = mapped_column(String(64), unique=True)
    descricao: Mapped[str]
    valor_centavos: Mapped[int]
    vencimento: Mapped[date]
    status: Mapped[StatusCobranca] = mapped_column(Enum(StatusCobranca))
    gateway_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    link_pagamento: Mapped[str | None]
    erro: Mapped[str | None]
    criada_em: Mapped[datetime]
    paga_em: Mapped[datetime | None]

    cliente: Mapped[Cliente] = relationship()
    pagamentos: Mapped[list[Pagamento]] = relationship(back_populates="cobranca")
    notas: Mapped[list["NotaFiscal"]] = relationship(back_populates="cobranca")


class EventoGateway(Base):
    """Evento de webhook já processado. O gateway reenvia o mesmo id; a chave primária barra a repetição."""

    __tablename__ = "eventos_gateway"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    tipo: Mapped[str] = mapped_column(String(32))
    recurso_id: Mapped[str] = mapped_column(String(64))
    recebido_em: Mapped[datetime]


class NotaFiscal(Base):
    """NFS-e de uma cobrança paga. Duas emitentes: a gridT (taxa) e cada técnico (o serviço dele).

    A soma das notas de uma cobrança é o valor que o cliente pagou.
    """

    __tablename__ = "notas_fiscais"
    id: Mapped[int] = mapped_column(primary_key=True)
    cobranca_id: Mapped[int] = mapped_column(ForeignKey("cobrancas.id"))
    tipo: Mapped[TipoNota] = mapped_column(Enum(TipoNota))
    tecnico_id: Mapped[int | None] = mapped_column(ForeignKey("tecnicos.id"))
    valor_centavos: Mapped[int]
    descricao: Mapped[str]
    status: Mapped[StatusNota] = mapped_column(Enum(StatusNota))
    gateway_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    numero: Mapped[str | None] = mapped_column(String(32))
    chave_acesso: Mapped[str | None] = mapped_column(String(50))
    pdf_url: Mapped[str | None]
    erro: Mapped[str | None]
    criada_em: Mapped[datetime]
    emitida_em: Mapped[datetime | None]

    cobranca: Mapped[Cobranca] = relationship(back_populates="notas")
    tecnico: Mapped[Tecnico | None] = relationship()
