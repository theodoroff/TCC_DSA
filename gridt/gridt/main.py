import secrets
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import models as m
from . import schemas as s
from . import services as sv
from .db import Base, engine, get_session
from .domain.compliance import cnpj_valido
from .domain.enums import Categoria, StatusChamado


def agora() -> datetime:
    """Relógio da aplicação em UTC sem fuso. Substituído nos testes."""
    return datetime.now(UTC).replace(tzinfo=None)


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(engine)
    yield


app = FastAPI(
    title="gridT",
    description="Rede técnica homologada: manutenção B2B sob demanda.",
    version="0.1.0",
    lifespan=lifespan,
)

DB = Annotated[Session, Depends(get_session)]
Agora = Annotated[datetime, Depends(agora)]


@app.exception_handler(sv.RegraNegocio)
async def _regra(_: Request, exc: sv.RegraNegocio):
    return JSONResponse(status_code=exc.status, content={"detail": exc.mensagem})


@app.exception_handler(IntegrityError)
async def _duplicado(_: Request, exc: IntegrityError):
    return JSONResponse(status_code=409, content={"detail": "Registro duplicado (CNPJ ou código já cadastrado)"})


# ---------- Clientes ----------

@app.post("/clientes", response_model=s.ClienteOut, status_code=201, tags=["cliente"])
def criar_cliente(dados: s.ClienteIn, db: DB):
    if not cnpj_valido(dados.cnpj):
        raise sv.RegraNegocio("CNPJ inválido", 422)
    cliente = m.Cliente(**dados.model_dump())
    db.add(cliente)
    db.commit()
    return cliente


@app.post("/clientes/{cliente_id}/solicitantes", response_model=s.SolicitanteOut, status_code=201, tags=["cliente"])
def criar_solicitante(cliente_id: int, dados: s.SolicitanteIn, db: DB):
    sv.obter(db, m.Cliente, cliente_id)
    solicitante = m.Solicitante(cliente_id=cliente_id, **dados.model_dump())
    db.add(solicitante)
    db.commit()
    return solicitante


@app.post("/clientes/{cliente_id}/ativos", response_model=s.AtivoOut, status_code=201, tags=["cliente"])
def criar_ativo(cliente_id: int, dados: s.AtivoIn, db: DB):
    sv.obter(db, m.Cliente, cliente_id)
    ativo = m.Ativo(cliente_id=cliente_id, codigo_qr=secrets.token_urlsafe(9), **dados.model_dump())
    db.add(ativo)
    db.commit()
    return ativo


@app.get("/ativos/qr/{codigo}", response_model=s.HistoricoAtivoOut, tags=["cliente", "tecnico"])
def historico_ativo(codigo: str, db: DB):
    ativo = db.query(m.Ativo).filter_by(codigo_qr=codigo).one_or_none()
    if ativo is None:
        raise sv.RegraNegocio("QR Code não encontrado", 404)
    intervencoes = sorted(ativo.chamados, key=lambda c: c.aberto_em, reverse=True)
    return {"ativo": ativo, "intervencoes": intervencoes}


@app.get("/clientes/{cliente_id}/fatura", tags=["cliente"])
def fatura(cliente_id: int, inicio: date, fim: date, db: DB):
    return sv.fatura(db, cliente_id, inicio, fim)


# ---------- Técnicos ----------

@app.post("/tecnicos", response_model=s.TecnicoOut, status_code=201, tags=["tecnico"])
def criar_tecnico(dados: s.TecnicoIn, db: DB):
    if not cnpj_valido(dados.cnpj):
        raise sv.RegraNegocio("Cadastro restrito a CNPJ/MEI válido", 422)
    tecnico = m.Tecnico(**dados.model_dump())
    db.add(tecnico)
    db.commit()
    return tecnico


@app.post("/tecnicos/{tecnico_id}/certificacoes", response_model=s.CertificacaoOut, status_code=201, tags=["tecnico"])
def adicionar_certificacao(tecnico_id: int, dados: s.CertificacaoIn, db: DB):
    sv.obter(db, m.Tecnico, tecnico_id)
    cert = m.CertificacaoTecnico(tecnico_id=tecnico_id, **dados.model_dump())
    db.add(cert)
    db.commit()
    return cert


@app.get("/tecnicos/{tecnico_id}/compliance", response_model=list[s.ComplianceOut], tags=["tecnico"])
def compliance_tecnico(tecnico_id: int, db: DB, hoje: Agora):
    tecnico = sv.obter(db, m.Tecnico, tecnico_id)
    resposta = []
    for cat in tecnico.categorias:
        faltas = sv.pendencias_tecnico(tecnico, Categoria(cat), hoje.date())
        resposta.append({"tecnico_id": tecnico.id, "categoria": cat, "homologado": not faltas, "pendencias": faltas})
    return resposta


@app.put("/tecnicos/{tecnico_id}/presenca", response_model=s.TecnicoOut, tags=["tecnico"])
def atualizar_presenca(tecnico_id: int, dados: s.PresencaIn, db: DB):
    tecnico = sv.obter(db, m.Tecnico, tecnico_id)
    tecnico.disponivel, tecnico.lat, tecnico.lng = dados.disponivel, dados.lat, dados.lng
    db.commit()
    return tecnico


@app.get("/tecnicos/{tecnico_id}/ofertas", response_model=list[s.ChamadoOut], tags=["tecnico"])
def ofertas_abertas(tecnico_id: int, db: DB):
    return (
        db.query(m.Chamado)
        .join(m.Oferta)
        .filter(m.Oferta.tecnico_id == tecnico_id, ~m.Oferta.recusada, m.Chamado.status == StatusChamado.ABERTO)
        .order_by(m.Chamado.garantia_de_id.is_(None), m.Chamado.aberto_em)
        .all()
    )


# ---------- Chamados / OS ----------

@app.post("/chamados", response_model=s.ChamadoOut, status_code=201, tags=["chamado"])
def abrir_chamado(dados: s.ChamadoIn, db: DB, t: Agora):
    return sv.abrir_chamado(db, dados, t)


@app.get("/chamados/{chamado_id}", response_model=s.ChamadoOut, tags=["chamado"])
def ver_chamado(chamado_id: int, db: DB):
    return sv.obter(db, m.Chamado, chamado_id)


@app.get("/chamados/{chamado_id}/otp", tags=["cliente"])
def ver_otp(chamado_id: int, db: DB):
    return {"otp": sv.obter(db, m.Chamado, chamado_id).otp}


@app.post("/chamados/{chamado_id}/aprovar", response_model=s.ChamadoOut, tags=["cliente"])
def aprovar(chamado_id: int, dados: s.AprovacaoIn, db: DB, t: Agora):
    return sv.aprovar_chamado(db, chamado_id, dados.aprovador_id, t)


@app.post("/chamados/{chamado_id}/cancelar", response_model=s.ChamadoOut, tags=["cliente"])
def cancelar(chamado_id: int, db: DB):
    return sv.cancelar(db, chamado_id)


@app.post("/chamados/{chamado_id}/rematch", response_model=s.ChamadoOut, tags=["chamado"])
def rematch(chamado_id: int, db: DB, t: Agora):
    return sv.refazer_match(db, chamado_id, t)


@app.post("/chamados/{chamado_id}/garantia", response_model=s.ChamadoOut, status_code=201, tags=["cliente"])
def garantia(chamado_id: int, dados: s.GarantiaIn, db: DB, t: Agora):
    return sv.abrir_garantia(db, chamado_id, dados.descricao, t)


@app.post("/chamados/{chamado_id}/aceitar", response_model=s.ChamadoOut, tags=["tecnico"])
def aceitar(chamado_id: int, dados: s.TecnicoRef, db: DB, t: Agora):
    return sv.aceitar(db, chamado_id, dados.tecnico_id, t)


@app.post("/chamados/{chamado_id}/recusar", status_code=204, tags=["tecnico"])
def recusar(chamado_id: int, dados: s.TecnicoRef, db: DB):
    sv.recusar(db, chamado_id, dados.tecnico_id)


@app.post("/chamados/{chamado_id}/checkin", response_model=s.ChamadoOut, tags=["tecnico"])
def checkin(chamado_id: int, dados: s.CheckinIn, db: DB, t: Agora):
    return sv.checkin(db, chamado_id, dados.tecnico_id, dados.lat, dados.lng, t)


@app.post("/chamados/{chamado_id}/evidencias", response_model=s.EvidenciaOut, status_code=201, tags=["tecnico"])
def evidencia(chamado_id: int, dados: s.EvidenciaIn, db: DB, t: Agora):
    return sv.registrar_evidencia(db, chamado_id, dados, t)


@app.post("/chamados/{chamado_id}/concluir", response_model=s.ChamadoOut, tags=["tecnico"])
def concluir(chamado_id: int, dados: s.ConclusaoIn, db: DB, t: Agora):
    return sv.concluir(db, chamado_id, dados, t)


# ---------- Financeiro ----------

@app.post("/escrow/liberar", response_model=list[s.PagamentoOut], tags=["financeiro"])
def liberar_escrow(db: DB, t: Agora):
    """Rodar diariamente (cron): libera retenções cujo prazo de garantia venceu."""
    return sv.liberar_escrow(db, t)
