"""Estrategia B (velas 3m): Cruce EMA 5/13/26 + filtro VWAP + RSI(14) > 50.

Módulo diseñado de forma desacoplada (hereda de EstrategiaBase) para poder ser
reemplazado limpiamente en la Fase 4 por la estrategia basada en tu prompt de IA
sin modificar el motor ni las reglas de riesgo.

Reglas (sobre velas 3m CERRADAS construidas desde 1m alineadas a UTC):
- Entrada larga:
  1. EMA5 cruza hacia arriba a EMA13 y EMA26 (en la vela actual EMA5 > EMA13 y
     EMA5 > EMA26, y en la vela previa EMA5 no estaba por encima de ambas).
  2. Precio de cierre > VWAP diario UTC.
  3. RSI(14) > 50.
- Salida:
  - Cuando EMA5 cruza hacia abajo a EMA13 (motivo='cruce'), o por stop-loss /
    objetivo (comprobados intravela en cada vela 1m), lo que ocurra primero.
"""

from __future__ import annotations

from typing import Dict

from datos.agregador import GestorSeriesPar, calcular_ema, calcular_rsi
from estrategias.base import EstrategiaBase
from simulador.modelos import Accion, MotivoSalida, Senal


class EstrategiaEma51326Rsi3m(EstrategiaBase):
    """Estrategia B en velas de 3 minutos (fácilmente reemplazable por IA en Fase 4)."""

    def __init__(
        self,
        nombre: str = "EMA_5_13_26_RSI_3m",
        ema_rapida: int = 5,
        ema_media: int = 13,
        ema_lenta: int = 26,
        rsi_periodo: int = 14,
        rsi_minimo: float = 50.0,
        porcentaje_cartera: float = 20.0,
        stop_loss_pct: float = 0.5,
        take_profit_pct: float = 1.0,
    ) -> None:
        super().__init__(nombre=nombre, timeframe="3m")
        self.ema_rapida = int(ema_rapida)
        self.ema_media = int(ema_media)
        self.ema_lenta = int(ema_lenta)
        self.rsi_periodo = int(rsi_periodo)
        self.rsi_minimo = float(rsi_minimo)
        self.porcentaje_cartera = float(porcentaje_cartera)
        self.stop_loss_pct = float(stop_loss_pct)
        self.take_profit_pct = float(take_profit_pct)

        self._ultimo_ts_diag_por_par: Dict[str, int] = {}

    def evaluar(
        self,
        par: str,
        series: GestorSeriesPar,
        tiene_posicion_abierta: bool,
    ) -> Senal:
        velas = series.velas_3m
        vwaps = series.vwap_3m
        min_velas = max(self.ema_lenta, self.rsi_periodo) + 2
        if len(velas) < min_velas or len(vwaps) < len(velas):
            return Senal(Accion.MANTENER, motivo="calentamiento_3m")

        cierres = [v.close for v in velas]
        e5 = calcular_ema(cierres, self.ema_rapida)
        e13 = calcular_ema(cierres, self.ema_media)
        e26 = calcular_ema(cierres, self.ema_lenta)
        rsis = calcular_rsi(cierres, self.rsi_periodo)

        if any(x is None for x in (e5[-2], e5[-1], e13[-2], e13[-1], e26[-2], e26[-1], rsis[-1])):
            return Senal(Accion.MANTENER, motivo="indicadores_3m_incompletos")

        vela_actual = velas[-1]
        vwap_actual = vwaps[-1]

        # Condición 1: EMA5 cruza hacia arriba a EMA13 y EMA26.
        estaba_encima_ambas = e5[-2] > e13[-2] and e5[-2] > e26[-2]
        ahora_encima_ambas = e5[-1] > e13[-1] and e5[-1] > e26[-1]
        cond_1_cruce = (not estaba_encima_ambas) and ahora_encima_ambas

        # Condición 2: precio por encima del VWAP.
        cond_2_vwap = vela_actual.close > vwap_actual

        # Condición 3: RSI por encima del mínimo configurado (50 por defecto).
        cond_3_rsi = rsis[-1] > self.rsi_minimo

        cond_todas = cond_1_cruce and cond_2_vwap and cond_3_rsi

        if self._ultimo_ts_diag_por_par.get(par) != vela_actual.timestamp_ms:
            self._ultimo_ts_diag_por_par[par] = vela_actual.timestamp_ms
            diag = self.obtener_diagnostico(par)
            if cond_1_cruce:
                diag.cond_1_ok += 1
            if cond_2_vwap:
                diag.cond_2_ok += 1
            if cond_3_rsi:
                diag.cond_3_ok += 1
            if cond_todas:
                diag.cond_todas_ok += 1

        # Salida por cruce a la baja de EMA5 bajo EMA13.
        if tiene_posicion_abierta:
            if e5[-2] >= e13[-2] and e5[-1] < e13[-1]:
                return Senal(accion=Accion.VENDER, motivo=MotivoSalida.CRUCE.value)
            return Senal(Accion.MANTENER, motivo="posicion_abierta_3m")

        if cond_todas:
            return Senal(
                accion=Accion.COMPRAR,
                porcentaje_cartera=self.porcentaje_cartera,
                stop_loss_pct=self.stop_loss_pct,
                take_profit_pct=self.take_profit_pct,
                motivo=(
                    f"3m cruce alcista: EMA{self.ema_rapida} ({e5[-1]:.6g}) superó EMA{self.ema_media} "
                    f"({e13[-1]:.6g}) y EMA{self.ema_lenta} ({e26[-1]:.6g}) | Cierre {vela_actual.close:.6g} > "
                    f"VWAP {vwap_actual:.6g} | RSI({self.rsi_periodo})={rsis[-1]:.1f} > {self.rsi_minimo:.0f}."
                ),
            )

        return Senal(Accion.MANTENER, motivo="sin_senal_3m")
