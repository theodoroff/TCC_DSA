from math import asin, cos, radians, sin, sqrt

RAIO_TERRA_KM = 6371.0088


def distancia_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Distância em linha reta (haversine). Na Fase 2 trocar por matriz de rota (Maps/Mapbox)."""
    p1, p2 = radians(lat1), radians(lat2)
    dlat, dlng = p2 - p1, radians(lng2 - lng1)
    a = sin(dlat / 2) ** 2 + cos(p1) * cos(p2) * sin(dlng / 2) ** 2
    return 2 * RAIO_TERRA_KM * asin(sqrt(a))
