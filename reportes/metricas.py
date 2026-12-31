"""Cálculo de métricas de rendimiento, riesgo y diagnóstico por cartera."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from simulador.cartera import CarteraVirtual
from simulador.modelos import (
    ContadoresDiagnostico,
    OperacionCerrada,
    SnapshotCartera,
)


@dataclass
class ResumenCartera:
    """Fila consolidada de métricas para resumen.csv y tabla comparativa."""

    estrategia: str
    par: str
    cartera: str  # "realista" | "sin_comision"
    valor_final_eur: float
    rentabilidad_pct: float
    caida_maxima_pct: float
    num_operaciones: int
    porcentaje_aciertos: float
    beneficio_medio_eur: float
    perdida_media_eur: float
    comisiones_totales: float
    vs_comprar_y_mantener_pct: float
    diag_cond_1_ok: Optional[int] = None
    diag_cond_2_ok: Optional[int] = None
    diag_cond_3_ok: Optional[int] = None
    diag_cond_todas_ok: Optional[int] = None


def calcular_max_drawdown_pct(
    capital_inicial: float, valores_curva: List[float]
) -> float:
    """Calcula la caída máxima porcentual desde el máximo histórico de la curva."""
    pico = capital_inicial
    max_dd = 0.0
    for valor in valores_curva:
        if valor > pico:
            pico = valor
        if pico > 0.0:
            caida = ((pico - valor) / pico) * 100.0
            if caida > max_dd:
                max_dd = caida
    return max_dd


def calcular_resumenes(
    carteras: List[CarteraVirtual],
    operaciones: List[OperacionCerrada],
    snapshots: List[SnapshotCartera],
    diagnosticos: Dict[Tuple[str, str], ContadoresDiagnostico],
    ultimos_precios: Dict[str, float],
    nombre_buy_and_hold: str = "ComprarYMantener",
) -> List[ResumenCartera]:
    """Calcula las métricas de cada cartera y la comparación frente a Buy & Hold."""
    ops_por_clave: Dict[Tuple[str, str, str], List[OperacionCerrada]] = {}
    for op in operaciones:
        clave = (op.estrategia, op.par, op.cartera)
        ops_por_clave.setdefault(clave, []).append(op)

    snaps_por_clave: Dict[Tuple[str, str, str], List[SnapshotCartera]] = {}
    for snap in snapshots:
        clave = (snap.estrategia, snap.par, snap.cartera)
        snaps_por_clave.setdefault(clave, []).append(snap)

    resumenes_parciales: List[ResumenCartera] = []
    rentabilidad_bh: Dict[Tuple[str, str], float] = {}

    for cartera in carteras:
        clave = (cartera.estrategia, cartera.par, cartera.modo)
        ops = ops_por_clave.get(clave, [])
        snaps = snaps_por_clave.get(clave, [])

        ultimo_precio = ultimos_precios.get(cartera.par)
        if ultimo_precio is not None:
            valor_final = cartera.valor_liquidacion_estimado(ultimo_precio)
        elif snaps:
            valor_final = snaps[-1].valor_total
        else:
            valor_final = cartera.saldo_efectivo

        rentabilidad_pct = (
            ((valor_final - cartera.capital_inicial) / cartera.capital_inicial) * 100.0
            if cartera.capital_inicial > 0.0
            else 0.0
        )

        curva = [s.valor_total for s in snaps]
        if valor_final not in curva:
            curva.append(valor_final)
        caida_max = calcular_max_drawdown_pct(cartera.capital_inicial, curva)

        num_ops = len(ops)
        ganadoras = [o.resultado_eur for o in ops if o.resultado_eur > 0.0]
        perdedoras = [o.resultado_eur for o in ops if o.resultado_eur <= 0.0]

        win_rate = (len(ganadoras) / num_ops) * 100.0 if num_ops > 0 else 0.0
        beneficio_medio = sum(ganadoras) / len(ganadoras) if ganadoras else 0.0
        perdida_medio = sum(perdedoras) / len(perdedoras) if perdedoras else 0.0

        comisiones_totales = sum(o.comision_pagada for o in ops)
        if cartera.posicion is not None:
            comisiones_totales += cartera.posicion.comision_entrada_eur

        diag = diagnosticos.get((cartera.estrategia, cartera.par))
        tiene_diag = diag is not None and (
            diag.cond_1_ok > 0
            or diag.cond_2_ok > 0
            or diag.cond_3_ok > 0
            or diag.cond_todas_ok > 0
        )

        resumen = ResumenCartera(
            estrategia=cartera.estrategia,
            par=cartera.par,
            cartera=cartera.modo,
            valor_final_eur=valor_final,
            rentabilidad_pct=rentabilidad_pct,
            caida_maxima_pct=caida_max,
            num_operaciones=num_ops,
            porcentaje_aciertos=win_rate,
            beneficio_medio_eur=beneficio_medio,
            perdida_media_eur=perdida_medio,
            comisiones_totales=comisiones_totales,
            vs_comprar_y_mantener_pct=0.0,
            diag_cond_1_ok=diag.cond_1_ok if tiene_diag else None,
            diag_cond_2_ok=diag.cond_2_ok if tiene_diag else None,
            diag_cond_3_ok=diag.cond_3_ok if tiene_diag else None,
            diag_cond_todas_ok=diag.cond_todas_ok if tiene_diag else None,
        )
        resumenes_parciales.append(resumen)

        if cartera.estrategia == nombre_buy_and_hold:
            rentabilidad_bh[(cartera.par, cartera.modo)] = rentabilidad_pct

    # Calcular la diferencia (puntos porcentuales) contra Comprar y mantener
    # del mismo par y mismo tipo de cartera (realista vs realista, sin_comision vs sin_comision).
    for r in resumenes_parciales:
        ref_bh = rentabilidad_bh.get((r.par, r.cartera))
        if ref_bh is not None:
            r.vs_comprar_y_mantener_pct = r.rentabilidad_pct - ref_bh

    return resumenes_parciales
