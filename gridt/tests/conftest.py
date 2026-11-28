import os
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from gridt import db as gdb
from gridt.auth import criar_usuario
from gridt.domain.enums import Papel
from gridt.main import agora, app, obter_gateway

PAULISTA = (-23.5614, -46.6559)
FARIA_LIMA = (-23.5868, -46.6823)


def gerar_cnpj(base12: str) -> str:
    pesos1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]

    def dv(parcial, pesos):
        r = sum(int(n) * p for n, p in zip(parcial, pesos)) % 11
        return "0" if r < 2 else str(11 - r)

    d1 = dv(base12, pesos1)
    return base12 + d1 + dv(base12 + d1, [6] + pesos1)


class Relogio:
    def __init__(self, inicio: datetime):
        self.t = inicio

    def __call__(self) -> datetime:
        return self.t


@pytest.fixture
def relogio():
    # Terça-feira, 11h em São Paulo (14h UTC): horário comercial.
    return Relogio(datetime(2026, 12, 1, 14, 0))


@pytest.fixture
def client(relogio):
    url = os.environ.get("GRIDT_TESTE_DATABASE_URL")  # ex.: rodar a suíte contra um Postgres real
    if url:
        engine = gdb.criar_engine(gdb.normalizar_url(url))
        gdb.Base.metadata.drop_all(engine)
    else:
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    gdb.Base.metadata.create_all(engine)
    Sessao = sessionmaker(bind=engine, expire_on_commit=False)
    with Sessao() as s:
        criar_usuario(s, "admin@gridt.com.br", "admin-senha-123", Papel.ADMIN)
        s.commit()

    def sessao():
        with Sessao() as s:
            yield s

    app.dependency_overrides[gdb.get_session] = sessao
    app.dependency_overrides[agora] = relogio
    app.dependency_overrides[obter_gateway] = lambda: None  # financeiro manual, salvo nos testes do gateway
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture
def admin(client):
    r = client.post("/auth/login", json={"email": "admin@gridt.com.br", "senha": "admin-senha-123"})
    return {"Authorization": f"Bearer {r.json()['token']}"}
