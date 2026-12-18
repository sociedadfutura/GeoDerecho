"""Catálogos fijos compartidos por el backend y el formulario."""
from __future__ import annotations

TIPOS: dict[str, str] = {
    "transito": "Tránsito",
    "trafico": "Tráfico",
    "accidental": "Accidental",
    "asesinato": "Asesinato",
    "robo": "Robo",
    "violencia": "Violencia",
    "violacion": "Violación",
    "ambiental": "Ambiental",
    "otro": "Otro",
}

COLORES: dict[str, str] = {
    "transito": "#f59e0b",
    "trafico": "#06b6d4",
    "accidental": "#3b82f6",
    "asesinato": "#ef4444",
    "robo": "#8b5cf6",
    "violencia": "#ec4899",
    "violacion": "#a855f7",
    "ambiental": "#10b981",
    "otro": "#64748b",
}

GRAVEDADES: list[tuple[str, str]] = [
    ("muerte", "Muerte"),
    ("alta", "Alta"),
    ("media", "Media"),
    ("baja", "Baja"),
]

PRECISIONES: list[tuple[str, str]] = [
    ("dia", "Día exacto"),
    ("mes", "Mes"),
    ("anio", "Año"),
    ("desconocida", "Desconocida"),
]

ESTADOS_QA: list[tuple[str, str]] = [
    ("pendiente", "Pendiente"),
    ("automatico", "Automático"),
    ("revisado", "Revisado (público)"),
    ("rechazado", "Rechazado"),
    ("sin_direccion", "Sin dirección"),
]

# Límites aproximados de Nicaragua: solo se usan para avisar, no para bloquear.
NICARAGUA_BBOX = (-87.8, 10.5, -82.5, 15.5)


def dentro_de_nicaragua(lat: float | None, lon: float | None) -> bool | None:
    if lat is None or lon is None:
        return None
    oeste, sur, este, norte = NICARAGUA_BBOX
    return oeste <= lon <= este and sur <= lat <= norte
