"""Estrategia opcional basada en IA gratuita (desactivada por defecto).

Características de seguridad y ahorro de cuota:
- Consulta al DecisorIA como máximo cada `intervalo_min_minutos` (defecto: 60 min)
  por par, tanto en modo live como en backtest.
- Reutiliza la misma decisión de vela para 'realista' y 'sin_comision' (sin llamadas duplicadas).
- Usa solo velas CERRADAS (sin mirar al futuro).
- Delega SIEMPRE las reglas de riesgo (máximo 20 %, stop-loss obligatorio,
  pérdida máxima diaria, whitelist) al GestorRiesgo en código.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from datos.agregador import GestorSeriesPar, calcular_ema, calcular_rsi
from estrategias.base import EstrategiaBase
from ia.decisor_ia import DecisorIA
from simulador.modelos import Accion, MotivoSalida, Senal, Vela


class EstrategiaIA(EstrategiaBase):
    """Envoltorio de EstrategiaBase que delega la señal en DecisorIA con throttling."""

    def __init__(
        self,
        decisor: DecisorIA,
        nombre: str = "Estrategia_IA",
        timeframe: str = "3m",
        intervalo_min_minutos: int = 60,
        take_profit_ratio_rr: float = 2.0,
        max_velas_abierta: Optional[int] = None,
        ultimas_velas_contexto: int = 12,
    ) -> None:
        super().__init__(nombre=nombre, timeframe=timeframe)
        self.decisor = decisor
        self.intervalo_min_ms = max(1, int(intervalo_min_minutos)) * 60_000
        self.take_profit_ratio_rr = float(take_profit_ratio_rr)
        self.max_velas_abierta = max_velas_abierta
        self.ultimas_velas_contexto = max(3, int(ultimas_velas_contexto))

        self._ultima_consulta_ms_por_par: Dict[str, int] = {}
        self._cache_decision_vela: Dict[Tuple[str, int], Dict[str, Any]] = {}
        self._ultimo_ts_diag_por_par: Dict[str, int] = {}

    def _obtener_serie_y_vwap(self, series: GestorSeriesPar) -> Tuple[List[Vela], List[float]]:
        if self.timeframe == "5m":
            return series.velas_5m, series.vwap_5m
        if self.timeframe == "3m":
            return series.velas_3m, series.vwap_3m
        return series.velas_1m, series.vwap_1m

    def _preparar_datos_recientes(
        self,
        par: str,
        velas: List[Vela],
        vwaps: List[float],
        tiene_posicion_abierta: bool,
    ) -> Dict[str, Any]:
        cierres = [v.close for v in velas]
        ema5 = calcular_ema(cierres, 5)[-1] if len(cierres) >= 5 else None
        ema13 = calcular_ema(cierres, 13)[-1] if len(cierres) >= 13 else None
        ema26 = calcular_ema(cierres, 26)[-1] if len(cierres) >= 26 else None
        rsi14 = calcular_rsi(cierres, 14)[-1] if len(cierres) >= 15 else None

        recientes = velas[-self.ultimas_velas_contexto :]
        return {
            "par": par,
            "timeframe": self.timeframe,
            "tiene_posicion_abierta": tiene_posicion_abierta,
            "precio_cierre_actual": round(velas[-1].close, 6),
            "vwap_diario_utc": round(vwaps[-1], 6) if vwaps else None,
            "indicadores": {
                "ema_5": round(ema5, 6) if ema5 is not None else None,
                "ema_13": round(ema13, 6) if ema13 is not None else None,
                "ema_26": round(ema26, 6) if ema26 is not None else None,
                "rsi_14": round(rsi14, 2) if rsi14 is not None else None,
            },
            "ultimas_velas_cerradas": [
                {
                    "fecha_utc": v.fecha_utc,
                    "o": round(v.open, 6),
                    "h": round(v.high, 6),
                    "l": round(v.low, 6),
                    "c": round(v.close, 6),
                    "v": round(v.volume, 4),
                }
                for v in recientes
            ],
        }

    def evaluar(
        self,
        par: str,
        series: GestorSeriesPar,
        tiene_posicion_abierta: bool,
    ) -> Senal:
        velas, vwaps = self._obtener_serie_y_vwap(series)
        if len(velas) < 5:
            return Senal(Accion.MANTENER, motivo="calentamiento_ia")

        ultima = velas[-1]
        clave_vela = (par, ultima.timestamp_ms)

        # Si ya consultamos en esta misma vela (p. ej. cartera realista -> sin_comision), reutilizamos.
        if clave_vela in self._cache_decision_vela:
            decision = self._cache_decision_vela[clave_vela]
        else:
            # Throttling estricto para proteger la capa gratuita.
            ultima_consulta = self._ultima_consulta_ms_por_par.get(par)
            if (
                ultima_consulta is not None
                and (ultima.timestamp_ms - ultima_consulta) < self.intervalo_min_ms
            ):
                return Senal(Accion.MANTENER, motivo="throttling_cuota_ia")

            datos = self._preparar_datos_recientes(
                par, velas, vwaps, tiene_posicion_abierta
            )
            decision = self.decisor.decidir(datos)
            self._ultima_consulta_ms_por_par[par] = ultima.timestamp_ms
            self._cache_decision_vela[clave_vela] = decision

            # Registrar diagnóstico: cond_1 = consultas IA, cond_2 = compras propuestas,
            # cond_3 = ventas propuestas, cond_todas = decisiones no-mantener.
            if self._ultimo_ts_diag_por_par.get(par) != ultima.timestamp_ms:
                self._ultimo_ts_diag_por_par[par] = ultima.timestamp_ms
                diag = self.obtener_diagnostico(par)
                diag.cond_1_ok += 1
                if decision["accion"] == "comprar":
                    diag.cond_2_ok += 1
                    diag.cond_todas_ok += 1
                elif decision["accion"] == "vender":
                    diag.cond_3_ok += 1
                    diag.cond_todas_ok += 1

        accion_str = decision["accion"]
        motivo = decision.get("motivo") or "decision_ia"

        if accion_str == "comprar":
            sl = float(decision["stop_loss_pct"])
            tp = (
                sl * self.take_profit_ratio_rr
                if self.take_profit_ratio_rr > 0.0 and sl > 0.0
                else None
            )
            return Senal(
                accion=Accion.COMPRAR,
                porcentaje_cartera=float(decision["porcentaje_cartera"]),
                stop_loss_pct=sl,
                take_profit_pct=tp,
                max_velas_abierta=self.max_velas_abierta,
                motivo=f"ia:{motivo}",
            )

        if accion_str == "vender":
            return Senal(
                accion=Accion.VENDER,
                motivo=MotivoSalida.CRUCE.value,
            )

        return Senal(Accion.MANTENER, motivo=f"ia:{motivo}")
