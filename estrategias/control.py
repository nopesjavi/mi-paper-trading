"""Estrategias de control (referencia para evaluar si las estrategias aportan ventaja)."""

from __future__ import annotations

import hashlib
import random
from typing import Dict

from datos.agregador import GestorSeriesPar
from estrategias.base import EstrategiaBase
from simulador.modelos import Accion, Senal


class EstrategiaComprarYMantener(EstrategiaBase):
    """Benchmark puro: compra con el 100 % en la primera vela y mantiene hasta el final.

    - Sin stop-loss ni límite del 20 %.
    - Valorada a precio de mercado en cada vela.
    - En cartera 'realista' paga comisión y slippage al comprar y en la venta final.
    - En cartera 'sin_comision' no paga ni comisión ni slippage.
    """

    def __init__(self, nombre: str = "ComprarYMantener") -> None:
        super().__init__(nombre=nombre, timeframe="1m")

    @property
    def es_buy_and_hold(self) -> bool:
        return True

    def evaluar(
        self,
        par: str,
        series: GestorSeriesPar,
        tiene_posicion_abierta: bool,
    ) -> Senal:
        if not tiene_posicion_abierta and len(series.velas_1m) >= 1:
            precio = series.velas_1m[-1].close
            return Senal(
                accion=Accion.COMPRAR,
                porcentaje_cartera=100.0,
                stop_loss_pct=None,
                take_profit_pct=None,
                max_velas_abierta=None,
                motivo=f"Referencia Comprar y Mantener: compra inicial del 100 % en vela cerrada a {precio:.6g} sin stop-loss.",
                es_benchmark_buy_and_hold=True,
            )
        return Senal(accion=Accion.MANTENER, motivo="mantener_buy_and_hold")


class EstrategiaAleatoria(EstrategiaBase):
    """Control aleatorio con semilla fija reproducible por par.

    Usa un generador determinista derivado de (semilla, par) y recuerda la última
    vela evaluada por par para producir la misma secuencia de decisiones en
    ambas carteras paralelas ('realista' y 'sin_comision').
    """

    def __init__(
        self,
        nombre: str = "Aleatoria",
        semilla: int = 42,
        probabilidad_compra: float = 0.05,
        porcentaje_cartera: float = 20.0,
        stop_loss_pct: float = 0.5,
        take_profit_pct: float = 1.0,
        max_velas_abierta: int = 30,
    ) -> None:
        super().__init__(nombre=nombre, timeframe="1m")
        self.semilla = int(semilla)
        self.probabilidad_compra = float(probabilidad_compra)
        self.porcentaje_cartera = float(porcentaje_cartera)
        self.stop_loss_pct = float(stop_loss_pct)
        self.take_profit_pct = float(take_profit_pct)
        self.max_velas_abierta = int(max_velas_abierta)

        self._rng_por_par: Dict[str, random.Random] = {}
        self._ultimo_roll_por_par: Dict[str, tuple] = {}

    def _obtener_roll(self, par: str, timestamp_ms: int) -> float:
        """Devuelve un único valor aleatorio en [0, 1) por (par, timestamp_ms)."""
        prev = self._ultimo_roll_por_par.get(par)
        if prev is not None and prev[0] == timestamp_ms:
            return prev[1]

        if par not in self._rng_por_par:
            digest = hashlib.sha256(f"{self.semilla}:{par}".encode("utf-8")).digest()
            semilla_par = int.from_bytes(digest[:8], "big")
            self._rng_por_par[par] = random.Random(semilla_par)

        valor = self._rng_por_par[par].random()
        self._ultimo_roll_por_par[par] = (timestamp_ms, valor)
        return valor

    def evaluar(
        self,
        par: str,
        series: GestorSeriesPar,
        tiene_posicion_abierta: bool,
    ) -> Senal:
        if not series.velas_1m:
            return Senal(Accion.MANTENER, motivo="sin_datos")

        ultima = series.velas_1m[-1]
        roll = self._obtener_roll(par, ultima.timestamp_ms)

        if not tiene_posicion_abierta and roll < self.probabilidad_compra:
            return Senal(
                accion=Accion.COMPRAR,
                porcentaje_cartera=self.porcentaje_cartera,
                stop_loss_pct=self.stop_loss_pct,
                take_profit_pct=self.take_profit_pct,
                max_velas_abierta=self.max_velas_abierta,
                motivo=(
                    f"Control aleatorio (semilla {self.semilla}): tirada {roll:.3f} < "
                    f"{self.probabilidad_compra:.2f} | SL {self.stop_loss_pct:.2f}%, TP {self.take_profit_pct:.2f}%."
                ),
            )

        return Senal(Accion.MANTENER, motivo="espera_aleatoria")
