"""Precificação dinâmica (PRD, Módulo C).

Preço = base da categoria × complexidade × urgência × fator de horário
        + deslocamento acima da franquia + bônus de transbordo.

Todos os valores em centavos (int) para evitar erro de arredondamento.
Os números são a "tabela v1" do piloto concierge: calibrar com OS reais.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .enums import Categoria, Complexidade, Urgencia

FUSO = ZoneInfo("America/Sao_Paulo")

BASE_CENTAVOS: dict[Categoria, int] = {
    Categoria.HVAC: 35_000,
    Categoria.ELETRICA: 30_000,
    Categoria.SDAI: 40_000,
    Categoria.CFTV: 28_000,
    Categoria.BMS: 45_000,
}

FATOR_COMPLEXIDADE: dict[Complexidade, float] = {
    Complexidade.BAIXA: 1.0,
    Complexidade.MEDIA: 1.35,
    Complexidade.ALTA: 1.8,
}

FATOR_URGENCIA: dict[Urgencia, float] = {
    Urgencia.AGENDADO: 1.0,
    Urgencia.MESMO_DIA: 1.25,
    Urgencia.EMERGENCIAL: 1.6,
}

FATOR_FORA_HORARIO = 1.3  # antes das 8h, depois das 18h, sábado e domingo
INICIO_COMERCIAL, FIM_COMERCIAL = 8, 18

FRANQUIA_KM = 5.0
CENTAVOS_POR_KM = 250


@dataclass(frozen=True)
class Preco:
    base: int
    fator_complexidade: float
    fator_urgencia: float
    fator_horario: float
    deslocamento: int
    bonus_transbordo: int
    total: int


def fora_do_horario_comercial(quando_utc: datetime) -> bool:
    if quando_utc.tzinfo is None:
        quando_utc = quando_utc.replace(tzinfo=timezone.utc)
    local = quando_utc.astimezone(FUSO)
    return local.weekday() >= 5 or not (INICIO_COMERCIAL <= local.hour < FIM_COMERCIAL)


def calcular_preco(
    categoria: Categoria,
    complexidade: Complexidade,
    urgencia: Urgencia,
    quando_utc: datetime,
    distancia_km: float = 0.0,
    bonus_pct: float = 0.0,
) -> Preco:
    base = BASE_CENTAVOS[categoria]
    fc = FATOR_COMPLEXIDADE[complexidade]
    fu = FATOR_URGENCIA[urgencia]
    fh = FATOR_FORA_HORARIO if fora_do_horario_comercial(quando_utc) else 1.0

    servico = round(base * fc * fu * fh)
    deslocamento = round(max(0.0, distancia_km - FRANQUIA_KM) * CENTAVOS_POR_KM)
    bonus = round(servico * bonus_pct)
    return Preco(
        base=base,
        fator_complexidade=fc,
        fator_urgencia=fu,
        fator_horario=fh,
        deslocamento=deslocamento,
        bonus_transbordo=bonus,
        total=servico + deslocamento + bonus,
    )
