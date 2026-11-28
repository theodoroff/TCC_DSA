import os
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


def normalizar_url(url: str) -> str:
    """Aceita a URL no formato que provedores costumam entregar (postgres://...) e usa o psycopg 3."""
    for prefixo in ("postgres://", "postgresql://"):
        if url.startswith(prefixo):
            return "postgresql+psycopg://" + url.removeprefix(prefixo)
    return url


DATABASE_URL = normalizar_url(os.environ.get("GRIDT_DATABASE_URL", "sqlite:///./gridt.db"))


class Base(DeclarativeBase):
    pass


def eh_sqlite(url: str = DATABASE_URL) -> bool:
    return url.startswith("sqlite")


def criar_engine(url: str = DATABASE_URL):
    if eh_sqlite(url):
        return create_engine(url, connect_args={"check_same_thread": False})
    # pool_pre_ping descarta conexões que o banco fechou (reinício, ociosidade).
    return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)


engine = criar_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_session() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session
