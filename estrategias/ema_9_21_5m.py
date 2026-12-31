"""Estrategia C (velas 5m): Cruce EMA 9/21 con filtro numérico anti-lateralidad.

Reglas (sobre velas 5m CERRADAS construidas desde 1m alineadas a UTC):
- Entrada larga:
  1. EMA9 cruza hacia arriba a EMA21 (ema9[t-1] <= ema21[t-1] y ema9[t] > ema21[t]).
  2. Filtro de pendiente mínima: la EMA21 no está plana ni cayendo
     ((ema21[t] - ema21[t-1]) / ema21[t-1] * 100 >= pendiente_min_ema21_pct).
  3. Filtro anti-enredo: separación mínima entre EMA9 y EMA21 tras el cruce
     ((ema9[t] - ema21[t]) / ema21[t] * 100 >= separacion_min_emas_pct).
- Salida:
  - Cruce contrario (EMA9 cruza hacia abajo a EMA21, motivo='cruce'),
    o stop-loss / objetivo con relación riesgo-beneficio 1:2 (comprobados intravela 1m).
"""

from __future__ import annotations

from typing import Dict

from datos.agregador import GestorSeriesPar, calcular_ema
from estrategias.base import EstrategiaBase
from simulador.modelos import Accion, MotivoSalida, Senal


class EstrategiaEma9215m(EstrategiaBase):
    """Estrategia C en velas de 5 minutos con filtro de medias no planas."""

    def __init__(
        self,
        nombre: str = "EMA_9_21_5m",
        ema_rapida: int = 9,
        ema_lenta: int = 21,
        pendiente_min_ema21_pct: float = 0.01,
        separacion_min_emas_pct: float = 0.02,
        porcentaje_cartera: float = 20.0,
        stop_loss_pct: float = 0.6,
        take_profit_pct: float = 1.2,
    ) -> None:
        super().__init__(nombre=nombre, timeframe="5m")
        self.ema_rapida = int(ema_rapida)
        self.ema_lenta = int(ema_lenta)
        self.pendiente_min_ema21_pct = float(pendiente_min_ema21_pct)
        self.separacion_min_emas_pct = float(separacion_min_emas_pct)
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
        velas = series.velas_5m
        min_velas = self.ema_lenta + 2
        if len(velas) < min_velas:
            return Senal(Accion.MANTENER, motivo="calentamiento_5m")

        cierres = [v.close for v in velas]
        e9 = calcular_ema(cierres, self.ema_rapida)
        e21 = calcular_ema(cierres, self.ema_lenta)

        if any(x is None for x in (e9[-2], e9[-1], e21[-2], e21[-1])) or e21[-2] <= 0.0 or e21[-1] <= 0.0:
            return Senal(Accion.MANTENER, motivo="indicadores_5m_incompletos")

        vela_actual = velas[-1]

        # Condición 1: cruce alcista EMA9 sobre EMA21.
        cond_1_cruce = e9[-2] <= e21[-2] and e9[-1] > e21[-1]

        # Condición 2: pendiente mínima positiva de EMA21 (no plana).
        pendiente_pct = ((e21[-1] - e21[-2]) / e21[-2]) * 100.0
        cond_2_pendiente = pendiente_pct >= self.pendiente_min_ema21_pct

        # Condición 3: separación mínima entre EMA9 y EMA21 (no enredadas).
        separacion_pct = ((e9[-1] - e21[-1]) / e21[-1]) * 100.0
        cond_3_separacion = separacion_pct >= self.separacion_min_emas_pct

        cond_todas = cond_1_cruce and cond_2_pendiente and cond_3_separacion

        if self._ultimo_ts_diag_por_par.get(par) != vela_actual.timestamp_ms:
            self._ultimo_ts_diag_por_par[par] = vela_actual.timestamp_ms
            diag = self.obtener_diagnostico(par)
            if cond_1_cruce:
                diag.cond_1_ok += 1
            if cond_2_pendiente:
                diag.cond_2_ok += 1
            if cond_3_separacion:
                diag.cond_3_ok += 1
            if cond_todas:
                diag.cond_todas_ok += 1

        # Salida por cruce contrario (EMA9 cae por debajo de EMA21).
        if tiene_posicion_abierta:
            if e9[-2] >= e21[-2] and e9[-1] < e21[-1]:
                return Senal(accion=Accion.VENDER, motivo=MotivoSalida.CRUCE.value)
            return Senal(Accion.MANTENER, motivo="posicion_abierta_5m")

        if cond_todas:
            return Senal(
                accion=Accion.COMPRAR,
                porcentaje_cartera=self.porcentaje_cartera,
                stop_loss_pct=self.stop_loss_pct,
                take_profit_pct=self.take_profit_pct,
                motivo=(
                    f"5m cruce alcista: EMA{self.ema_rapida} ({e9[-1]:.6g}) > EMA{self.ema_lenta} ({e21[-1]:.6g}) | "
                    f"Pendiente EMA{self.ema_lenta}={pendiente_pct:+.3f}% y separación={separacion_pct:.3f}% (no plana)."
                ),
            )

        return Senal(Accion.MANTENER, motivo="sin_senal_5m")
