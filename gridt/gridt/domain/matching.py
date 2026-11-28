"""Motor de match e contingência (PRD, seção 5).

Nível 0  match normal no raio base da urgência
Nível 1  transbordo: raio ampliado + bônus de tarifa
Nível 2  empresas parceiras âncoras (raio maior, sem bônus)
Nível 3  ninguém disponível: suporte remoto por vídeo + visita prioritária

Chamados de garantia oferecem primeiro ao técnico original.
Recusar uma oferta nunca penaliza o técnico (mitigação do risco trabalhista).
"""

from dataclasses import dataclass, field

from .enums import Categoria, NivelContingencia, Urgencia
from .geo import distancia_km

RAIO_BASE_KM: dict[Urgencia, float] = {
    Urgencia.EMERGENCIAL: 5.0,
    Urgencia.MESMO_DIA: 8.0,
    Urgencia.AGENDADO: 12.0,
}

# (multiplicador do raio, bônus sobre o serviço)
ETAPAS_TRANSBORDO: list[tuple[float, float]] = [(2.0, 0.10), (3.0, 0.20)]
RAIO_PARCEIRO_ANCORA_KM = 30.0
MAX_OFERTAS = 3


@dataclass(frozen=True)
class TecnicoDisponivel:
    id: int
    lat: float
    lng: float
    categorias_homologadas: frozenset[Categoria]
    disponivel: bool
    parceiro_ancora: bool = False


@dataclass(frozen=True)
class Candidato:
    tecnico_id: int
    distancia_km: float


@dataclass
class ResultadoMatch:
    nivel: NivelContingencia
    raio_km: float
    bonus_pct: float
    candidatos: list[Candidato] = field(default_factory=list)


def _no_raio(
    tecnicos: list[TecnicoDisponivel], lat: float, lng: float, raio: float
) -> list[Candidato]:
    achados = [
        Candidato(t.id, distancia_km(lat, lng, t.lat, t.lng)) for t in tecnicos
    ]
    return sorted((c for c in achados if c.distancia_km <= raio), key=lambda c: c.distancia_km)


def encontrar(
    categoria: Categoria,
    urgencia: Urgencia,
    lat: float,
    lng: float,
    tecnicos: list[TecnicoDisponivel],
    tecnico_garantia_id: int | None = None,
) -> ResultadoMatch:
    aptos = [t for t in tecnicos if t.disponivel and categoria in t.categorias_homologadas]
    base = RAIO_BASE_KM[urgencia]

    if tecnico_garantia_id is not None:
        original = [t for t in aptos if t.id == tecnico_garantia_id]
        achado = _no_raio(original, lat, lng, RAIO_PARCEIRO_ANCORA_KM)
        if achado:
            return ResultadoMatch(NivelContingencia.MATCH_NORMAL, RAIO_PARCEIRO_ANCORA_KM, 0.0, achado)

    autonomos = [t for t in aptos if not t.parceiro_ancora]
    achados = _no_raio(autonomos, lat, lng, base)
    if achados:
        return ResultadoMatch(NivelContingencia.MATCH_NORMAL, base, 0.0, achados[:MAX_OFERTAS])

    for multiplicador, bonus in ETAPAS_TRANSBORDO:
        raio = base * multiplicador
        achados = _no_raio(autonomos, lat, lng, raio)
        if achados:
            return ResultadoMatch(NivelContingencia.TRANSBORDO, raio, bonus, achados[:MAX_OFERTAS])

    ancoras = [t for t in aptos if t.parceiro_ancora]
    achados = _no_raio(ancoras, lat, lng, RAIO_PARCEIRO_ANCORA_KM)
    if achados:
        return ResultadoMatch(
            NivelContingencia.PARCEIRO_ANCORA, RAIO_PARCEIRO_ANCORA_KM, 0.0, achados[:MAX_OFERTAS]
        )

    return ResultadoMatch(NivelContingencia.SUPORTE_REMOTO, RAIO_PARCEIRO_ANCORA_KM, 0.0, [])
