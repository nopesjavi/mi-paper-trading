"""Reglas de gestión de riesgo aplicadas estrictamente en código.

Ninguna estrategia (ni de reglas ni la futura IA) puede saltarse estas reglas,
con la única excepción controlada del benchmark 'ComprarYMantener' (100 % inicial
sin stop-loss, explícitamente aprobada para medir la referencia de mercado).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional, Set, Tuple

from simulador.modelos import Accion, Senal


@dataclass(frozen=True)
class ResultadoValidacionRiesgo:
    """Resultado de validar una señal contra las reglas de riesgo."""

    aprobada: bool
    senal_ajustada: Senal
    motivo: str


class GestorRiesgo:
    """Valida todas las señales antes de permitir su ejecución en una cartera."""

    def __init__(self, pares_permitidos: Iterable[str], config_riesgo: Dict[str, Any]) -> None:
        self.pares_permitidos: Set[str] = {p.upper() for p in pares_permitidos}
        self.max_pct_por_operacion = float(
            config_riesgo.get("max_porcentaje_cartera_por_operacion", 20.0)
        )
        self.max_posiciones_abiertas = int(
            config_riesgo.get("max_posiciones_abiertas_por_cartera", 1)
        )
        self.stop_loss_obligatorio = bool(
            config_riesgo.get("stop_loss_obligatorio", True)
        )
        self.stop_loss_min_pct = float(config_riesgo.get("stop_loss_min_pct", 0.1))
        self.stop_loss_max_pct = float(config_riesgo.get("stop_loss_max_pct", 10.0))
        self.perdida_maxima_diaria_pct = float(
            config_riesgo.get("perdida_maxima_diaria_pct", 5.0)
        )

    def es_par_permitido(self, par: str) -> bool:
        return par.upper() in self.pares_permitidos

    def supera_perdida_diaria(
        self, valor_actual: float, valor_inicio_dia: Optional[float]
    ) -> bool:
        """Comprueba si la cartera ha superado el umbral de pérdida máxima diaria."""
        if valor_inicio_dia is None or valor_inicio_dia <= 0.0:
            return False
        caida_pct = ((valor_inicio_dia - valor_actual) / valor_inicio_dia) * 100.0
        return caida_pct >= self.perdida_maxima_diaria_pct

    def validar_senal(
        self,
        par: str,
        senal: Senal,
        tiene_posicion_abierta: bool,
        cartera_pausada: bool,
        saldo_efectivo: float,
    ) -> ResultadoValidacionRiesgo:
        """Aplica todas las salvaguardas en código antes de aceptar una orden."""
        if senal.accion == Accion.MANTENER:
            return ResultadoValidacionRiesgo(True, senal, "mantener")

        if not self.es_par_permitido(par):
            return ResultadoValidacionRiesgo(
                False,
                Senal(Accion.MANTENER, motivo="par_no_permitido"),
                f"Par '{par}' fuera de la lista permitida.",
            )

        # Vender siempre se permite si hay posición abierta (reducir riesgo nunca se bloquea).
        if senal.accion == Accion.VENDER:
            if not tiene_posicion_abierta:
                return ResultadoValidacionRiesgo(
                    False,
                    Senal(Accion.MANTENER, motivo="sin_posicion_para_vender"),
                    "No existe posición abierta para vender (solo spot en largo).",
                )
            return ResultadoValidacionRiesgo(True, senal, "venta_aprobada")

        # --- Validaciones de COMPRA ---
        if tiene_posicion_abierta and self.max_posiciones_abiertas <= 1:
            return ResultadoValidacionRiesgo(
                False,
                Senal(Accion.MANTENER, motivo="posicion_ya_abierta"),
                "Ya existe una posición abierta en esta cartera.",
            )

        if saldo_efectivo <= 0.0:
            return ResultadoValidacionRiesgo(
                False,
                Senal(Accion.MANTENER, motivo="sin_saldo"),
                "Saldo en efectivo insuficiente.",
            )

        # Benchmark puro "Comprar y mantener": 100 % inicial sin stop-loss ni tope del 20 %.
        if senal.es_benchmark_buy_and_hold:
            senal_ok = Senal(
                accion=Accion.COMPRAR,
                porcentaje_cartera=100.0,
                stop_loss_pct=None,
                take_profit_pct=None,
                max_velas_abierta=None,
                motivo=senal.motivo or "buy_and_hold_inicial",
                es_benchmark_buy_and_hold=True,
            )
            return ResultadoValidacionRiesgo(True, senal_ok, "benchmark_aprobado")

        if cartera_pausada:
            return ResultadoValidacionRiesgo(
                False,
                Senal(Accion.MANTENER, motivo="cartera_pausada_perdida_diaria"),
                "Cartera pausada por haber superado la pérdida máxima diaria.",
            )

        # Tope máximo de porcentaje por operación.
        pct = float(senal.porcentaje_cartera)
        if pct <= 0.0:
            return ResultadoValidacionRiesgo(
                False,
                Senal(Accion.MANTENER, motivo="tamano_invalido"),
                "Porcentaje de cartera <= 0.",
            )
        pct_topado = min(pct, self.max_pct_por_operacion)

        # Stop-loss obligatorio y acotado dentro de rangos seguros.
        sl_pct = senal.stop_loss_pct
        if self.stop_loss_obligatorio:
            if sl_pct is None or sl_pct <= 0.0:
                return ResultadoValidacionRiesgo(
                    False,
                    Senal(Accion.MANTENER, motivo="falta_stop_loss"),
                    "Orden rechazada: stop-loss obligatorio no especificado.",
                )
            sl_pct = max(self.stop_loss_min_pct, min(float(sl_pct), self.stop_loss_max_pct))

        senal_ajustada = Senal(
            accion=Accion.COMPRAR,
            porcentaje_cartera=pct_topado,
            stop_loss_pct=sl_pct,
            take_profit_pct=senal.take_profit_pct,
            max_velas_abierta=senal.max_velas_abierta,
            motivo=senal.motivo,
            es_benchmark_buy_and_hold=False,
        )
        return ResultadoValidacionRiesgo(True, senal_ajustada, "compra_aprobada")
