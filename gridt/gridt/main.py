import os
import secrets
from functools import lru_cache
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import auth, financeiro, gateway
from . import models as m
from . import schemas as s
from . import services as sv
from .db import Base, SessionLocal, engine, eh_sqlite, get_session
from .domain.compliance import cnpj_valido
from .domain import payments
from .domain.enums import Categoria, Papel, StatusChamado, StatusCobranca, TipoEvidencia

PORTAL = Path(__file__).parent / "portal"
APP_TECNICO = Path(__file__).parent / "tecnico"
UPLOAD_DIR = Path(os.environ.get("GRIDT_UPLOAD_DIR", "uploads"))
MAX_FOTO_BYTES = 6 * 1024 * 1024
TIPOS_IMAGEM = {b"\xff\xd8\xff": ("image/jpeg", ".jpg"), b"\x89PNG": ("image/png", ".png")}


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
    # Desenvolvimento (SQLite): cria as tabelas na hora. Produção: o esquema vem das migrações
    # (alembic upgrade head), rodadas pelo container antes de subir a API.
    if eh_sqlite():
        Base.metadata.create_all(engine)
    with SessionLocal() as session:
        criar_admin_inicial(session)
    yield


app = FastAPI(
    title="gridT",
    description="Rede técnica homologada: manutenção B2B sob demanda.",
    version="0.5.0",
    lifespan=lifespan,
    docs_url="/docs" if os.environ.get("GRIDT_DOCS", "1") == "1" else None,
    redoc_url=None,
)
app.mount("/portal", StaticFiles(directory=PORTAL, html=True), name="portal")
app.mount("/tecnico", StaticFiles(directory=APP_TECNICO, html=True), name="tecnico")

DB = Annotated[Session, Depends(get_session)]


@lru_cache
def obter_gateway() -> gateway.Gateway | None:
    """Gateway de pagamento configurado por ambiente; None = financeiro manual."""
    return gateway.do_ambiente()


GW = Annotated[gateway.Gateway | None, Depends(obter_gateway)]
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


@app.get("/saude", include_in_schema=False)
def saude(db: DB):
    """Verificação de saúde para o orquestrador e o monitoramento."""
    try:
        db.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        return JSONResponse(status_code=503, content={"status": "banco indisponível"})
    return {"status": "ok"}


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


@app.get("/tecnicos/{tecnico_id}", response_model=s.TecnicoOut, tags=["tecnico"])
def ver_tecnico(tecnico_id: int, db: DB, u: Usuario):
    auth.exigir_proprio_tecnico(u, tecnico_id)
    return sv.obter(db, m.Tecnico, tecnico_id)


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


@app.get("/tecnicos/{tecnico_id}/ofertas", response_model=list[s.ChamadoTecnicoOut], tags=["tecnico"])
def ofertas_abertas(tecnico_id: int, db: DB, u: Usuario):
    auth.exigir_proprio_tecnico(u, tecnico_id)
    return [_visao_tecnico(c) for c in (
        db.query(m.Chamado)
        .join(m.Oferta)
        .filter(m.Oferta.tecnico_id == tecnico_id, ~m.Oferta.recusada, m.Chamado.status == StatusChamado.ABERTO)
        .order_by(m.Chamado.garantia_de_id.is_(None), m.Chamado.aberto_em)
        .all()
    )]


@app.get("/tecnicos/{tecnico_id}/chamados", response_model=list[s.ChamadoTecnicoOut], tags=["tecnico"])
def chamados_do_tecnico(tecnico_id: int, db: DB, u: Usuario):
    auth.exigir_proprio_tecnico(u, tecnico_id)
    chamados = db.query(m.Chamado).filter_by(tecnico_id=tecnico_id).order_by(m.Chamado.aberto_em.desc()).all()
    return [_visao_tecnico(c) for c in chamados]


@app.get("/tecnicos/{tecnico_id}/certificacoes", response_model=list[s.CertificacaoOut], tags=["tecnico"])
def listar_certificacoes(tecnico_id: int, db: DB, u: Usuario):
    auth.exigir_proprio_tecnico(u, tecnico_id)
    return sorted(sv.obter(db, m.Tecnico, tecnico_id).certificacoes, key=lambda c: (c.tipo, c.validade))


def _visao_tecnico(c: m.Chamado) -> dict:
    """Valor que o técnico recebe. Em garantia, só recebe se cobrir o técnico original (retenção dele)."""
    if c.pagamento is not None:
        repasse, retencao = c.pagamento.repasse_tecnico, c.pagamento.retencao_escrow
    elif c.garantia_de_id is not None:
        repasse = retencao = 0
    else:
        split = payments.calcular_split(c.preco_centavos, c.aberto_em)
        repasse, retencao = split.repasse_tecnico, split.retencao_escrow
    dados = s.ChamadoOut.model_validate(c).model_dump()
    dados["ativo"] = s.AtivoLocal.model_validate(c.ativo)
    return dados | {"repasse_estimado_centavos": repasse, "retencao_estimada_centavos": retencao}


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


@app.post("/chamados/{chamado_id}/evidencias/foto", response_model=s.EvidenciaOut, status_code=201, tags=["tecnico"])
async def enviar_foto(
    chamado_id: int,
    request: Request,
    db: DB,
    t: Agora,
    u: Usuario,
    tipo: TipoEvidencia,
    lat: Annotated[float, Query(ge=-90, le=90)],
    lng: Annotated[float, Query(ge=-180, le=180)],
    capturada_em: datetime,
):
    """Recebe a foto crua no corpo (image/jpeg ou image/png), já com a marca d'água do app."""
    tecnico_id = auth.tecnico_id(u)
    if int(request.headers.get("content-length") or 0) > MAX_FOTO_BYTES:
        raise sv.RegraNegocio("Foto acima de 6 MB", 413)
    corpo = await request.body()
    if len(corpo) > MAX_FOTO_BYTES:
        raise sv.RegraNegocio("Foto acima de 6 MB", 413)
    extensao = next((ext for magia, (_, ext) in TIPOS_IMAGEM.items() if corpo.startswith(magia)), None)
    if extensao is None:
        raise sv.RegraNegocio("Envie uma imagem JPEG ou PNG", 415)

    pasta = UPLOAD_DIR / str(chamado_id)
    pasta.mkdir(parents=True, exist_ok=True)
    arquivo = pasta / f"{secrets.token_hex(16)}{extensao}"
    arquivo.write_bytes(corpo)
    dados = s.EvidenciaIn(tipo=tipo, url=f"arquivo:{arquivo.relative_to(UPLOAD_DIR)}", lat=lat, lng=lng,
                          capturada_em=capturada_em, origem="CAMERA")
    try:
        return sv.registrar_evidencia(db, chamado_id, tecnico_id, dados, t)
    except sv.RegraNegocio:
        arquivo.unlink(missing_ok=True)
        raise


@app.get("/evidencias/{evidencia_id}/foto", tags=["chamado"])
def ver_foto(evidencia_id: int, db: DB, u: Usuario):
    evidencia = sv.obter(db, m.Evidencia, evidencia_id)
    if not auth.pode_ver_chamado(u, evidencia.chamado):
        raise sv.RegraNegocio("Acesso negado", 403)
    if not evidencia.url.startswith("arquivo:"):
        raise sv.RegraNegocio("Evidência sem arquivo armazenado", 404)
    caminho = (UPLOAD_DIR / evidencia.url.removeprefix("arquivo:")).resolve()
    if UPLOAD_DIR.resolve() not in caminho.parents or not caminho.is_file():
        raise sv.RegraNegocio("Arquivo não encontrado", 404)
    return FileResponse(caminho, headers={"Cache-Control": "private, max-age=3600"})


@app.post("/chamados/{chamado_id}/concluir", response_model=s.ChamadoOut, tags=["tecnico"])
def concluir(chamado_id: int, dados: s.ConclusaoIn, db: DB, t: Agora, u: Usuario, gw: GW):
    chamado = sv.concluir(db, chamado_id, auth.tecnico_id(u), dados, t)
    if gw is not None:
        financeiro.cobrar_os(db, gw, chamado, t)  # falha do gateway não desfaz a OS
    return chamado


# ---------- Administração ----------

@app.patch("/admin/tecnicos/{tecnico_id}", response_model=s.TecnicoOut, tags=["admin"])
def admin_tecnico(tecnico_id: int, dados: s.AdminTecnicoIn, db: DB, u: Usuario):
    auth.exigir_admin(u)
    tecnico = sv.obter(db, m.Tecnico, tecnico_id)
    if dados.parceiro_ancora is not None:
        tecnico.parceiro_ancora = dados.parceiro_ancora
    if dados.carteira_id is not None:
        tecnico.carteira_id = dados.carteira_id.strip() or None
    db.commit()
    return tecnico


@app.post("/escrow/liberar", response_model=s.EscrowOut, tags=["admin"])
def liberar_escrow(db: DB, t: Agora, u: Usuario, gw: GW):
    """Rodar diariamente (cron): libera retenções vencidas e faz as transferências pendentes do escrow."""
    auth.exigir_admin(u)
    resultado = {"liberados": sv.liberar_escrow(db, t)}
    if gw is not None:
        resultado |= financeiro.movimentar_escrow(db, gw)
    return resultado


# ---------- Cobranças ----------

def _cobranca(c: m.Cobranca) -> dict:
    return s.CobrancaOut.model_validate(c).model_dump() | {"chamados": [p.chamado_id for p in c.pagamentos]}


def _exigir_gateway(gw):
    if gw is None:
        raise sv.RegraNegocio("Gateway de pagamento não configurado", 503)
    return gw


@app.get("/clientes/{cliente_id}/cobrancas", response_model=list[s.CobrancaOut], tags=["cliente"])
def cobrancas_cliente(cliente_id: int, db: DB, u: Usuario):
    auth.exigir_cliente(u, cliente_id)
    cobrancas = db.query(m.Cobranca).filter_by(cliente_id=cliente_id).order_by(m.Cobranca.criada_em.desc()).all()
    return [_cobranca(c) for c in cobrancas]


@app.get("/admin/cobrancas", response_model=list[s.CobrancaOut], tags=["admin"])
def cobrancas_admin(db: DB, u: Usuario, status: StatusCobranca | None = None):
    auth.exigir_admin(u)
    q = db.query(m.Cobranca)
    if status:
        q = q.filter_by(status=status)
    return [_cobranca(c) for c in q.order_by(m.Cobranca.criada_em.desc()).all()]


@app.post("/admin/cobrancas/fechar-mes", response_model=s.CobrancaOut, status_code=201, tags=["admin"])
def fechar_mes(dados: s.FecharMesIn, db: DB, t: Agora, u: Usuario, gw: GW):
    """Fatura consolidada: uma cobrança com todas as OS do mês, split por técnico."""
    auth.exigir_admin(u)
    ano, mes = map(int, dados.mes.split("-"))
    return _cobranca(financeiro.fechar_mes(db, _exigir_gateway(gw), dados.cliente_id, ano, mes, t))


@app.post("/admin/cobrancas/{cobranca_id}/reenviar", response_model=s.CobrancaOut, tags=["admin"])
def reenviar(cobranca_id: int, db: DB, u: Usuario, gw: GW):
    auth.exigir_admin(u)
    return _cobranca(financeiro.enviar(db, _exigir_gateway(gw), sv.obter(db, m.Cobranca, cobranca_id)))


@app.post("/tecnicos/{tecnico_id}/conta-recebimento", response_model=s.TecnicoOut, tags=["tecnico"])
def criar_conta_recebimento(tecnico_id: int, dados: s.ContaRecebimentoIn, db: DB, u: Usuario, gw: GW):
    """Abre a subconta do técnico no gateway, onde ele recebe o split de cada OS."""
    auth.exigir_proprio_tecnico(u, tecnico_id)
    tecnico = sv.obter(db, m.Tecnico, tecnico_id)
    if tecnico.carteira_id:
        raise sv.RegraNegocio("Conta de recebimento já cadastrada")
    email = db.query(m.Usuario.email).filter_by(tecnico_id=tecnico.id).scalar()
    try:
        tecnico.carteira_id = _exigir_gateway(gw).criar_subconta(gateway.DadosSubconta(
            nome=tecnico.nome, email=email, cnpj=tecnico.cnpj, **dados.model_dump()))
    except gateway.ErroGateway as e:
        raise sv.RegraNegocio(str(e), 502) from e
    db.commit()
    return tecnico


# ---------- Notas fiscais ----------

def _nota(n: m.NotaFiscal) -> dict:
    emitente = n.tecnico.nome if n.tecnico else "gridT (taxa de intermediação)"
    return s.NotaOut.model_validate(n).model_dump() | {"emitente": emitente}


def _nota_tecnico(db: Session, n: m.NotaFiscal) -> dict:
    cliente = n.cobranca.cliente
    gestor = next((x for x in cliente.solicitantes if x.limite_centavos is None), None)
    email = db.query(m.Usuario.email).filter_by(solicitante_id=gestor.id).scalar() if gestor else None
    return _nota(n) | {
        "tomador": {"razao_social": cliente.razao_social, "cnpj": cliente.cnpj, "email": email},
        "codigo_servico_sugerido": financeiro.CODIGO_SERVICO_TECNICO,
        "referencia_cobranca": n.cobranca.referencia,
    }


@app.get("/clientes/{cliente_id}/notas", response_model=list[s.NotaOut], tags=["cliente"])
def notas_cliente(cliente_id: int, db: DB, u: Usuario):
    auth.exigir_cliente(u, cliente_id)
    notas = (db.query(m.NotaFiscal).join(m.Cobranca).filter(m.Cobranca.cliente_id == cliente_id)
             .order_by(m.NotaFiscal.criada_em.desc(), m.NotaFiscal.tipo).all())
    return [_nota(n) for n in notas]


@app.get("/tecnicos/{tecnico_id}/notas", response_model=list[s.NotaTecnicoOut], tags=["tecnico"])
def notas_tecnico(tecnico_id: int, db: DB, u: Usuario):
    auth.exigir_proprio_tecnico(u, tecnico_id)
    notas = db.query(m.NotaFiscal).filter_by(tecnico_id=tecnico_id).order_by(m.NotaFiscal.criada_em.desc()).all()
    return [_nota_tecnico(db, n) for n in notas]


@app.post("/notas/{nota_id}/informar", response_model=s.NotaOut, tags=["tecnico"])
def informar_nota(nota_id: int, dados: s.InformarNotaIn, db: DB, t: Agora, u: Usuario):
    """O técnico informa a NFS-e que emitiu no Emissor Nacional. Libera a retenção da garantia."""
    return _nota(financeiro.informar_nota_tecnico(db, nota_id, auth.tecnico_id(u), dados.numero.strip(),
                                                  dados.chave_acesso, t))


@app.get("/admin/notas", response_model=list[s.NotaOut], tags=["admin"])
def notas_admin(db: DB, u: Usuario, status: s.StatusNota | None = None):
    auth.exigir_admin(u)
    q = db.query(m.NotaFiscal)
    if status:
        q = q.filter_by(status=status)
    return [_nota(n) for n in q.order_by(m.NotaFiscal.criada_em.desc()).all()]


@app.post("/admin/notas/{nota_id}/reenviar", response_model=s.NotaOut, tags=["admin"])
def reenviar_nota(nota_id: int, db: DB, t: Agora, u: Usuario, gw: GW):
    auth.exigir_admin(u)
    return _nota(financeiro.emitir_nota_plataforma(db, _exigir_gateway(gw), sv.obter(db, m.NotaFiscal, nota_id), t))


@app.post("/webhooks/asaas", tags=["financeiro"])
async def webhook_asaas(request: Request, db: DB, t: Agora, gw: GW):
    """Notificações de pagamento do Asaas. Responde 200 a eventos que não interessam."""
    gw = _exigir_gateway(gw)
    try:
        corpo = await request.json()
    except ValueError:
        raise sv.RegraNegocio("Corpo inválido", 400)
    try:
        evento = gw.ler_webhook({k.lower(): v for k, v in request.headers.items()}, corpo)
    except PermissionError:
        raise sv.RegraNegocio("Token do webhook inválido", 401)
    if evento is None:
        return {"ok": True, "resultado": "ignorado"}
    try:
        resultado = financeiro.processar_evento(db, evento, t, gw)
    except IntegrityError:  # o mesmo evento chegou em paralelo e já foi gravado
        db.rollback()
        resultado = "repetido"
    return {"ok": True, "resultado": resultado}
