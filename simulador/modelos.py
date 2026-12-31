"""Modelos de datos del simulador de paper trading."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, Optional


class Accion(str, Enum):
    """Acciones posibles emitidas por una estrategia (solo spot en largo)."""

    COMPRAR = "comprar"
    VENDER = "vender"
    MANTENER = "mantener"


class MotivoSalida(str, Enum):
    """Motivos estandarizados de cierre de una posición."""

    OBJETIVO = "objetivo"
    STOP = "stop"
    CRUCE = "cruce"
    TIEMPO = "tiempo"
    CIERRE_FINAL = "cierre_final"


class ModoCartera(str, Enum):
    """Tipos de cartera paralela para comparar ventaja bruta vs. neta."""

    REALISTA = "realista"
    SIN_COMISION = "sin_comision"


def ms_a_iso_utc(timestamp_ms: int) -> str:
    """Convierte un timestamp en milisegundos a cadena ISO-8601 en UTC."""
    dt = datetime.fromtimestamp(timestamp_ms / 1000.0, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def ms_a_fecha_utc(timestamp_ms: int) -> str:
    """Devuelve la fecha YYYY-MM-DD en UTC para un timestamp en milisegundos."""
    dt = datetime.fromtimestamp(timestamp_ms / 1000.0, tz=timezone.utc)
    return dt.strftime("%Y-%m-%d")


@dataclass(frozen=True)
class Vela:
    """Representa una vela OHLCV cerrada."""

    par: str
    timeframe: str
    timestamp_ms: int  # Marca de apertura exacta en UTC (ms)
    open: float
    high: float
    low: float
    close: float
    volume: float

    @property
    def fecha_utc(self) -> str:
        return ms_a_iso_utc(self.timestamp_ms)

    @property
    def dia_utc(self) -> str:
        return ms_a_fecha_utc(self.timestamp_ms)

    @property
    def precio_tipico(self) -> float:
        return (self.high + self.low + self.close) / 3.0


@dataclass
class Senal:
    """Decisión emitida por una estrategia tras el cierre de una vela."""

    accion: Accion
    porcentaje_cartera: float = 0.0  # 0..100
    stop_loss_pct: Optional[float] = None
    take_profit_pct: Optional[float] = None
    max_velas_abierta: Optional[int] = None
    motivo: str = ""
    es_benchmark_buy_and_hold: bool = False


@dataclass
class Posicion:
    """Posición larga abierta en una cartera virtual."""

    par: str
    cantidad: float
    precio_entrada: float
    timestamp_entrada_ms: int
    comision_entrada_eur: float
    coste_total_eur: float  # Efectivo descontado de la cartera al abrir
    stop_loss_precio: Optional[float] = None
    take_profit_precio: Optional[float] = None
    max_velas_abierta: Optional[int] = None
    velas_transcurridas: int = 0
    motivo_entrada: str = ""


@dataclass
class OperacionCerrada:
    """Registro completo de una operación cerrada (entrada + salida)."""

    id: str
    estrategia: str
    par: str
    cartera: str  # "realista" | "sin_comision"
    fecha_entrada: str
    precio_entrada: float
    fecha_salida: str
    precio_salida: float
    motivo_salida: str
    cantidad: float
    comision_pagada: float
    resultado_eur: float
    resultado_pct: float
    duracion_minutos: float
    por_que_entrada: str = ""
    por_que_salida: str = ""


@dataclass
class SnapshotCartera:
    """Valoración de una cartera en un instante concreto."""

    timestamp_ms: int
    fecha: str
    estrategia: str
    par: str
    cartera: str
    saldo_efectivo: float
    valor_total: float


@dataclass
class HuecoDatos:
    """Incidencia de red o hueco temporal detectado en la serie de velas 1m."""

    fecha_utc: str
    tipo: str  # "hueco_velas" | "error_red" | "agrupacion_descartada" | "respaldo_coingecko"
    par: str
    inicio_hueco_utc: str = ""
    fin_hueco_utc: str = ""
    velas_perdidas: int = 0
    detalle: str = ""


@dataclass
class ContadoresDiagnostico:
    """Contadores por estrategia/par para auditar frecuencia de condiciones."""

    cond_1_ok: int = 0
    cond_2_ok: int = 0
    cond_3_ok: int = 0
    cond_todas_ok: int = 0
    etiquetas: Dict[str, str] = field(default_factory=dict)
