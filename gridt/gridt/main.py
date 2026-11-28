import os
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import auth
from . import models as m
from . import schemas as s
from . import services as sv
from .db import Base, SessionLocal, engine, get_session
from .domain.compliance import cnpj_valido
from .domain.enums import Categoria, Papel, StatusChamado

PORTAL = Path(__file__).parent / "portal"


def agora() -> datetime:
    """Relógio da aplicação em UTC sem fuso. Substituído nos testes."""
    return datetime.now(UTC).replace(tzinfo=None)


def criar_admin_inicial(session: Session) -> None:
    """Cria o admin a partir de GRIDT_ADMIN_EMAIL / GRIDT_ADMIN_SENHA, se ainda não existir."""
    email, senha = os.environ.get("GRIDT_ADMIN_EMAIL"), os.environ.get("GRIDT_ADMIN_SENHA")
    if email and senha and not session.query(m.Usuario).filter_by(email=email.lower()).first():
        auth.criar_usuario(session, email, senha, Papel.ADMIN)
        session.commit()


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(engine)
    with SessionLocal() as session:
        criar_admin_inicial(session)
    yield


app = FastAPI(
    title="gridT",
    description="Rede técnica homologada: manutenção B2B sob demanda.",
    version="0.2.0",
    lifespan=lifespan,
)
app.mount("/portal", StaticFiles(directory=PORTAL, html=True), name="portal")

DB = Annotated[Session, Depends(get_session)]
Agora = Annotated[datetime, Depends(agora)]
_bearer = HTTPBearer(auto_error=False)


def _token(cred: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> str:
    if cred is None:
        raise sv.RegraNegocio("Faça login (Authorization: Bearer <token>)", 401)
    return cred.credentials


def usuario_atual(db: DB, t: Agora, token: Annotated[str, Depends(_token)]) -> m.Usuario:
    return auth.usuario_do_token(db, token, t)


Usuario = Annotated[m.Usuario, Depends(usuario_atual)]


@app.exception_handler(sv.RegraNegocio)
async def _regra(_: Request, exc: sv.RegraNegocio):
    headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else None
    return JSONResponse(status_code=exc.status, content={"detail": exc.mensagem}, headers=headers)


@app.exception_handler(IntegrityError)
async def _duplicado(_: Request, exc: IntegrityError):
    return JSONResponse(status_code=409, content={"detail": "Registro duplicado (CNPJ ou código já cadastrado)"})


@app.get("/", include_in_schema=False)
def raiz():
    return RedirectResponse("/portal/")


def _chamado_visivel(db: Session, u: m.Usuario, chamado_id: int) -> m.Chamado:
    chamado = sv.obter(db, m.Chamado, chamado_id)
    if not auth.pode_ver_chamado(u, chamado):
        raise sv.RegraNegocio("Acesso negado", 403)
    return chamado


def _chamado_do_cliente(db: Session, u: m.Usuario, chamado_id: int) -> m.Chamado:
    chamado = sv.obter(db, m.Chamado, chamado_id)
    auth.exigir_cliente(u, chamado.ativo.cliente_id)
    return chamado


# ---------- Autenticação ----------

@app.post("/auth/login", response_model=s.LoginOut, tags=["auth"])
def login(dados: s.LoginIn, db: DB, t: Agora):
    token, usuario = auth.login(db, dados.email, dados.senha, t)
    return {"token": token, "usuario": _perfil(usuario)}


@app.post("/auth/logout", status_code=204, tags=["auth"])
def logout(db: DB, token: Annotated[str, Depends(_token)]):
    auth.logout(db, token)


def _perfil(u: m.Usuario) -> dict:
    perfil = s.UsuarioOut.model_validate(u).model_dump()
    if u.solicitante:
        perfil |= {"cliente_id": u.solicitante.cliente_id, "nome": u.solicitante.nome,
                   "limite_centavos": u.solicitante.limite_centavos}
    elif u.tecnico:
        perfil |= {"nome": u.tecnico.nome}
    return perfil


@app.get("/auth/eu", response_model=s.UsuarioOut, tags=["auth"])
def eu(u: Usuario):
    return _perfil(u)


# ---------- Clientes ----------

@app.post("/clientes", response_model=s.ClienteOut, status_code=201, tags=["cliente"])
def cadastrar_cliente(dados: s.ClienteIn, db: DB):
    """Cadastro público da empresa e do seu gestor (login = e-mail informado)."""
    if not cnpj_valido(dados.cnpj):
        raise sv.RegraNegocio("CNPJ inválido", 422)
    cliente = m.Cliente(cnpj=dados.cnpj, razao_social=dados.razao_social,
                        faturamento_consolidado=dados.faturamento_consolidado)
    gestor = m.Solicitante(cliente=cliente, nome=dados.responsavel, limite_centavos=None)
    db.add_all([cliente, gestor])
    auth.criar_usuario(db, dados.email, dados.senha, Papel.CLIENTE, solicitante=gestor)
    db.commit()
    return cliente


@app.get("/clientes/{cliente_id}", response_model=s.ClienteOut, tags=["cliente"])
def ver_cliente(cliente_id: int, db: DB, u: Usuario):
    auth.exigir_cliente(u, cliente_id)
    return sv.obter(db, m.Cliente, cliente_id)


@app.post("/clientes/{cliente_id}/solicitantes", response_model=s.SolicitanteOut, status_code=201, tags=["cliente"])
def criar_solicitante(cliente_id: int, dados: s.SolicitanteIn, db: DB, u: Usuario):
    auth.exigir_gestor_cliente(u, cliente_id)
    sv.obter(db, m.Cliente, cliente_id)
    solicitante = m.Solicitante(cliente_id=cliente_id, nome=dados.nome, limite_centavos=dados.limite_centavos)
    db.add(solicitante)
    auth.criar_usuario(db, dados.email, dados.senha, Papel.CLIENTE, solicitante=solicitante)
    db.commit()
    return solicitante


@app.get("/clientes/{cliente_id}/solicitantes", response_model=list[s.SolicitanteOut], tags=["cliente"])
def listar_solicitantes(cliente_id: int, db: DB, u: Usuario):
    auth.exigir_cliente(u, cliente_id)
    return db.query(m.Solicitante).filter_by(cliente_id=cliente_id).order_by(m.Solicitante.nome).all()


@app.post("/clientes/{cliente_id}/ativos", response_model=s.AtivoOut, status_code=201, tags=["cliente"])
def criar_ativo(cliente_id: int, dados: s.AtivoIn, db: DB, u: Usuario):
    auth.exigir_cliente(u, cliente_id)
    sv.obter(db, m.Cliente, cliente_id)
    ativo = m.Ativo(cliente_id=cliente_id, codigo_qr=secrets.token_urlsafe(9), **dados.model_dump())
    db.add(ativo)
    db.commit()
    return ativo


@app.get("/clientes/{cliente_id}/ativos", response_model=list[s.AtivoOut], tags=["cliente"])
def listar_ativos(cliente_id: int, db: DB, u: Usuario):
    auth.exigir_cliente(u, cliente_id)
    return db.query(m.Ativo).filter_by(cliente_id=cliente_id).order_by(m.Ativo.filial, m.Ativo.descricao).all()


@app.get("/clientes/{cliente_id}/chamados", response_model=list[s.ChamadoOut], tags=["cliente"])
def listar_chamados_cliente(cliente_id: int, db: DB, u: Usuario):
    auth.exigir_cliente(u, cliente_id)
    return (db.query(m.Chamado).join(m.Ativo).filter(m.Ativo.cliente_id == cliente_id)
            .order_by(m.Chamado.aberto_em.desc()).all())


@app.get("/ativos/qr/{codigo}", response_model=s.HistoricoAtivoOut, tags=["cliente", "tecnico"])
def historico_ativo(codigo: str, db: DB, u: Usuario):
    ativo = db.query(m.Ativo).filter_by(codigo_qr=codigo).one_or_none()
    if ativo is None:
        raise sv.RegraNegocio("QR Code não encontrado", 404)
    if not auth.pode_ver_ativo(u, ativo):
        raise sv.RegraNegocio("Acesso negado", 403)
    intervencoes = sorted(ativo.chamados, key=lambda c: c.aberto_em, reverse=True)
    return {"ativo": ativo, "intervencoes": intervencoes}


@app.get("/clientes/{cliente_id}/fatura", tags=["cliente"])
def fatura(cliente_id: int, inicio: date, fim: date, db: DB, u: Usuario):
    auth.exigir_cliente(u, cliente_id)
    return sv.fatura(db, cliente_id, inicio, fim)


# ---------- Técnicos ----------

@app.post("/tecnicos", response_model=s.TecnicoOut, status_code=201, tags=["tecnico"])
def cadastrar_tecnico(dados: s.TecnicoIn, db: DB):
    """Cadastro público do técnico. Só recebe chamados depois de homologado."""
    if not cnpj_valido(dados.cnpj):
        raise sv.RegraNegocio("Cadastro restrito a CNPJ/MEI válido", 422)
    tecnico = m.Tecnico(cnpj=dados.cnpj, nome=dados.nome, categorias=[c.value for c in dados.categorias])
    db.add(tecnico)
    auth.criar_usuario(db, dados.email, dados.senha, Papel.TECNICO, tecnico=tecnico)
    db.commit()
    return tecnico


@app.post("/tecnicos/{tecnico_id}/certificacoes", response_model=s.CertificacaoOut, status_code=201, tags=["tecnico"])
def adicionar_certificacao(tecnico_id: int, dados: s.CertificacaoIn, db: DB, u: Usuario):
    auth.exigir_proprio_tecnico(u, tecnico_id)
    sv.obter(db, m.Tecnico, tecnico_id)
    cert = m.CertificacaoTecnico(tecnico_id=tecnico_id, **dados.model_dump())
    db.add(cert)
    db.commit()
    return cert


@app.get("/tecnicos/{tecnico_id}/compliance", response_model=list[s.ComplianceOut], tags=["tecnico"])
def compliance_tecnico(tecnico_id: int, db: DB, hoje: Agora, u: Usuario):
    auth.exigir_proprio_tecnico(u, tecnico_id)
    tecnico = sv.obter(db, m.Tecnico, tecnico_id)
    resposta = []
    for cat in tecnico.categorias:
        faltas = sv.pendencias_tecnico(tecnico, Categoria(cat), hoje.date())
        resposta.append({"tecnico_id": tecnico.id, "categoria": cat, "homologado": not faltas, "pendencias": faltas})
    return resposta


@app.put("/tecnicos/{tecnico_id}/presenca", response_model=s.TecnicoOut, tags=["tecnico"])
def atualizar_presenca(tecnico_id: int, dados: s.PresencaIn, db: DB, u: Usuario):
    auth.exigir_proprio_tecnico(u, tecnico_id)
    tecnico = sv.obter(db, m.Tecnico, tecnico_id)
    tecnico.disponivel, tecnico.lat, tecnico.lng = dados.disponivel, dados.lat, dados.lng
    db.commit()
    return tecnico


@app.get("/tecnicos/{tecnico_id}/ofertas", response_model=list[s.ChamadoOut], tags=["tecnico"])
def ofertas_abertas(tecnico_id: int, db: DB, u: Usuario):
    auth.exigir_proprio_tecnico(u, tecnico_id)
    return (
        db.query(m.Chamado)
        .join(m.Oferta)
        .filter(m.Oferta.tecnico_id == tecnico_id, ~m.Oferta.recusada, m.Chamado.status == StatusChamado.ABERTO)
        .order_by(m.Chamado.garantia_de_id.is_(None), m.Chamado.aberto_em)
        .all()
    )


@app.get("/tecnicos/{tecnico_id}/chamados", response_model=list[s.ChamadoOut], tags=["tecnico"])
def chamados_do_tecnico(tecnico_id: int, db: DB, u: Usuario):
    auth.exigir_proprio_tecnico(u, tecnico_id)
    return db.query(m.Chamado).filter_by(tecnico_id=tecnico_id).order_by(m.Chamado.aberto_em.desc()).all()


# ---------- Chamados / OS ----------

@app.post("/chamados", response_model=s.ChamadoOut, status_code=201, tags=["cliente"])
def abrir_chamado(dados: s.ChamadoIn, db: DB, t: Agora, u: Usuario):
    return sv.abrir_chamado(db, dados, auth.solicitante(u), t)


@app.post("/chamados/cotacao", response_model=s.CotacaoOut, tags=["cliente"])
def cotar(dados: s.ChamadoIn, db: DB, t: Agora, u: Usuario):
    return sv.cotar(db, dados, auth.solicitante(u), t)


@app.get("/chamados/{chamado_id}", response_model=s.ChamadoOut, tags=["chamado"])
def ver_chamado(chamado_id: int, db: DB, u: Usuario):
    return _chamado_visivel(db, u, chamado_id)


@app.get("/chamados/{chamado_id}/otp", tags=["cliente"])
def ver_otp(chamado_id: int, db: DB, u: Usuario):
    """Só o cliente vê o código; ele o informa ao técnico ao final do atendimento."""
    chamado = _chamado_do_cliente(db, u, chamado_id)
    if auth.eh_admin(u):
        raise sv.RegraNegocio("O OTP é visível apenas para o cliente", 403)
    return {"otp": chamado.otp}


@app.post("/chamados/{chamado_id}/aprovar", response_model=s.ChamadoOut, tags=["cliente"])
def aprovar(chamado_id: int, db: DB, t: Agora, u: Usuario):
    _chamado_do_cliente(db, u, chamado_id)
    return sv.aprovar_chamado(db, chamado_id, auth.solicitante(u), t)


@app.post("/chamados/{chamado_id}/cancelar", response_model=s.ChamadoOut, tags=["cliente"])
def cancelar(chamado_id: int, db: DB, u: Usuario):
    _chamado_do_cliente(db, u, chamado_id)
    return sv.cancelar(db, chamado_id)


@app.post("/chamados/{chamado_id}/garantia", response_model=s.ChamadoOut, status_code=201, tags=["cliente"])
def garantia(chamado_id: int, dados: s.GarantiaIn, db: DB, t: Agora, u: Usuario):
    _chamado_do_cliente(db, u, chamado_id)
    return sv.abrir_garantia(db, chamado_id, dados.descricao, t)


@app.post("/chamados/{chamado_id}/rematch", response_model=s.ChamadoOut, tags=["chamado"])
def rematch(chamado_id: int, db: DB, t: Agora, u: Usuario):
    _chamado_do_cliente(db, u, chamado_id)
    return sv.refazer_match(db, chamado_id, t)


@app.post("/chamados/{chamado_id}/aceitar", response_model=s.ChamadoOut, tags=["tecnico"])
def aceitar(chamado_id: int, db: DB, t: Agora, u: Usuario):
    return sv.aceitar(db, chamado_id, auth.tecnico_id(u), t)


@app.post("/chamados/{chamado_id}/recusar", status_code=204, tags=["tecnico"])
def recusar(chamado_id: int, db: DB, u: Usuario):
    sv.recusar(db, chamado_id, auth.tecnico_id(u))


@app.post("/chamados/{chamado_id}/checkin", response_model=s.ChamadoOut, tags=["tecnico"])
def checkin(chamado_id: int, dados: s.CheckinIn, db: DB, t: Agora, u: Usuario):
    return sv.checkin(db, chamado_id, auth.tecnico_id(u), dados.lat, dados.lng, t)


@app.post("/chamados/{chamado_id}/evidencias", response_model=s.EvidenciaOut, status_code=201, tags=["tecnico"])
def evidencia(chamado_id: int, dados: s.EvidenciaIn, db: DB, t: Agora, u: Usuario):
    return sv.registrar_evidencia(db, chamado_id, auth.tecnico_id(u), dados, t)


@app.post("/chamados/{chamado_id}/concluir", response_model=s.ChamadoOut, tags=["tecnico"])
def concluir(chamado_id: int, dados: s.ConclusaoIn, db: DB, t: Agora, u: Usuario):
    return sv.concluir(db, chamado_id, auth.tecnico_id(u), dados, t)


# ---------- Administração ----------

@app.patch("/admin/tecnicos/{tecnico_id}", response_model=s.TecnicoOut, tags=["admin"])
def admin_tecnico(tecnico_id: int, dados: s.AdminTecnicoIn, db: DB, u: Usuario):
    auth.exigir_admin(u)
    tecnico = sv.obter(db, m.Tecnico, tecnico_id)
    tecnico.parceiro_ancora = dados.parceiro_ancora
    db.commit()
    return tecnico


@app.post("/escrow/liberar", response_model=list[s.PagamentoOut], tags=["admin"])
def liberar_escrow(db: DB, t: Agora, u: Usuario):
    """Rodar diariamente (cron): libera retenções cujo prazo de garantia venceu."""
    auth.exigir_admin(u)
    return sv.liberar_escrow(db, t)
