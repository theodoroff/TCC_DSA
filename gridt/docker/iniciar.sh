#!/bin/sh
# api: aplica as migrações e sobe a API. tarefas: agendador da rotina diária.
set -eu
case "${1:-api}" in
  api)
    alembic upgrade head
    exec uvicorn gridt.main:app --host 0.0.0.0 --port 8000 \
      --workers "${GRIDT_WORKERS:-2}" --proxy-headers --forwarded-allow-ips "*"
    ;;
  tarefas)
    exec python -m gridt.tarefas agendador
    ;;
  *)
    exec "$@"
    ;;
esac
