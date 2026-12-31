"""Estrategia A (velas 1m): Rebote en VWAP + EMA de tendencia + cruce de RSI.

Reglas de entrada larga (solo sobre velas 1m CERRADAS):
1. Condición 1 (tendencia): cierre > EMA(ema_tendencia_periodo) [defecto: 50].
2. Condición 2 (rebote VWAP desde arriba): el precio toca o se acerca al VWAP
   desde arriba (vela previa cierra >= VWAP previo o apertura >= VWAP, y
   low <= VWAP * (1 + tolerancia)) y rebota cerrando por encima del VWAP.
3. Condición 3 (momentum RSI): RSI(rsi_periodo) cruza hacia arriba el nivel
   `rsi_nivel_entrada` (defecto: 30) desde abajo dentro de una ventana
   configurable de las últimas `rsi_ventana_cruce_velas` velas (defecto: 3; 1 = estricto).

Salidas:
- Objetivo de beneficio (defecto 0,6 %), stop-loss (defecto 0,3 %, relación 1:2)
  o cierre por tiempo tras `max_velas_abierta` velas (defecto 30).
- En la variante opcional A2 (RSI de 4 periodos con niveles 20/80), también
  cierra por señal cuando RSI >= `rsi_nivel_salida` (80).

Diagnóstico:
- Cuenta por separado cuántas velas cumplen cada condición (cond_1, cond_2,
  cond_3) y cuántas cumplen las tres a la vez (cond_todas), sin duplicar
  conteos entre las dos carteras paralelas ('realista' y 'sin_comision').
"""

from __future__ import annotations

from typing import Dict, Optional

from datos.agregador import GestorSeriesPar, calcular_ema, calcular_rsi
from estrategias.base import EstrategiaBase
from simulador.modelos import Accion, MotivoSalida, Senal


class EstrategiaVwapRsi1m(EstrategiaBase):
    """Estrategia A (1m) y su variante rápida A2 (RSI 4, 20/80)."""

    def __init__(
        self,
        nombre: str = "VWAP_RSI_1m",
        ema_tendencia_periodo: int = 50,
        vwap_tolerancia_pct: float = 0.05,
        rsi_periodo: int = 14,
        rsi_nivel_entrada: float = 30.0,
        rsi_nivel_salida: Optional[float] = None,
        rsi_ventana_cruce_velas: int = 3,
        porcentaje_cartera: float = 20.0,
        take_profit_pct: float = 0.6,
        stop_loss_pct: float = 0.3,
        max_velas_abierta: int = 30,
    ) -> None:
        super().__init__(nombre=nombre, timeframe="1m")
        self.ema_tendencia_periodo = int(ema_tendencia_periodo)
        self.vwap_tolerancia_pct = float(vwap_tolerancia_pct)
        self.rsi_periodo = int(rsi_periodo)
        self.rsi_nivel_entrada = float(rsi_nivel_entrada)
        self.rsi_nivel_salida = (
            float(rsi_nivel_salida) if rsi_nivel_salida is not None else None
        )
        self.rsi_ventana_cruce_velas = max(1, int(rsi_ventana_cruce_velas))
        self.porcentaje_cartera = float(porcentaje_cartera)
        self.take_profit_pct = float(take_profit_pct)
        self.stop_loss_pct = float(stop_loss_pct)
        self.max_velas_abierta = int(max_velas_abierta)

        # Evita contar dos veces la misma vela en diagnóstico si realista y sin_comision divergen.
        self._ultimo_ts_diag_por_par: Dict[str, int] = {}

    def _hubo_cruce_rsi_en_ventana(self, rsis: list) -> bool:
        """Comprueba si RSI cruzó hacia arriba `rsi_nivel_entrada` en las últimas N velas."""
        n = len(rsis)
        inicio = max(1, n - self.rsi_ventana_cruce_velas)
        for idx in range(inicio, n):
            prev_rsi = rsis[idx - 1]
            curr_rsi = rsis[idx]
            if prev_rsi is None or curr_rsi is None:
                continue
            if prev_rsi < self.rsi_nivel_entrada <= curr_rsi:
                return True
        return False

    def evaluar(
        self,
        par: str,
        series: GestorSeriesPar,
        tiene_posicion_abierta: bool,
    ) -> Senal:
        velas = series.velas_1m
        vwaps = series.vwap_1m
        min_velas = max(self.ema_tendencia_periodo, self.rsi_periodo + 2)
        if len(velas) < min_velas or len(vwaps) < len(velas):
            return Senal(Accion.MANTENER, motivo="calentamiento_indicadores")

        cierres = [v.close for v in velas]
        emas = calcular_ema(cierres, self.ema_tendencia_periodo)
        rsis = calcular_rsi(cierres, self.rsi_periodo)

        ema_actual = emas[-1]
        rsi_actual = rsis[-1]
        if ema_actual is None or rsi_actual is None:
            return Senal(Accion.MANTENER, motivo="indicadores_incompletos")

        vela_actual = velas[-1]
        vela_previa = velas[-2]
        vwap_actual = vwaps[-1]
        vwap_previo = vwaps[-2]

        # Condición 1: tendencia alcista (precio por encima de la EMA de tendencia).
        cond_1_ema = vela_actual.close > ema_actual

        # Condición 2: el precio viene desde arriba, toca o se acerca al VWAP y rebota cerrando por encima.
        tol = self.vwap_tolerancia_pct / 100.0
        viene_desde_arriba = (
            vela_previa.close >= vwap_previo or vela_actual.open >= vwap_actual
        )
        toca_o_acerca_vwap = vela_actual.low <= vwap_actual * (1.0 + tol)
        rebota_encima = vela_actual.close > vwap_actual
        cond_2_vwap = viene_desde_arriba and toca_o_acerca_vwap and rebota_encima

        # Condición 3: RSI cruza hacia arriba el nivel configurado desde abajo (en ventana N velas).
        cond_3_rsi = self._hubo_cruce_rsi_en_ventana(rsis)

        cond_todas = cond_1_ema and cond_2_vwap and cond_3_rsi

        # Registro de contadores de diagnóstico una sola vez por vela cerrada y par.
        if self._ultimo_ts_diag_por_par.get(par) != vela_actual.timestamp_ms:
            self._ultimo_ts_diag_por_par[par] = vela_actual.timestamp_ms
            diag = self.obtener_diagnostico(par)
            if cond_1_ema:
                diag.cond_1_ok += 1
            if cond_2_vwap:
                diag.cond_2_ok += 1
            if cond_3_rsi:
                diag.cond_3_ok += 1
            if cond_todas:
                diag.cond_todas_ok += 1

        # Salida opcional por sobrecompra RSI en variante rápida A2 (ej. RSI(4) >= 80).
        if tiene_posicion_abierta:
            if (
                self.rsi_nivel_salida is not None
                and rsi_actual >= self.rsi_nivel_salida
            ):
                return Senal(
                    accion=Accion.VENDER,
                    motivo=MotivoSalida.CRUCE.value,
                )
            return Senal(Accion.MANTENER, motivo="posicion_abierta_gestion_sl_tp_tiempo")

        if cond_todas:
            return Senal(
                accion=Accion.COMPRAR,
                porcentaje_cartera=self.porcentaje_cartera,
                stop_loss_pct=self.stop_loss_pct,
                take_profit_pct=self.take_profit_pct,
                max_velas_abierta=self.max_velas_abierta,
                motivo=(
                    f"1m alcista: cierre {vela_actual.close:.6g} > EMA({self.ema_tendencia_periodo}) "
                    f"{ema_actual:.6g}, rebote en VWAP {vwap_actual:.6g} y RSI({self.rsi_periodo})={rsi_actual:.1f} "
                    f"cruzó > {self.rsi_nivel_entrada:.0f} (ventana {self.rsi_ventana_cruce_velas}v)."
                ),
            )

        return Senal(Accion.MANTENER, motivo="sin_confluencia_vwap_rsi")
