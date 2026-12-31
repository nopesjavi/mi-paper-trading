"""Pruebas automáticas de la Fase 2 del simulador de paper trading."""

from __future__ import annotations

import csv
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from datos.agregador import (
    AgregadorTimeframe,
    CalculadoraVWAP,
    GestorSeriesPar,
    calcular_ema,
    calcular_rsi,
)
from datos.mercado import ClienteMercadoKraken, cargar_velas_1m_desde_csv
from estrategias.control import EstrategiaComprarYMantener
from persistencia.estado_sqlite import AlmacenSQLite
from reportes.exportador import ExportadorResultados
from simulador.cartera import CarteraVirtual
from simulador.modelos import Accion, Senal, Vela
from simulador.motor import MotorSimulador
from simulador.riesgo import GestorRiesgo


def _ts_utc(anio: int, mes: int, dia: int, hora: int, minuto: int) -> int:
    return int(
        datetime(anio, mes, dia, hora, minuto, tzinfo=timezone.utc).timestamp() * 1000
    )


def _vela(
    par: str,
    ts_ms: int,
    o: float,
    h: float,
    l: float,
    c: float,
    v: float = 10.0,
) -> Vela:
    return Vela(
        par=par,
        timeframe="1m",
        timestamp_ms=ts_ms,
        open=o,
        high=h,
        low=l,
        close=c,
        volume=v,
    )


class ExchangeFalsoKraken:
    """Simula respuestas OHLCV de ccxt.kraken sin acceso a red."""

    def __init__(self, filas_por_par: Dict[str, List[List[float]]], fallar_veces: int = 0) -> None:
        self.filas_por_par = filas_por_par
        self.fallar_veces = fallar_veces
        self.llamadas = 0

    def fetch_ohlcv(
        self, par: str, timeframe: str = "1m", since: int = None, limit: int = 720
    ) -> List[List[float]]:
        self.llamadas += 1
        if self.llamadas <= self.fallar_veces:
            raise RuntimeError("Error temporal de red simulado")
        return self.filas_por_par.get(par, [])[:limit]


def _config_base(carpeta_export: str, ruta_db: str) -> Dict[str, Any]:
    return {
        "general": {
            "pares": ["BTC/EUR"],
            "capital_inicial_eur": 100.0,
            "ruta_sqlite": ruta_db,
            "carpeta_exportaciones": carpeta_export,
            "csv_separador": ",",
            "intervalo_consulta_live_seg": 1,
            "velas_calentamiento_live": 5,
            "velas_backtest_kraken": 720,
        },
        "datos": {
            "exchange": "kraken",
            "max_reintentos": 3,
            "espera_inicial_reintento_seg": 0.01,
            "backoff_factor": 1.0,
            "timeout_ms": 5000,
            "coingecko_habilitado": False,
            "vwap_hora_reinicio_utc": 0,
        },
        "carteras": {
            "realista": {"comision_pct": 0.26, "slippage_pct": 0.02},
            "sin_comision": {"comision_pct": 0.0, "slippage_pct": 0.0},
        },
        "riesgo": {
            "max_porcentaje_cartera_por_operacion": 20.0,
            "max_posiciones_abiertas_por_cartera": 1,
            "stop_loss_obligatorio": True,
            "stop_loss_min_pct": 0.1,
            "stop_loss_max_pct": 10.0,
            "perdida_maxima_diaria_pct": 5.0,
        },
        "estrategias": {
            "comprar_y_mantener": {"activa": True, "nombre": "ComprarYMantener"}
        },
    }


class TestFase2(unittest.TestCase):
    def test_agregacion_utc_estricta_3m_y_descarte_incompleto(self) -> None:
        ag = AgregadorTimeframe("BTC/EUR", 3)

        # Bloque 00:00-00:02 completo -> debe emitir vela 3m en 00:00 UTC.
        v0 = _vela("BTC/EUR", _ts_utc(2026, 1, 1, 0, 0), 100, 105, 99, 102, 2.0)
        v1 = _vela("BTC/EUR", _ts_utc(2026, 1, 1, 0, 1), 102, 110, 101, 108, 3.0)
        v2 = _vela("BTC/EUR", _ts_utc(2026, 1, 1, 0, 2), 108, 109, 98, 104, 5.0)

        out0, inc0 = ag.procesar_vela_1m(v0)
        out1, inc1 = ag.procesar_vela_1m(v1)
        out2, inc2 = ag.procesar_vela_1m(v2)

        self.assertIsNone(out0)
        self.assertIsNone(out1)
        self.assertIsNone(inc2)
        self.assertIsNotNone(out2)
        assert out2 is not None
        self.assertEqual(out2.timestamp_ms, _ts_utc(2026, 1, 1, 0, 0))
        self.assertEqual(out2.open, 100.0)
        self.assertEqual(out2.high, 110.0)
        self.assertEqual(out2.low, 98.0)
        self.assertEqual(out2.close, 104.0)
        self.assertEqual(out2.volume, 10.0)

        # Bloque 00:03-00:05 incompleto (falta el minuto 00:04) -> debe descartarse y registrar incidencia.
        v3 = _vela("BTC/EUR", _ts_utc(2026, 1, 1, 0, 3), 104, 106, 103, 105, 1.0)
        v5 = _vela("BTC/EUR", _ts_utc(2026, 1, 1, 0, 5), 105, 107, 104, 106, 1.0)
        ag.procesar_vela_1m(v3)
        out_inc, inc_desc = ag.procesar_vela_1m(v5)
        self.assertIsNone(out_inc)
        self.assertIsNotNone(inc_desc)
        assert inc_desc is not None
        self.assertEqual(inc_desc.tipo, "agrupacion_descartada")
        self.assertEqual(inc_desc.velas_perdidas, 1)

    def test_agregacion_utc_estricta_5m(self) -> None:
        ag = AgregadorTimeframe("ETH/EUR", 5)
        emitida = None
        for m in range(5):
            v = _vela("ETH/EUR", _ts_utc(2026, 1, 1, 1, m), 200 + m, 210 + m, 195 + m, 205 + m, 2.0)
            emitida, inc = ag.procesar_vela_1m(v)
            self.assertIsNone(inc)
        self.assertIsNotNone(emitida)
        assert emitida is not None
        self.assertEqual(emitida.timestamp_ms, _ts_utc(2026, 1, 1, 1, 0))
        self.assertEqual(emitida.open, 200.0)
        self.assertEqual(emitida.high, 214.0)
        self.assertEqual(emitida.low, 195.0)
        self.assertEqual(emitida.close, 209.0)
        self.assertEqual(emitida.volume, 10.0)

    def test_vwap_reinicia_a_00_00_utc(self) -> None:
        calc = CalculadoraVWAP(hora_reinicio_utc=0)
        # Día 1 23:59 UTC: precio típico = (100+100+100)/3 = 100
        v_d1 = _vela("BTC/EUR", _ts_utc(2026, 1, 1, 23, 59), 100, 100, 100, 100, 10.0)
        self.assertAlmostEqual(calc.actualizar(v_d1), 100.0)

        # Día 2 00:00 UTC: debe reiniciarse y dar exactamente 200, no un promedio con día 1.
        v_d2 = _vela("BTC/EUR", _ts_utc(2026, 1, 2, 0, 0), 200, 200, 200, 200, 5.0)
        self.assertAlmostEqual(calc.actualizar(v_d2), 200.0)

    def test_ema_y_rsi_basicos(self) -> None:
        precios = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0]
        ema3 = calcular_ema(precios, 3)
        self.assertIsNone(ema3[0])
        self.assertIsNone(ema3[1])
        self.assertAlmostEqual(ema3[2], 11.0)
        self.assertGreater(ema3[-1], ema3[2])

        rsi3 = calcular_rsi(precios, 3)
        self.assertIsNone(rsi3[2])
        self.assertAlmostEqual(rsi3[3], 100.0)

    def test_gestor_riesgo_reglas_en_codigo(self) -> None:
        riesgo = GestorRiesgo(
            ["BTC/EUR"],
            {
                "max_porcentaje_cartera_por_operacion": 20.0,
                "max_posiciones_abiertas_por_cartera": 1,
                "stop_loss_obligatorio": True,
                "stop_loss_min_pct": 0.1,
                "stop_loss_max_pct": 10.0,
                "perdida_maxima_diaria_pct": 5.0,
            },
        )

        # Par fuera de whitelist -> rechazado.
        res_par = riesgo.validar_senal(
            "DOGE/EUR",
            Senal(Accion.COMPRAR, porcentaje_cartera=10.0, stop_loss_pct=1.0),
            tiene_posicion_abierta=False,
            cartera_pausada=False,
            saldo_efectivo=100.0,
        )
        self.assertFalse(res_par.aprobada)

        # Sin stop-loss -> rechazado.
        res_sl = riesgo.validar_senal(
            "BTC/EUR",
            Senal(Accion.COMPRAR, porcentaje_cartera=10.0, stop_loss_pct=None),
            tiene_posicion_abierta=False,
            cartera_pausada=False,
            saldo_efectivo=100.0,
        )
        self.assertFalse(res_sl.aprobada)

        # Porcentaje superior al 20 % -> recortado automáticamente a 20 %.
        res_tope = riesgo.validar_senal(
            "BTC/EUR",
            Senal(Accion.COMPRAR, porcentaje_cartera=80.0, stop_loss_pct=1.0),
            tiene_posicion_abierta=False,
            cartera_pausada=False,
            saldo_efectivo=100.0,
        )
        self.assertTrue(res_tope.aprobada)
        self.assertEqual(res_tope.senal_ajustada.porcentaje_cartera, 20.0)

        # Buy & Hold: excepción controlada al 100 % sin stop-loss.
        res_bh = riesgo.validar_senal(
            "BTC/EUR",
            Senal(
                Accion.COMPRAR,
                porcentaje_cartera=100.0,
                stop_loss_pct=None,
                es_benchmark_buy_and_hold=True,
            ),
            tiene_posicion_abierta=False,
            cartera_pausada=False,
            saldo_efectivo=100.0,
        )
        self.assertTrue(res_bh.aprobada)
        self.assertEqual(res_bh.senal_ajustada.porcentaje_cartera, 100.0)
        self.assertIsNone(res_bh.senal_ajustada.stop_loss_pct)

    def test_backtest_completo_doble_cartera_anti_lookahead_y_exportacion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            carpeta_export = str(Path(tmp) / "exportaciones")
            ruta_db = str(Path(tmp) / "simulador.db")
            cfg = _config_base(carpeta_export, ruta_db)

            # 6 velas 1m:
            # Vela 0 (00:00): close=100 -> Buy&Hold emite señal al cierre de vela 0.
            # Vela 1 (00:01): open=105 -> se ejecuta la compra al OPEN de vela 1 (anti-lookahead!).
            # Vela 5 (00:05): close=115.5 -> cierre final (+10 % exacto respecto a 105).
            filas = [
                [_ts_utc(2026, 1, 1, 0, 0), 99.0, 101.0, 98.0, 100.0, 5.0],
                [_ts_utc(2026, 1, 1, 0, 1), 105.0, 107.0, 104.0, 106.0, 5.0],
                [_ts_utc(2026, 1, 1, 0, 2), 106.0, 108.0, 105.0, 107.0, 5.0],
                [_ts_utc(2026, 1, 1, 0, 3), 107.0, 110.0, 106.0, 109.0, 5.0],
                [_ts_utc(2026, 1, 1, 0, 4), 109.0, 112.0, 108.0, 111.0, 5.0],
                [_ts_utc(2026, 1, 1, 0, 5), 111.0, 116.0, 110.0, 115.5, 5.0],
            ]

            exchange_falso = ExchangeFalsoKraken({"BTC/EUR": filas}, fallar_veces=1)
            reloj_futuro = lambda: _ts_utc(2026, 1, 1, 0, 10)
            cliente = ClienteMercadoKraken(
                cfg["datos"], exchange_inyectado=exchange_falso, reloj_ms=reloj_futuro
            )
            almacen = AlmacenSQLite(ruta_db)
            exportador = ExportadorResultados(carpeta_export, separador_csv=",")
            motor = MotorSimulador(
                config=cfg,
                estrategias=[EstrategiaComprarYMantener()],
                almacen=almacen,
                cliente_mercado=cliente,
                exportador=exportador,
            )

            resumenes = motor.ejecutar_backtest(fuente="kraken")
            self.assertEqual(len(resumenes), 2)

            por_modo = {r.cartera: r for r in resumenes}
            # Sin comisión: compra a 105.0 y vende a 115.5 -> +10.0000 % exacto.
            self.assertAlmostEqual(por_modo["sin_comision"].rentabilidad_pct, 10.0, places=4)
            self.assertAlmostEqual(por_modo["sin_comision"].comisiones_totales, 0.0, places=6)

            # Realista: compra con 0.02 % slippage + 0.26 % comisión y vende con igual coste -> menor que +10 %.
            self.assertLess(por_modo["realista"].rentabilidad_pct, 10.0)
            self.assertGreater(por_modo["realista"].comisiones_totales, 0.5)

            # Verificar que se crearon los 5 archivos exportados con UTF-8 BOM y columnas exactas.
            for nombre in (
                "operaciones.csv",
                "valor_cartera.csv",
                "resumen.csv",
                "config_usada.json",
                "huecos_y_errores.csv",
            ):
                self.assertTrue((Path(carpeta_export) / nombre).exists(), f"Falta {nombre}")

            with (Path(carpeta_export) / "operaciones.csv").open("r", encoding="utf-8-sig") as f:
                filas_ops = list(csv.DictReader(f))
                self.assertEqual(len(filas_ops), 2)
                for row in filas_ops:
                    self.assertEqual(row["motivo_salida"], "cierre_final")
                    if row["cartera"] == "sin_comision":
                        self.assertAlmostEqual(float(row["precio_entrada"]), 105.0, places=4)
                        self.assertAlmostEqual(float(row["precio_salida"]), 115.5, places=4)

            with (Path(carpeta_export) / "config_usada.json").open("r", encoding="utf-8") as f:
                cfg_exp = json.load(f)
                self.assertEqual(cfg_exp["general"]["capital_inicial_eur"], 100.0)

            almacen.cerrar()

    def test_recuperacion_estado_sqlite_y_carga_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ruta_db = str(Path(tmp) / "live.db")
            almacen = AlmacenSQLite(ruta_db)

            # Guardamos velas 1m en SQLite y comprobamos recuperación exacta.
            v0 = _vela("BTC/EUR", _ts_utc(2026, 1, 1, 0, 0), 100, 101, 99, 100, 1.0)
            v1 = _vela("BTC/EUR", _ts_utc(2026, 1, 1, 0, 1), 100, 102, 100, 101, 2.0)
            almacen.guardar_velas_1m([v0, v1])
            cargadas = almacen.cargar_velas_1m("BTC/EUR")
            self.assertEqual(len(cargadas), 2)
            self.assertEqual(cargadas[1].close, 101.0)

            # Probamos también carga desde CSV formato Kraken OHLCVT sin cabecera (segundos Unix).
            ruta_csv = Path(tmp) / "kraken_ohlcvt.csv"
            ts_seg = _ts_utc(2026, 1, 1, 0, 0) // 1000
            ruta_csv.write_text(
                f"{ts_seg},100.0,105.0,99.0,104.0,12.5,40\n"
                f"{ts_seg + 60},104.0,106.0,103.0,105.0,8.0,25\n",
                encoding="utf-8",
            )
            velas_csv = cargar_velas_1m_desde_csv(str(ruta_csv), "BTC/EUR")
            self.assertEqual(len(velas_csv), 2)
            self.assertEqual(velas_csv[0].timestamp_ms, ts_seg * 1000)
            self.assertEqual(velas_csv[1].close, 105.0)

            almacen.cerrar()

    def test_sl_conservador_pausa_perdida_diaria_y_recuperacion_motor(self) -> None:
        # 1. Criterio conservador: si una vela 1m toca tanto SL como TP, salta primero SL.
        cartera = CarteraVirtual(
            estrategia="Prueba",
            par="BTC/EUR",
            modo="sin_comision",
            capital_inicial=100.0,
            comision_pct=0.0,
            slippage_pct=0.0,
        )
        cartera.programar_orden(
            Senal(
                Accion.COMPRAR,
                porcentaje_cartera=20.0,
                stop_loss_pct=1.0,
                take_profit_pct=2.0,
            )
        )
        v_entrada = _vela("BTC/EUR", _ts_utc(2026, 1, 1, 0, 1), 100.0, 100.5, 99.5, 100.0)
        cartera.ejecutar_orden_pendiente(v_entrada)
        self.assertIsNotNone(cartera.posicion)

        # Vela volátil que toca 98.0 (SL=99.0) y 103.0 (TP=102.0) a la vez.
        v_volatil = _vela("BTC/EUR", _ts_utc(2026, 1, 1, 0, 2), 100.0, 103.0, 98.0, 101.0)
        op = cartera.comprobar_salidas_intravela(v_volatil)
        self.assertIsNotNone(op)
        assert op is not None
        self.assertEqual(op.motivo_salida, "stop")
        self.assertAlmostEqual(op.precio_salida, 99.0, places=4)

        # 2. Pausa por pérdida máxima diaria y reanudación al día siguiente UTC.
        riesgo = GestorRiesgo(["BTC/EUR"], {"perdida_maxima_diaria_pct": 5.0})
        cartera2 = CarteraVirtual("Prueba", "BTC/EUR", "sin_comision", 100.0, 0.0, 0.0)
        v_d1_inicio = _vela("BTC/EUR", _ts_utc(2026, 1, 1, 10, 0), 100, 100, 100, 100)
        cartera2.actualizar_control_diario(v_d1_inicio, riesgo)
        self.assertFalse(cartera2.esta_pausada("2026-01-01"))

        cartera2.saldo_efectivo = 94.0  # -6 % >= 5 %
        v_d1_caida = _vela("BTC/EUR", _ts_utc(2026, 1, 1, 10, 1), 100, 100, 100, 100)
        cartera2.actualizar_control_diario(v_d1_caida, riesgo)
        self.assertTrue(cartera2.esta_pausada("2026-01-01"))
        self.assertFalse(cartera2.esta_pausada("2026-01-02"))

        # 3. Recuperación de posición abierta en SQLite tras reinicio de MotorSimulador.
        with tempfile.TemporaryDirectory() as tmp:
            carpeta_export = str(Path(tmp) / "exportaciones")
            ruta_db = str(Path(tmp) / "estado.db")
            cfg = _config_base(carpeta_export, ruta_db)

            almacen1 = AlmacenSQLite(ruta_db)
            motor1 = MotorSimulador(
                config=cfg,
                estrategias=[EstrategiaComprarYMantener()],
                almacen=almacen1,
                cliente_mercado=ClienteMercadoKraken(cfg["datos"]),
                exportador=ExportadorResultados(carpeta_export),
            )
            motor1.procesar_vela_1m(_vela("BTC/EUR", _ts_utc(2026, 1, 1, 0, 0), 100, 101, 99, 100))
            motor1.procesar_vela_1m(_vela("BTC/EUR", _ts_utc(2026, 1, 1, 0, 1), 100, 102, 100, 102))
            almacen1.cerrar()

            # Simulamos reinicio creando una nueva instancia desde el mismo SQLite.
            almacen2 = AlmacenSQLite(ruta_db)
            motor2 = MotorSimulador(
                config=cfg,
                estrategias=[EstrategiaComprarYMantener()],
                almacen=almacen2,
                cliente_mercado=ClienteMercadoKraken(cfg["datos"]),
                exportador=ExportadorResultados(carpeta_export),
            )
            cartera_recuperada = motor2.carteras[("ComprarYMantener", "BTC/EUR", "sin_comision")]
            self.assertIsNotNone(cartera_recuperada.posicion)
            self.assertAlmostEqual(cartera_recuperada.saldo_efectivo, 0.0, places=6)
            self.assertAlmostEqual(cartera_recuperada.posicion.cantidad, 1.0, places=6)
            almacen2.cerrar()


if __name__ == "__main__":
    unittest.main()
