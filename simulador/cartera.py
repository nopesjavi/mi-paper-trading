"""Cartera virtual independiente por (estrategia, par, modo_cartera).

Simula dinero 100 % ficticio con:
- Comisiones y slippage parametrizables ('realista' vs 'sin_comision').
- Una posición larga abierta como máximo.
- Control intravela conservador de stop-loss y objetivo (en la misma vela 1m,
  si ambos se tocan, se asume que salta primero el stop-loss).
- Control de pérdida máxima diaria con pausa automática hasta las 00:00 UTC.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from simulador.modelos import (
    Accion,
    MotivoSalida,
    OperacionCerrada,
    Posicion,
    Senal,
    SnapshotCartera,
    Vela,
    ms_a_fecha_utc,
    ms_a_iso_utc,
)
from simulador.riesgo import GestorRiesgo


def _siguiente_dia_utc(dia_utc: str) -> str:
    dt = datetime.strptime(dia_utc, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return (dt + timedelta(days=1)).strftime("%Y-%m-%d")


class CarteraVirtual:
    """Gestiona saldo, posición abierta y ejecución simulada de una cartera."""

    def __init__(
        self,
        estrategia: str,
        par: str,
        modo: str,  # "realista" | "sin_comision"
        capital_inicial: float,
        comision_pct: float,
        slippage_pct: float,
    ) -> None:
        self.estrategia = estrategia
        self.par = par
        self.modo = modo
        self.clave = f"{estrategia}|{par}|{modo}"

        self.capital_inicial = float(capital_inicial)
        self.saldo_efectivo = float(capital_inicial)
        self.comision_pct = float(comision_pct)
        self.slippage_pct = float(slippage_pct)

        self.posicion: Optional[Posicion] = None
        self.orden_pendiente: Optional[Dict[str, Any]] = None

        # Control diario (UTC) para la regla de pérdida máxima diaria.
        self.dia_referencia_utc: Optional[str] = None
        self.valor_inicio_dia: Optional[float] = None
        self.pausada_hasta_dia_utc: Optional[str] = None

    def restaurar_estado(
        self, estado: Dict[str, Any], posicion: Optional[Posicion]
    ) -> None:
        """Restaura el estado guardado en SQLite tras un reinicio."""
        self.saldo_efectivo = float(estado["saldo_efectivo"])
        self.dia_referencia_utc = estado.get("dia_referencia_utc")
        self.valor_inicio_dia = (
            float(estado["valor_inicio_dia"])
            if estado.get("valor_inicio_dia") is not None
            else None
        )
        self.pausada_hasta_dia_utc = estado.get("pausada_hasta_dia_utc")
        self.orden_pendiente = estado.get("orden_pendiente")
        self.posicion = posicion

    def esta_pausada(self, dia_utc: str) -> bool:
        if not self.pausada_hasta_dia_utc:
            return False
        return dia_utc < self.pausada_hasta_dia_utc

    def valor_total(self, precio_mercado: float) -> float:
        """Valoración a precio de mercado (efectivo + posición abierta al cierre)."""
        valor_pos = self.posicion.cantidad * precio_mercado if self.posicion else 0.0
        return self.saldo_efectivo + valor_pos

    def valor_liquidacion_estimado(self, precio_mercado: float) -> float:
        """Valor neto si se liquidara la posición abierta en este instante."""
        if not self.posicion:
            return self.saldo_efectivo
        precio_venta = precio_mercado * (1.0 - self.slippage_pct / 100.0)
        bruto = self.posicion.cantidad * precio_venta
        comision = bruto * (self.comision_pct / 100.0)
        return self.saldo_efectivo + bruto - comision

    def actualizar_control_diario(
        self, vela: Vela, gestor_riesgo: GestorRiesgo, es_buy_and_hold: bool = False
    ) -> None:
        """Actualiza la referencia diaria UTC y pausa la cartera si supera el límite."""
        dia = vela.dia_utc
        valor_actual = self.valor_total(vela.close)

        if self.dia_referencia_utc != dia:
            self.dia_referencia_utc = dia
            self.valor_inicio_dia = valor_actual
            if self.pausada_hasta_dia_utc and dia >= self.pausada_hasta_dia_utc:
                self.pausada_hasta_dia_utc = None

        if not es_buy_and_hold and not self.esta_pausada(dia):
            if gestor_riesgo.supera_perdida_diaria(valor_actual, self.valor_inicio_dia):
                self.pausada_hasta_dia_utc = _siguiente_dia_utc(dia)

    def programar_orden(self, senal: Senal) -> None:
        """Encola una orden aprobada para ejecutarse al OPEN de la siguiente vela 1m."""
        self.orden_pendiente = {
            "accion": senal.accion.value,
            "porcentaje_cartera": senal.porcentaje_cartera,
            "stop_loss_pct": senal.stop_loss_pct,
            "take_profit_pct": senal.take_profit_pct,
            "max_velas_abierta": senal.max_velas_abierta,
            "motivo": senal.motivo,
        }

    def ejecutar_orden_pendiente(self, vela: Vela) -> Optional[OperacionCerrada]:
        """Ejecuta al precio OPEN de la vela actual cualquier orden pendiente previa."""
        if not self.orden_pendiente:
            return None

        orden = self.orden_pendiente
        self.orden_pendiente = None
        accion = orden["accion"]

        if accion == Accion.COMPRAR.value and self.posicion is None:
            self._abrir_posicion(
                precio_base=vela.open,
                timestamp_ms=vela.timestamp_ms,
                porcentaje_cartera=float(orden["porcentaje_cartera"]),
                stop_loss_pct=orden.get("stop_loss_pct"),
                take_profit_pct=orden.get("take_profit_pct"),
                max_velas_abierta=orden.get("max_velas_abierta"),
                motivo_entrada=str(orden.get("motivo") or ""),
            )
            return None

        if accion == Accion.VENDER.value and self.posicion is not None:
            motivo = orden.get("motivo") or MotivoSalida.CRUCE.value
            return self.cerrar_posicion(
                precio_base=vela.open,
                timestamp_ms=vela.timestamp_ms,
                motivo_salida=motivo,
                por_que_salida=f"Señal de salida de la estrategia ({motivo}) ejecutada en apertura de la siguiente vela a {vela.open:.6g}.",
            )

        return None

    def _abrir_posicion(
        self,
        precio_base: float,
        timestamp_ms: int,
        porcentaje_cartera: float,
        stop_loss_pct: Optional[float],
        take_profit_pct: Optional[float],
        max_velas_abierta: Optional[int],
        motivo_entrada: str = "",
    ) -> None:
        if precio_base <= 0.0 or self.saldo_efectivo <= 0.0:
            return

        importe_asignado = self.saldo_efectivo * (porcentaje_cartera / 100.0)
        if importe_asignado <= 0.0:
            return

        # Slippage desfavorable al comprar (compramos ligeramente más caro).
        precio_ejecucion = precio_base * (1.0 + self.slippage_pct / 100.0)

        # Incluimos la comisión dentro del importe asignado para que el efectivo
        # nunca quede negativo incluso al invertir el 100 %.
        tasa_comision = self.comision_pct / 100.0
        importe_activo = importe_asignado / (1.0 + tasa_comision)
        comision_eur = importe_asignado - importe_activo
        cantidad = importe_activo / precio_ejecucion

        self.saldo_efectivo = max(0.0, self.saldo_efectivo - importe_asignado)

        sl_precio = (
            precio_ejecucion * (1.0 - float(stop_loss_pct) / 100.0)
            if stop_loss_pct is not None
            else None
        )
        tp_precio = (
            precio_ejecucion * (1.0 + float(take_profit_pct) / 100.0)
            if take_profit_pct is not None
            else None
        )

        self.posicion = Posicion(
            par=self.par,
            cantidad=cantidad,
            precio_entrada=precio_ejecucion,
            timestamp_entrada_ms=timestamp_ms,
            comision_entrada_eur=comision_eur,
            coste_total_eur=importe_asignado,
            stop_loss_precio=sl_precio,
            take_profit_precio=tp_precio,
            max_velas_abierta=max_velas_abierta,
            velas_transcurridas=0,
            motivo_entrada=motivo_entrada,
        )

    def comprobar_salidas_intravela(self, vela: Vela) -> Optional[OperacionCerrada]:
        """Comprueba stop-loss, objetivo y tiempo sobre una vela cerrada de 1m.

        Criterio conservador documentado: si en una misma vela 1m el low toca el
        stop-loss y el high toca el objetivo, se ejecuta primero el stop-loss.
        """
        if self.posicion is None:
            return None

        pos = self.posicion

        # 1. Stop-loss (prioritario por criterio conservador).
        if pos.stop_loss_precio is not None and vela.low <= pos.stop_loss_precio:
            precio_disparo = min(vela.open, pos.stop_loss_precio)
            return self.cerrar_posicion(
                precio_base=precio_disparo,
                timestamp_ms=vela.timestamp_ms,
                motivo_salida=MotivoSalida.STOP.value,
                por_que_salida=(
                    f"Saltó stop-loss: el mínimo de la vela ({vela.low:.6g}) tocó "
                    f"el nivel de stop ({pos.stop_loss_precio:.6g})."
                ),
            )

        # 2. Objetivo de beneficio (take-profit).
        if pos.take_profit_precio is not None and vela.high >= pos.take_profit_precio:
            precio_disparo = max(vela.open, pos.take_profit_precio)
            return self.cerrar_posicion(
                precio_base=precio_disparo,
                timestamp_ms=vela.timestamp_ms,
                motivo_salida=MotivoSalida.OBJETIVO.value,
                por_que_salida=(
                    f"Alcanzó objetivo (Take Profit): el máximo de la vela ({vela.high:.6g}) "
                    f"superó el objetivo ({pos.take_profit_precio:.6g})."
                ),
            )

        # 3. Cierre por tiempo (número de velas 1m abiertas).
        pos.velas_transcurridas += 1
        if (
            pos.max_velas_abierta is not None
            and pos.velas_transcurridas >= pos.max_velas_abierta
        ):
            return self.cerrar_posicion(
                precio_base=vela.close,
                timestamp_ms=vela.timestamp_ms,
                motivo_salida=MotivoSalida.TIEMPO.value,
                por_que_salida=(
                    f"Cierre por tiempo: se cumplieron {pos.max_velas_abierta} velas de 1m "
                    f"sin tocar stop ni objetivo (cierre a {vela.close:.6g})."
                ),
            )

        return None

    def cerrar_posicion(
        self,
        precio_base: float,
        timestamp_ms: int,
        motivo_salida: str,
        por_que_salida: str = "",
    ) -> Optional[OperacionCerrada]:
        """Cierra la posición abierta aplicando slippage y comisión de salida."""
        if self.posicion is None:
            return None

        pos = self.posicion
        # Slippage desfavorable al vender (vendemos ligeramente más barato).
        precio_ejecucion = precio_base * (1.0 - self.slippage_pct / 100.0)
        valor_bruto = pos.cantidad * precio_ejecucion
        comision_salida = valor_bruto * (self.comision_pct / 100.0)
        ingreso_neto = valor_bruto - comision_salida

        self.saldo_efectivo += ingreso_neto
        comision_total = pos.comision_entrada_eur + comision_salida
        resultado_eur = ingreso_neto - pos.coste_total_eur
        resultado_pct = (
            (resultado_eur / pos.coste_total_eur) * 100.0
            if pos.coste_total_eur > 0.0
            else 0.0
        )
        duracion_min = max(0.0, (timestamp_ms - pos.timestamp_entrada_ms) / 60_000.0)

        explicacion_salida = por_que_salida or (
            f"Cierre al final de la sesión/backtest a precio {precio_base:.6g}."
            if motivo_salida == MotivoSalida.CIERRE_FINAL.value
            else f"Salida por {motivo_salida} a {precio_base:.6g}."
        )

        operacion = OperacionCerrada(
            id=f"{self.estrategia}_{self.par.replace('/', '')}_{self.modo}_{uuid.uuid4().hex[:8]}",
            estrategia=self.estrategia,
            par=self.par,
            cartera=self.modo,
            fecha_entrada=ms_a_iso_utc(pos.timestamp_entrada_ms),
            precio_entrada=pos.precio_entrada,
            fecha_salida=ms_a_iso_utc(timestamp_ms),
            precio_salida=precio_ejecucion,
            motivo_salida=motivo_salida,
            cantidad=pos.cantidad,
            comision_pagada=comision_total,
            resultado_eur=resultado_eur,
            resultado_pct=resultado_pct,
            duracion_minutos=duracion_min,
            por_que_entrada=pos.motivo_entrada,
            por_que_salida=explicacion_salida,
        )
        self.posicion = None
        return operacion

    def crear_snapshot(self, vela: Vela) -> SnapshotCartera:
        """Crea el registro de valoración de la cartera en el cierre de la vela."""
        return SnapshotCartera(
            timestamp_ms=vela.timestamp_ms,
            fecha=ms_a_iso_utc(vela.timestamp_ms),
            estrategia=self.estrategia,
            par=self.par,
            cartera=self.modo,
            saldo_efectivo=self.saldo_efectivo,
            valor_total=self.valor_total(vela.close),
        )
