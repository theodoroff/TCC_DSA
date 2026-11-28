"""Migrações do banco. Uso: GRIDT_DATABASE_URL=... alembic upgrade head"""

from logging.config import fileConfig

from alembic import context

from gridt import models  # noqa: F401  (registra as tabelas no metadata)
from gridt.db import Base, DATABASE_URL, criar_engine

if context.config.config_file_name:
    fileConfig(context.config.config_file_name)

alvo = Base.metadata


def offline():
    context.configure(url=DATABASE_URL, target_metadata=alvo, literal_binds=True, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


def online():
    with criar_engine(DATABASE_URL).connect() as conexao:
        context.configure(connection=conexao, target_metadata=alvo, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


offline() if context.is_offline_mode() else online()
