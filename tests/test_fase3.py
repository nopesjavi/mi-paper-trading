"""Pruebas automáticas de la Fase 3 (estrategias en paralelo, diagnósticos y exportación)."""

from __future__ import annotations

import csv
import math
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from datos.agregador import GestorSeriesPar
from datos.mercado import ClienteMercadoKraken
from estrategias.control import EstrategiaAleatoria
from estrategias.ema_5_13_26_rsi_3m import EstrategiaEma51326Rsi3m
from estrategias.ema_9_21_5m import EstrategiaEma9215m
from estrategias.fabrica import construir_estrategias_desde_config
from estrategias.vwap_rsi_1m import EstrategiaVwapRsi1m
from persistencia.estado_sqlite import AlmacenSQLite
from reportes.exportador import ExportadorResultados
from simulador.modelos import Accion, Vela
from simulador.motor import MotorSimulador


def _ts_utc(minuto_offset: int) -> int:
    base = int(datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    return base + minuto_offset * 60_000


def _vela(
    par: str,
    minuto_offset: int,
    o: float,
    h: float,
    l: float,
    c: float,
    v: float = 10.0,
) -> Vela:
    return Vela(
        par=par,
        timeframe="1m",
        timestamp_ms=_ts_utc(minuto_offset),
        open=o,
        high=h,
        low=l,
        close=c,
        volume=v,
    )


class ExchangeSintetico:
    """Genera una serie de velas 1m sintética con tendencias y retrocesos para pruebas."""

    def __init__(self, filas_por_par: Dict[str, List[List[float]]]) -> None:
        self.filas_por_par = filas_por_par

    def fetch_ohlcv(
        self, par: str, timeframe: str = "1m", since: int = None, limit: int = 720
    ) -> List[List[float]]:
        return self.filas_por_par.get(par, [])[:limit]


def _generar_filas_ondulantes(num_velas: int, base: float, amplitud: float) -> List[List[float]]:
    filas = []
    precio_prev = base
    for i in range(num_velas):
        # Tendencia alcista suave + ondas sinusoidales para generar cruces y retrocesos.
        tendencia = base + i * (base * 0.00025)
        onda = math.sin(i / 14.0) * amplitud + math.cos(i / 5.0) * (amplitud * 0.25)
        cierre = max(1.0, tendencia + onda)
        apertura = precio_prev
        alto = max(apertura, cierre) * 1.0015
        bajo = min(apertura, cierre) * 0.9985
        vol = 10.0 + (i % 7) * 2.0
        filas.append([_ts_utc(i), apertura, alto, bajo, cierre, vol])
        precio_prev = cierre
    return filas


def _config_fase3(carpeta_export: str, ruta_db: str) -> Dict[str, Any]:
    return {
        "general": {
            "pares": ["BTC/EUR", "ETH/EUR"],
            "capital_inicial_eur": 100.0,
            "ruta_sqlite": ruta_db,
            "carpeta_exportaciones": carpeta_export,
            "csv_separador": ",",
            "generar_grafico_al_exportar": False,
            "intervalo_consulta_live_seg": 1,
            "velas_calentamiento_live": 5,
            "velas_backtest_kraken": 720,
        },
        "datos": {
            "exchange": "kraken",
            "max_reintentos": 2,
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
            "comprar_y_mantener": {"activa": True, "nombre": "ComprarYMantener"},
            "aleatoria": {
                "activa": True,
                "nombre": "Aleatoria",
                "semilla": 42,
                "probabilidad_compra": 0.08,
                "stop_loss_pct": 0.5,
                "take_profit_pct": 1.0,
                "max_velas_abierta": 30,
            },
            "vwap_rsi_1m": {
                "activa": True,
                "nombre": "VWAP_RSI_1m",
                "ema_tendencia_periodo": 50,
                "vwap_tolerancia_pct": 0.05,
                "rsi_periodo": 14,
                "rsi_nivel_entrada": 30.0,
                "rsi_ventana_cruce_velas": 3,
                "take_profit_pct": 0.6,
                "stop_loss_pct": 0.3,
                "max_velas_abierta": 30,
            },
            "vwap_rsi_1m_rapido": {
                "activa": False,
                "nombre": "VWAP_RSI_1m_Rapido",
                "ema_tendencia_periodo": 50,
                "vwap_tolerancia_pct": 0.05,
                "rsi_periodo": 4,
                "rsi_nivel_entrada": 20.0,
                "rsi_nivel_salida": 80.0,
                "rsi_ventana_cruce_velas": 3,
                "take_profit_pct": 0.6,
                "stop_loss_pct": 0.3,
                "max_velas_abierta": 30,
            },
            "ema_5_13_26_rsi_3m": {
                "activa": True,
                "nombre": "EMA_5_13_26_RSI_3m",
                "ema_rapida": 5,
                "ema_media": 13,
                "ema_lenta": 26,
                "rsi_periodo": 14,
                "rsi_minimo": 50.0,
                "stop_loss_pct": 0.5,
                "take_profit_pct": 1.0,
            },
            "ema_9_21_5m": {
                "activa": True,
                "nombre": "EMA_9_21_5m",
                "ema_rapida": 9,
                "ema_lenta": 21,
                "pendiente_min_ema21_pct": 0.01,
                "separacion_min_emas_pct": 0.02,
                "stop_loss_pct": 0.6,
                "take_profit_pct": 1.2,
            },
        },
    }


class TestFase3(unittest.TestCase):
    def test_aleatoria_determinista_con_misma_semilla(self) -> None:
        e1 = EstrategiaAleatoria(semilla=123, probabilidad_compra=0.25)
        e2 = EstrategiaAleatoria(semilla=123, probabilidad_compra=0.25)

        s1 = GestorSeriesPar("BTC/EUR")
        s2 = GestorSeriesPar("BTC/EUR")
        acciones_1 = []
        acciones_2 = []

        for i in range(40):
            v = _vela("BTC/EUR", i, 100, 101, 99, 100)
            s1.agregar_vela_1m(v)
            s2.agregar_vela_1m(v)
            a1 = e1.evaluar("BTC/EUR", s1, False).accion
            # Llamar dos veces en la misma vela debe devolver exactamente el mismo resultado.
            a1_rep = e1.evaluar("BTC/EUR", s1, False).accion
            self.assertEqual(a1, a1_rep)
            a2 = e2.evaluar("BTC/EUR", s2, False).accion
            acciones_1.append(a1)
            acciones_2.append(a2)

        self.assertEqual(acciones_1, acciones_2)
        self.assertIn(Accion.COMPRAR, acciones_1)

    def test_vwap_rsi_1m_ventana_cruce_y_diagnosticos_sin_duplicar(self) -> None:
        # Construimos una serie donde:
        # 1) Primero sube (EMA corta queda abajo y VWAP queda cerca).
        # 2) Luego corrige brevemente para que RSI baje de 30.
        # 3) Luego cruza RSI por encima de 30 en vela t-2.
        # 4) En vela t toca VWAP desde arriba y rebota sobre EMA ->
        #    ventana=3 debe entrar; ventana=1 (estricto) NO debe entrar en t.
        series = GestorSeriesPar("BTC/EUR")
        precios = (
            [100.0 + i * 0.2 for i in range(20)]  # subida inicial hasta 103.8
            + [103.5, 103.0, 102.5, 102.0, 101.5, 101.0, 100.6, 100.3, 100.0]  # caída RSI < 30
            + [102.0, 102.5, 102.8]  # rebote: RSI cruza > 30 en -3/-2 y en -1 toca VWAP
        )

        est_ventana_3 = EstrategiaVwapRsi1m(
            ema_tendencia_periodo=10,
            vwap_tolerancia_pct=0.5,
            rsi_periodo=5,
            rsi_nivel_entrada=30.0,
            rsi_ventana_cruce_velas=3,
        )
        est_estricto = EstrategiaVwapRsi1m(
            ema_tendencia_periodo=10,
            vwap_tolerancia_pct=0.5,
            rsi_periodo=5,
            rsi_nivel_entrada=30.0,
            rsi_ventana_cruce_velas=1,
        )

        # Inyectamos velas salvo la última.
        for idx, p in enumerate(precios[:-1]):
            v = _vela("BTC/EUR", idx, p, p + 0.2, p - 0.2, p, v=10.0)
            series.agregar_vela_1m(v)
            est_ventana_3.evaluar("BTC/EUR", series, False)
            est_estricto.evaluar("BTC/EUR", series, False)

        # En la última vela forzamos que venga por encima del VWAP, toque el VWAP con el low y cierre por encima.
        vwap_prev = series.vwap_1m[-1]
        v_ultima = _vela(
            "BTC/EUR",
            len(precios) - 1,
            o=vwap_prev + 0.8,
            h=vwap_prev + 1.5,
            l=vwap_prev - 0.05,
            c=vwap_prev + 1.2,
            v=10.0,
        )
        series.agregar_vela_1m(v_ultima)

        sen_v3 = est_ventana_3.evaluar("BTC/EUR", series, False)
        # Segunda llamada en la misma vela (simulando 2ª cartera divergente): no debe duplicar diagnóstico.
        diag_antes = (
            est_ventana_3.obtener_diagnostico("BTC/EUR").cond_1_ok,
            est_ventana_3.obtener_diagnostico("BTC/EUR").cond_todas_ok,
        )
        est_ventana_3.evaluar("BTC/EUR", series, False)
        diag_despues = (
            est_ventana_3.obtener_diagnostico("BTC/EUR").cond_1_ok,
            est_ventana_3.obtener_diagnostico("BTC/EUR").cond_todas_ok,
        )
        self.assertEqual(diag_antes, diag_despues)

        sen_v1 = est_estricto.evaluar("BTC/EUR", series, False)
        self.assertEqual(sen_v3.accion, Accion.COMPRAR)
        self.assertEqual(sen_v1.accion, Accion.MANTENER)
        self.assertGreater(est_ventana_3.obtener_diagnostico("BTC/EUR").cond_1_ok, 0)
        self.assertGreater(est_ventana_3.obtener_diagnostico("BTC/EUR").cond_2_ok, 0)
        self.assertGreater(est_ventana_3.obtener_diagnostico("BTC/EUR").cond_3_ok, 0)
        self.assertGreaterEqual(est_ventana_3.obtener_diagnostico("BTC/EUR").cond_todas_ok, 1)

    def test_ema_5_13_26_rsi_3m_entrada_y_salida_cruce(self) -> None:
        series = GestorSeriesPar("BTC/EUR")
        est = EstrategiaEma51326Rsi3m()

        # Construimos 120 velas 1m (= 40 velas 3m):
        # 1) Tramo bajista (velas 3m 0..27) para que EMA5 < EMA13 < EMA26.
        # 2) Tramo alcista fuerte (velas 3m 28..34) para que EMA5 cruce arriba a EMA13 y EMA26 con close > VWAP y RSI > 50.
        # 3) Caída brusca final (velas 3m 35..39) para que EMA5 cruce abajo EMA13 y emita VENDER.
        precios_3m = (
            [120.0 - i * 0.5 for i in range(28)]  # baja de 120 a 106.5
            + [108.0, 111.0, 115.0, 119.0, 123.0, 127.0, 130.0]  # fuerte ruptura alcista
            + [124.0, 118.0, 112.0, 108.0, 104.0]  # caída para cruce bajista EMA5 < EMA13
        )

        entro = False
        salio = False
        tiene_pos = False
        minuto = 0
        for p in precios_3m:
            for k in range(3):
                v = _vela("BTC/EUR", minuto, p, p + 0.3, p - 0.3, p, v=5.0)
                v3, _, _ = series.agregar_vela_1m(v)
                minuto += 1
                if v3 is not None:
                    sen = est.evaluar("BTC/EUR", series, tiene_pos)
                    if sen.accion == Accion.COMPRAR:
                        entro = True
                        tiene_pos = True
                    elif sen.accion == Accion.VENDER:
                        salio = True
                        tiene_pos = False

        self.assertTrue(entro, "La estrategia 3m debería haber detectado entrada alcista.")
        self.assertTrue(salio, "La estrategia 3m debería haber salido al cruzar EMA5 < EMA13.")

    def test_ema_9_21_5m_filtro_lateral_y_tendencia(self) -> None:
        # 1) Mercado plano/enredado: las medias oscilan casi planas -> NO debe entrar.
        series_plana = GestorSeriesPar("ETH/EUR")
        est_plana = EstrategiaEma9215m(
            pendiente_min_ema21_pct=0.05, separacion_min_emas_pct=0.05
        )
        entradas_plana = 0
        minuto = 0
        for i in range(35):
            p = 100.0 + (0.02 if i % 2 == 0 else -0.02)
            for _ in range(5):
                _, v5, _ = series_plana.agregar_vela_1m(
                    _vela("ETH/EUR", minuto, p, p + 0.05, p - 0.05, p)
                )
                minuto += 1
                if v5 is not None:
                    if est_plana.evaluar("ETH/EUR", series_plana, False).accion == Accion.COMPRAR:
                        entradas_plana += 1
        self.assertEqual(entradas_plana, 0)

        # 2) Tendencia clara tras corrección -> DEBE entrar y luego salir al cruzar hacia abajo.
        series_tend = GestorSeriesPar("ETH/EUR")
        est_tend = EstrategiaEma9215m(
            pendiente_min_ema21_pct=0.01, separacion_min_emas_pct=0.02
        )
        precios_5m = (
            [110.0 - i * 0.4 for i in range(23)]  # baja de 110 a 101.2
            + [103.0, 106.0, 110.0, 114.0, 118.0, 122.0]  # subida fuerte -> cruce alcista + pendiente positiva
            + [116.0, 110.0, 104.0, 99.0, 95.0, 92.0]  # caída -> cruce contrario
        )
        entro = False
        salio = False
        tiene_pos = False
        minuto = 0
        for p in precios_5m:
            for _ in range(5):
                _, v5, _ = series_tend.agregar_vela_1m(
                    _vela("ETH/EUR", minuto, p, p + 0.5, p - 0.5, p)
                )
                minuto += 1
                if v5 is not None:
                    sen = est_tend.evaluar("ETH/EUR", series_tend, tiene_pos)
                    if sen.accion == Accion.COMPRAR:
                        entro = True
                        tiene_pos = True
                    elif sen.accion == Accion.VENDER:
                        salio = True
                        tiene_pos = False

        self.assertTrue(entro, "La estrategia 5m debería entrar en tendencia clara.")
        self.assertTrue(salio, "La estrategia 5m debería salir en cruce contrario.")

    def test_backtest_20_carteras_en_paralelo_y_exportaciones(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            carpeta_export = str(Path(tmp) / "exportaciones")
            ruta_db = str(Path(tmp) / "simulador.db")
            cfg = _config_fase3(carpeta_export, ruta_db)

            estrategias = construir_estrategias_desde_config(cfg)
            self.assertEqual(len(estrategias), 5)

            filas_btc = _generar_filas_ondulantes(300, base=60000.0, amplitud=600.0)
            filas_eth = _generar_filas_ondulantes(300, base=3000.0, amplitud=35.0)
            exchange = ExchangeSintetico({"BTC/EUR": filas_btc, "ETH/EUR": filas_eth})

            reloj_futuro = lambda: _ts_utc(400)
            cliente = ClienteMercadoKraken(
                cfg["datos"], exchange_inyectado=exchange, reloj_ms=reloj_futuro
            )
            almacen = AlmacenSQLite(ruta_db)
            exportador = ExportadorResultados(carpeta_export, separador_csv=",")

            motor = MotorSimulador(
                config=cfg,
                estrategias=estrategias,
                almacen=almacen,
                cliente_mercado=cliente,
                exportador=exportador,
            )

            resumenes = motor.ejecutar_backtest(fuente="kraken")

            # 5 estrategias x 2 pares x 2 modos (realista/sin_comision) = 20 carteras.
            self.assertEqual(len(resumenes), 20)

            # Comprobar que resumen.csv tiene las 20 filas y columnas de diagnóstico.
            with (Path(carpeta_export) / "resumen.csv").open("r", encoding="utf-8-sig") as f:
                filas_resumen = list(csv.DictReader(f))
            self.assertEqual(len(filas_resumen), 20)

            # Comprobar que ComprarYMantener tiene vs_comprar_y_mantener_pct == 0.0000.
            filas_bh = [r for r in filas_resumen if r["estrategia"] == "ComprarYMantener"]
            self.assertEqual(len(filas_bh), 4)
            for row in filas_bh:
                self.assertAlmostEqual(float(row["vs_comprar_y_mantener_pct"]), 0.0, places=4)

            # Comprobar que VWAP_RSI_1m exporta contadores de diagnóstico numéricos.
            filas_a = [r for r in filas_resumen if r["estrategia"] == "VWAP_RSI_1m"]
            self.assertEqual(len(filas_a), 4)
            for row in filas_a:
                self.assertNotEqual(row["diag_cond_1_ok"], "")
                self.assertGreaterEqual(int(row["diag_cond_1_ok"]), 0)

            almacen.cerrar()


if __name__ == "__main__":
    unittest.main()
