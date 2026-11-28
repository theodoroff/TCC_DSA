"""Rotinas agendadas.

  python -m gridt.tarefas diaria       roda uma vez (para cron externo ou execução manual)
  python -m gridt.tarefas agendador    fica rodando e executa a diária todo dia às 06:00 (Brasília)

A diária libera as retenções de garantia vencidas e, com o gateway ligado, faz as
transferências pendentes do escrow. Rodar mais de uma vez no mesmo dia é seguro: cada
pagamento só é liberado e transferido uma vez.
"""

import logging
import sys
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from . import financeiro, gateway
from . import services as sv
from .db import SessionLocal

FUSO = ZoneInfo("America/Sao_Paulo")
HORA = 6

log = logging.getLogger("gridt.tarefas")


def diaria() -> dict:
    agora = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as session:
        liberados = sv.liberar_escrow(session, agora)
        resultado = {"liberados": len(liberados)}
        gw = gateway.do_ambiente()
        if gw is not None:
            resultado |= financeiro.movimentar_escrow(session, gw)
    log.info("rotina diária: %s", resultado)
    return resultado


def proxima_execucao(agora: datetime) -> datetime:
    """Próximo horário das 06:00 em Brasília, a partir de `agora` (com fuso)."""
    local = agora.astimezone(FUSO)
    alvo = local.replace(hour=HORA, minute=0, second=0, microsecond=0)
    if alvo <= local:
        alvo += timedelta(days=1)
    return alvo


def agendador() -> None:
    log.info("agendador iniciado; rotina diária às %02d:00 (Brasília)", HORA)
    while True:
        alvo = proxima_execucao(datetime.now(UTC))
        log.info("próxima execução: %s", alvo.isoformat())
        time.sleep(max(1.0, (alvo - datetime.now(UTC)).total_seconds()))
        try:
            diaria()
        except Exception:  # uma falha não pode parar o agendador; tenta de novo amanhã
            log.exception("rotina diária falhou")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    comando = sys.argv[1] if len(sys.argv) > 1 else ""
    if comando == "diaria":
        diaria()
    elif comando == "agendador":
        agendador()
    else:
        sys.exit("uso: python -m gridt.tarefas [diaria|agendador]")
