"""Persistencia local gratuita en SQLite.

Guarda:
- Todas las velas 1m descargadas en modo live (para poder repetir backtests propios).
- Estado actual de cada cartera y posición abierta (recuperación tras reinicios).
- Historial de operaciones cerradas, snapshots de cartera, decisiones, diagnósticos y huecos.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from simulador.modelos import (
    ContadoresDiagnostico,
    HuecoDatos,
    OperacionCerrada,
    Posicion,
    SnapshotCartera,
    Vela,
)


class AlmacenSQLite:
    """Capa de acceso a SQLite para el simulador de paper trading."""

    def __init__(self, ruta_db: str) -> None:
        self.ruta_db = ruta_db
        if ruta_db != ":memory:":
            Path(ruta_db).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(ruta_db)
        self._conn.row_factory = sqlite3.Row
        self._crear_esquema()

    def cerrar(self) -> None:
        self._conn.close()

    def _crear_esquema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS velas_1m (
                par TEXT NOT NULL,
                timestamp_ms INTEGER NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume REAL NOT NULL,
                PRIMARY KEY (par, timestamp_ms)
            );

            CREATE TABLE IF NOT EXISTS carteras (
                clave TEXT PRIMARY KEY,
                estrategia TEXT NOT NULL,
                par TEXT NOT NULL,
                modo TEXT NOT NULL,
                capital_inicial REAL NOT NULL,
                saldo_efectivo REAL NOT NULL,
                dia_referencia_utc TEXT,
                valor_inicio_dia REAL,
                pausada_hasta_dia_utc TEXT,
                orden_pendiente_json TEXT
            );

            CREATE TABLE IF NOT EXISTS posiciones_abiertas (
                clave_cartera TEXT PRIMARY KEY,
                par TEXT NOT NULL,
                cantidad REAL NOT NULL,
                precio_entrada REAL NOT NULL,
                timestamp_entrada_ms INTEGER NOT NULL,
                comision_entrada_eur REAL NOT NULL,
                coste_total_eur REAL NOT NULL,
                stop_loss_precio REAL,
                take_profit_precio REAL,
                max_velas_abierta INTEGER,
                velas_transcurridas INTEGER NOT NULL,
                motivo_entrada TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS operaciones (
                id TEXT PRIMARY KEY,
                estrategia TEXT NOT NULL,
                par TEXT NOT NULL,
                cartera TEXT NOT NULL,
                fecha_entrada TEXT NOT NULL,
                precio_entrada REAL NOT NULL,
                fecha_salida TEXT NOT NULL,
                precio_salida REAL NOT NULL,
                motivo_salida TEXT NOT NULL,
                cantidad REAL NOT NULL,
                comision_pagada REAL NOT NULL,
                resultado_eur REAL NOT NULL,
                resultado_pct REAL NOT NULL,
                duracion_minutos REAL NOT NULL,
                por_que_entrada TEXT DEFAULT '',
                por_que_salida TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS snapshots_cartera (
                timestamp_ms INTEGER NOT NULL,
                fecha TEXT NOT NULL,
                estrategia TEXT NOT NULL,
                par TEXT NOT NULL,
                cartera TEXT NOT NULL,
                saldo_efectivo REAL NOT NULL,
                valor_total REAL NOT NULL,
                PRIMARY KEY (timestamp_ms, estrategia, par, cartera)
            );

            CREATE TABLE IF NOT EXISTS decisiones (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp_ms INTEGER NOT NULL,
                fecha_utc TEXT NOT NULL,
                estrategia TEXT NOT NULL,
                par TEXT NOT NULL,
                cartera TEXT NOT NULL,
                accion TEXT NOT NULL,
                motivo TEXT,
                aprobada INTEGER NOT NULL,
                detalle_riesgo TEXT
            );

            CREATE TABLE IF NOT EXISTS diagnostico_estrategias (
                estrategia TEXT NOT NULL,
                par TEXT NOT NULL,
                cond_1_ok INTEGER NOT NULL DEFAULT 0,
                cond_2_ok INTEGER NOT NULL DEFAULT 0,
                cond_3_ok INTEGER NOT NULL DEFAULT 0,
                cond_todas_ok INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (estrategia, par)
            );

            CREATE TABLE IF NOT EXISTS huecos_errores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fecha_utc TEXT NOT NULL,
                tipo TEXT NOT NULL,
                par TEXT NOT NULL,
                inicio_hueco_utc TEXT,
                fin_hueco_utc TEXT,
                velas_perdidas INTEGER NOT NULL DEFAULT 0,
                detalle TEXT
            );
            """
        )
        # Migración automática segura para bases SQLite ya existentes.
        self._asegurar_columna("posiciones_abiertas", "motivo_entrada", "TEXT DEFAULT ''")
        self._asegurar_columna("operaciones", "por_que_entrada", "TEXT DEFAULT ''")
        self._asegurar_columna("operaciones", "por_que_salida", "TEXT DEFAULT ''")
        self._conn.commit()

    def _asegurar_columna(self, tabla: str, columna: str, definicion: str) -> None:
        cur = self._conn.cursor()
        cols = {row["name"] for row in cur.execute(f"PRAGMA table_info({tabla})").fetchall()}
        if columna not in cols:
            cur.execute(f"ALTER TABLE {tabla} ADD COLUMN {columna} {definicion}")

    def reiniciar_estado_simulacion(self, conservar_velas: bool = True) -> None:
        """Limpia el estado de simulación (opcionalmente conservando velas 1m acumuladas)."""
        cur = self._conn.cursor()
        tablas = [
            "carteras",
            "posiciones_abiertas",
            "operaciones",
            "snapshots_cartera",
            "decisiones",
            "diagnostico_estrategias",
            "huecos_errores",
        ]
        if not conservar_velas:
            tablas.append("velas_1m")
        for tabla in tablas:
            cur.execute(f"DELETE FROM {tabla}")
        self._conn.commit()

    # ------------------------------------------------------------------
    # Velas 1m
    # ------------------------------------------------------------------

    def guardar_velas_1m(self, velas: List[Vela]) -> None:
        if not velas:
            return
        cur = self._conn.cursor()
        cur.executemany(
            """
            INSERT OR IGNORE INTO velas_1m
            (par, timestamp_ms, open, high, low, close, volume)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (v.par, v.timestamp_ms, v.open, v.high, v.low, v.close, v.volume)
                for v in velas
            ],
        )
        self._conn.commit()

    def cargar_velas_1m(
        self, par: str, limite_ultimas: Optional[int] = None
    ) -> List[Vela]:
        cur = self._conn.cursor()
        if limite_ultimas is not None:
            filas = cur.execute(
                """
                SELECT par, timestamp_ms, open, high, low, close, volume
                FROM (
                    SELECT * FROM velas_1m
                    WHERE par = ?
                    ORDER BY timestamp_ms DESC
                    LIMIT ?
                )
                ORDER BY timestamp_ms ASC
                """,
                (par, limite_ultimas),
            ).fetchall()
        else:
            filas = cur.execute(
                """
                SELECT par, timestamp_ms, open, high, low, close, volume
                FROM velas_1m
                WHERE par = ?
                ORDER BY timestamp_ms ASC
                """,
                (par,),
            ).fetchall()

        return [
            Vela(
                par=f["par"],
                timeframe="1m",
                timestamp_ms=int(f["timestamp_ms"]),
                open=float(f["open"]),
                high=float(f["high"]),
                low=float(f["low"]),
                close=float(f["close"]),
                volume=float(f["volume"]),
            )
            for f in filas
        ]

    def obtener_ultimo_timestamp_1m(self, par: str) -> Optional[int]:
        cur = self._conn.cursor()
        fila = cur.execute(
            "SELECT MAX(timestamp_ms) AS max_ts FROM velas_1m WHERE par = ?",
            (par,),
        ).fetchone()
        if fila and fila["max_ts"] is not None:
            return int(fila["max_ts"])
        return None

    # ------------------------------------------------------------------
    # Estado de carteras y posiciones (recuperación tras reinicios)
    # ------------------------------------------------------------------

    def guardar_estado_cartera(
        self,
        clave: str,
        estrategia: str,
        par: str,
        modo: str,
        capital_inicial: float,
        saldo_efectivo: float,
        dia_referencia_utc: Optional[str],
        valor_inicio_dia: Optional[float],
        pausada_hasta_dia_utc: Optional[str],
        orden_pendiente: Optional[Dict[str, Any]],
        posicion: Optional[Posicion],
    ) -> None:
        cur = self._conn.cursor()
        orden_json = json.dumps(orden_pendiente) if orden_pendiente else None
        cur.execute(
            """
            INSERT OR REPLACE INTO carteras (
                clave, estrategia, par, modo, capital_inicial, saldo_efectivo,
                dia_referencia_utc, valor_inicio_dia, pausada_hasta_dia_utc,
                orden_pendiente_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clave,
                estrategia,
                par,
                modo,
                capital_inicial,
                saldo_efectivo,
                dia_referencia_utc,
                valor_inicio_dia,
                pausada_hasta_dia_utc,
                orden_json,
            ),
        )
        if posicion is None:
            cur.execute(
                "DELETE FROM posiciones_abiertas WHERE clave_cartera = ?", (clave,)
            )
        else:
            cur.execute(
                """
                INSERT OR REPLACE INTO posiciones_abiertas (
                    clave_cartera, par, cantidad, precio_entrada, timestamp_entrada_ms,
                    comision_entrada_eur, coste_total_eur, stop_loss_precio,
                    take_profit_precio, max_velas_abierta, velas_transcurridas,
                    motivo_entrada
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clave,
                    posicion.par,
                    posicion.cantidad,
                    posicion.precio_entrada,
                    posicion.timestamp_entrada_ms,
                    posicion.comision_entrada_eur,
                    posicion.coste_total_eur,
                    posicion.stop_loss_precio,
                    posicion.take_profit_precio,
                    posicion.max_velas_abierta,
                    posicion.velas_transcurridas,
                    posicion.motivo_entrada,
                ),
            )
        self._conn.commit()

    def cargar_estado_cartera(
        self, clave: str
    ) -> Optional[Tuple[Dict[str, Any], Optional[Posicion]]]:
        cur = self._conn.cursor()
        fila_c = cur.execute(
            "SELECT * FROM carteras WHERE clave = ?", (clave,)
        ).fetchone()
        if not fila_c:
            return None

        estado = dict(fila_c)
        if estado.get("orden_pendiente_json"):
            estado["orden_pendiente"] = json.loads(estado["orden_pendiente_json"])
        else:
            estado["orden_pendiente"] = None

        fila_p = cur.execute(
            "SELECT * FROM posiciones_abiertas WHERE clave_cartera = ?", (clave,)
        ).fetchone()
        posicion: Optional[Posicion] = None
        if fila_p:
            posicion = Posicion(
                par=fila_p["par"],
                cantidad=float(fila_p["cantidad"]),
                precio_entrada=float(fila_p["precio_entrada"]),
                timestamp_entrada_ms=int(fila_p["timestamp_entrada_ms"]),
                comision_entrada_eur=float(fila_p["comision_entrada_eur"]),
                coste_total_eur=float(fila_p["coste_total_eur"]),
                stop_loss_precio=(
                    float(fila_p["stop_loss_precio"])
                    if fila_p["stop_loss_precio"] is not None
                    else None
                ),
                take_profit_precio=(
                    float(fila_p["take_profit_precio"])
                    if fila_p["take_profit_precio"] is not None
                    else None
                ),
                max_velas_abierta=(
                    int(fila_p["max_velas_abierta"])
                    if fila_p["max_velas_abierta"] is not None
                    else None
                ),
                velas_transcurridas=int(fila_p["velas_transcurridas"]),
                motivo_entrada=str(fila_p["motivo_entrada"] or ""),
            )
        return estado, posicion

    # ------------------------------------------------------------------
    # Operaciones, snapshots, decisiones, diagnósticos y huecos
    # ------------------------------------------------------------------

    def guardar_operacion(self, op: OperacionCerrada) -> None:
        cur = self._conn.cursor()
        cur.execute(
            """
            INSERT OR REPLACE INTO operaciones (
                id, estrategia, par, cartera, fecha_entrada, precio_entrada,
                fecha_salida, precio_salida, motivo_salida, cantidad,
                comision_pagada, resultado_eur, resultado_pct, duracion_minutos,
                por_que_entrada, por_que_salida
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                op.id,
                op.estrategia,
                op.par,
                op.cartera,
                op.fecha_entrada,
                op.precio_entrada,
                op.fecha_salida,
                op.precio_salida,
                op.motivo_salida,
                op.cantidad,
                op.comision_pagada,
                op.resultado_eur,
                op.resultado_pct,
                op.duracion_minutos,
                op.por_que_entrada,
                op.por_que_salida,
            ),
        )
        self._conn.commit()

    def cargar_operaciones(self) -> List[OperacionCerrada]:
        cur = self._conn.cursor()
        filas = cur.execute(
            "SELECT * FROM operaciones ORDER BY fecha_salida ASC, id ASC"
        ).fetchall()
        return [
            OperacionCerrada(
                id=f["id"],
                estrategia=f["estrategia"],
                par=f["par"],
                cartera=f["cartera"],
                fecha_entrada=f["fecha_entrada"],
                precio_entrada=float(f["precio_entrada"]),
                fecha_salida=f["fecha_salida"],
                precio_salida=float(f["precio_salida"]),
                motivo_salida=f["motivo_salida"],
                cantidad=float(f["cantidad"]),
                comision_pagada=float(f["comision_pagada"]),
                resultado_eur=float(f["resultado_eur"]),
                resultado_pct=float(f["resultado_pct"]),
                duracion_minutos=float(f["duracion_minutos"]),
                por_que_entrada=str(f["por_que_entrada"] or ""),
                por_que_salida=str(f["por_que_salida"] or ""),
            )
            for f in filas
        ]

    def guardar_snapshot(self, snap: SnapshotCartera) -> None:
        cur = self._conn.cursor()
        cur.execute(
            """
            INSERT OR REPLACE INTO snapshots_cartera (
                timestamp_ms, fecha, estrategia, par, cartera,
                saldo_efectivo, valor_total
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                snap.timestamp_ms,
                snap.fecha,
                snap.estrategia,
                snap.par,
                snap.cartera,
                snap.saldo_efectivo,
                snap.valor_total,
            ),
        )
        self._conn.commit()

    def cargar_snapshots(self) -> List[SnapshotCartera]:
        cur = self._conn.cursor()
        filas = cur.execute(
            "SELECT * FROM snapshots_cartera ORDER BY timestamp_ms ASC, estrategia ASC, par ASC, cartera ASC"
        ).fetchall()
        return [
            SnapshotCartera(
                timestamp_ms=int(f["timestamp_ms"]),
                fecha=f["fecha"],
                estrategia=f["estrategia"],
                par=f["par"],
                cartera=f["cartera"],
                saldo_efectivo=float(f["saldo_efectivo"]),
                valor_total=float(f["valor_total"]),
            )
            for f in filas
        ]

    def guardar_decision(
        self,
        timestamp_ms: int,
        fecha_utc: str,
        estrategia: str,
        par: str,
        cartera: str,
        accion: str,
        motivo: str,
        aprobada: bool,
        detalle_riesgo: str,
    ) -> None:
        cur = self._conn.cursor()
        cur.execute(
            """
            INSERT INTO decisiones (
                timestamp_ms, fecha_utc, estrategia, par, cartera,
                accion, motivo, aprobada, detalle_riesgo
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                timestamp_ms,
                fecha_utc,
                estrategia,
                par,
                cartera,
                accion,
                motivo,
                1 if aprobada else 0,
                detalle_riesgo,
            ),
        )
        self._conn.commit()

    def cargar_decisiones(self, limite: int = 1000) -> List[Dict[str, Any]]:
        """Devuelve el historial de decisiones emitidas y si el gestor de riesgo las aprobó."""
        cur = self._conn.cursor()
        filas = cur.execute(
            """
            SELECT timestamp_ms, fecha_utc, estrategia, par, cartera,
                   accion, motivo, aprobada, detalle_riesgo
            FROM decisiones
            ORDER BY id DESC
            LIMIT ?
            """,
            (limite,),
        ).fetchall()
        return [
            {
                "timestamp_ms": int(f["timestamp_ms"]),
                "fecha_utc": f["fecha_utc"],
                "estrategia": f["estrategia"],
                "par": f["par"],
                "cartera": f["cartera"],
                "accion": f["accion"],
                "motivo": f["motivo"] or "",
                "aprobada": bool(f["aprobada"]),
                "detalle_riesgo": f["detalle_riesgo"] or "",
            }
            for f in filas
        ]

    def guardar_diagnostico(
        self, estrategia: str, par: str, diag: ContadoresDiagnostico
    ) -> None:
        cur = self._conn.cursor()
        cur.execute(
            """
            INSERT OR REPLACE INTO diagnostico_estrategias (
                estrategia, par, cond_1_ok, cond_2_ok, cond_3_ok, cond_todas_ok
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                estrategia,
                par,
                diag.cond_1_ok,
                diag.cond_2_ok,
                diag.cond_3_ok,
                diag.cond_todas_ok,
            ),
        )
        self._conn.commit()

    def cargar_diagnosticos(self) -> Dict[Tuple[str, str], ContadoresDiagnostico]:
        cur = self._conn.cursor()
        filas = cur.execute("SELECT * FROM diagnostico_estrategias").fetchall()
        resultado: Dict[Tuple[str, str], ContadoresDiagnostico] = {}
        for f in filas:
            resultado[(f["estrategia"], f["par"])] = ContadoresDiagnostico(
                cond_1_ok=int(f["cond_1_ok"]),
                cond_2_ok=int(f["cond_2_ok"]),
                cond_3_ok=int(f["cond_3_ok"]),
                cond_todas_ok=int(f["cond_todas_ok"]),
            )
        return resultado

    def guardar_hueco(self, hueco: HuecoDatos) -> None:
        cur = self._conn.cursor()
        cur.execute(
            """
            INSERT INTO huecos_errores (
                fecha_utc, tipo, par, inicio_hueco_utc, fin_hueco_utc,
                velas_perdidas, detalle
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                hueco.fecha_utc,
                hueco.tipo,
                hueco.par,
                hueco.inicio_hueco_utc,
                hueco.fin_hueco_utc,
                hueco.velas_perdidas,
                hueco.detalle,
            ),
        )
        self._conn.commit()

    def cargar_huecos(self) -> List[HuecoDatos]:
        cur = self._conn.cursor()
        filas = cur.execute("SELECT * FROM huecos_errores ORDER BY id ASC").fetchall()
        return [
            HuecoDatos(
                fecha_utc=f["fecha_utc"],
                tipo=f["tipo"],
                par=f["par"],
                inicio_hueco_utc=f["inicio_hueco_utc"] or "",
                fin_hueco_utc=f["fin_hueco_utc"] or "",
                velas_perdidas=int(f["velas_perdidas"]),
                detalle=f["detalle"] or "",
            )
            for f in filas
        ]
