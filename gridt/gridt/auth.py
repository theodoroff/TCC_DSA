"""Autenticação (senha + token de sessão) e regras de acesso por perfil.

Sem dependências externas: senha com scrypt (stdlib) e token opaco aleatório,
do qual o banco guarda só o SHA-256.
"""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from . import models as m
from .domain.enums import Papel
from .services import RegraNegocio

VALIDADE_TOKEN = timedelta(days=7)
_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}


def hash_senha(senha: str) -> str:
    sal = secrets.token_bytes(16)
    h = hashlib.scrypt(senha.encode(), salt=sal, **_SCRYPT)
    return f"scrypt${sal.hex()}${h.hex()}"


def senha_confere(senha: str, guardado: str) -> bool:
    _, sal, h = guardado.split("$")
    calculado = hashlib.scrypt(senha.encode(), salt=bytes.fromhex(sal), **_SCRYPT)
    return hmac.compare_digest(calculado.hex(), h)


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def criar_usuario(session: Session, email: str, senha: str, papel: Papel, **vinculo) -> m.Usuario:
    if len(senha) < 8:
        raise RegraNegocio("Senha precisa ter ao menos 8 caracteres", 422)
    email = email.strip().lower()
    if session.query(m.Usuario).filter_by(email=email).first():
        raise RegraNegocio("E-mail já cadastrado")
    usuario = m.Usuario(email=email, senha_hash=hash_senha(senha), papel=papel, **vinculo)
    session.add(usuario)
    return usuario


def login(session: Session, email: str, senha: str, agora: datetime) -> tuple[str, m.Usuario]:
    usuario = session.query(m.Usuario).filter_by(email=email.strip().lower()).first()
    if usuario is None or not senha_confere(senha, usuario.senha_hash):
        raise RegraNegocio("E-mail ou senha inválidos", 401)
    token = secrets.token_urlsafe(32)
    session.add(m.Token(hash=_sha(token), usuario_id=usuario.id, expira_em=agora + VALIDADE_TOKEN))
    session.commit()
    return token, usuario


def logout(session: Session, token: str) -> None:
    session.query(m.Token).filter_by(hash=_sha(token)).delete()
    session.commit()


def usuario_do_token(session: Session, token: str, agora: datetime) -> m.Usuario:
    registro = session.get(m.Token, _sha(token))
    if registro is None or registro.expira_em < agora:
        raise RegraNegocio("Sessão inválida ou expirada", 401)
    return registro.usuario


# ---------- Regras de acesso ----------

def _negar():
    raise RegraNegocio("Acesso negado", 403)


def eh_admin(u: m.Usuario) -> bool:
    return u.papel == Papel.ADMIN


def exigir_admin(u: m.Usuario) -> None:
    if not eh_admin(u):
        _negar()


def solicitante(u: m.Usuario) -> m.Solicitante:
    if u.papel != Papel.CLIENTE:
        _negar()
    return u.solicitante


def tecnico_id(u: m.Usuario) -> int:
    if u.papel != Papel.TECNICO:
        _negar()
    return u.tecnico_id


def exigir_cliente(u: m.Usuario, cliente_id: int) -> None:
    if eh_admin(u):
        return
    if u.papel != Papel.CLIENTE or u.solicitante.cliente_id != cliente_id:
        _negar()


def exigir_gestor_cliente(u: m.Usuario, cliente_id: int) -> None:
    """Gestor = solicitante sem limite de alçada: pode cadastrar pessoas da empresa."""
    exigir_cliente(u, cliente_id)
    if not eh_admin(u) and u.solicitante.limite_centavos is not None:
        raise RegraNegocio("Só o gestor (sem limite de alçada) cadastra solicitantes", 403)


def exigir_proprio_tecnico(u: m.Usuario, id_: int) -> None:
    if not eh_admin(u) and (u.papel != Papel.TECNICO or u.tecnico_id != id_):
        _negar()


def pode_ver_chamado(u: m.Usuario, chamado: m.Chamado) -> bool:
    if eh_admin(u):
        return True
    if u.papel == Papel.CLIENTE:
        return u.solicitante.cliente_id == chamado.ativo.cliente_id
    return chamado.tecnico_id == u.tecnico_id or any(o.tecnico_id == u.tecnico_id for o in chamado.ofertas)


def pode_ver_ativo(u: m.Usuario, ativo: m.Ativo) -> bool:
    """Cliente dono do ativo, ou técnico com OS desse ativo atribuída a ele."""
    if eh_admin(u):
        return True
    if u.papel == Papel.CLIENTE:
        return u.solicitante.cliente_id == ativo.cliente_id
    return any(c.tecnico_id == u.tecnico_id for c in ativo.chamados)
