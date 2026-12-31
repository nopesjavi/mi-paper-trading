"""Pruebas automáticas de la Fase 4 (decisor_ia, throttling, reemplazo Estrategia B y panel HTML)."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from datos.agregador import GestorSeriesPar
from datos.escaner_volatilidad import analizar_tickers_okx
from datos.mercado import ClienteMercadoKraken
from estrategias.fabrica import construir_estrategias_desde_config
from estrategias.ia_estrategia import EstrategiaIA
from ia.decisor_ia import (
    ConfigDecisorIA,
    DecisorIA,
    extraer_y_validar_json_ia,
)
from persistencia.estado_sqlite import AlmacenSQLite
from reportes.exportador import ExportadorResultados
from simulador.modelos import Accion, Vela
from simulador.motor import MotorSimulador


def _ts_utc(minuto_offset: int) -> int:
    base = int(datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    return base + minuto_offset * 60_000


def _vela(par: str, minuto_offset: int, precio: float) -> Vela:
    return Vela(
        par=par,
        timeframe="1m",
        timestamp_ms=_ts_utc(minuto_offset),
        open=precio,
        high=precio * 1.002,
        low=precio * 0.998,
        close=precio,
        volume=10.0,
    )


class ExchangeFalso:
    def __init__(self, filas_por_par: Dict[str, List[List[float]]]) -> None:
        self.filas_por_par = filas_por_par

    def fetch_ohlcv(
        self, par: str, timeframe: str = "1m", since: int = None, limit: int = 720
    ) -> List[List[float]]:
        return self.filas_por_par.get(par, [])[:limit]


class TestFase4(unittest.TestCase):
    def test_validacion_estricta_json_ia_y_fallbacks(self) -> None:
        # 1. JSON válido limpio.
        ok = extraer_y_validar_json_ia(
            '{"accion": "comprar", "porcentaje_cartera": 15, "stop_loss_pct": 0.5, "motivo": "rebote"}'
        )
        self.assertEqual(ok["accion"], "comprar")
        self.assertEqual(ok["porcentaje_cartera"], 15.0)
        self.assertEqual(ok["stop_loss_pct"], 0.5)

        # 2. JSON envuelto en bloque markdown ```json ... ``` -> también se extrae limpio.
        md = extraer_y_validar_json_ia(
            '```json\n{"accion": "vender", "porcentaje_cartera": 0, "stop_loss_pct": 0}\n```'
        )
        self.assertEqual(md["accion"], "vender")

        # 3. Casos rotos / raros -> SIEMPRE fallback a 'mantener'.
        casos_malos = [
            "",
            "no es json",
            '{"accion": "apalancado_x100", "porcentaje_cartera": 20, "stop_loss_pct": 1}',
            '{"accion": "comprar", "porcentaje_cartera": 0, "stop_loss_pct": 1}',
            '{"accion": "comprar", "porcentaje_cartera": 20, "stop_loss_pct": 0}',
            '{"accion": "comprar", "porcentaje_cartera": 150, "stop_loss_pct": 1}',
            '{"accion": "comprar", "porcentaje_cartera": "mucho", "stop_loss_pct": 1}',
            '{"accion": "comprar", "porcentaje_cartera": true, "stop_loss_pct": 1}',
            '{"accion": "comprar", "porcentaje_cartera": NaN, "stop_loss_pct": 1}',
        ]
        for texto in casos_malos:
            res = extraer_y_validar_json_ia(texto)
            self.assertEqual(res["accion"], "mantener", f"Debió caer a mantener con: {texto}")

    def test_throttling_y_cache_misma_vela_en_estrategia_ia(self) -> None:
        llamadas = {"n": 0}

        def transporte_falso(sistema: str, usuario: str) -> str:
            llamadas["n"] += 1
            return json.dumps(
                {
                    "accion": "comprar",
                    "porcentaje_cartera": 80.0,  # Luego GestorRiesgo lo recortará a 20 %
                    "stop_loss_pct": 0.5,
                    "motivo": "prueba_ia",
                }
            )

        decisor = DecisorIA(
            ConfigDecisorIA(proveedor="ollama", modelo="llama3.2"),
            transporte_inyectado=transporte_falso,
        )
        est = EstrategiaIA(
            decisor=decisor,
            nombre="Estrategia_IA",
            timeframe="3m",
            intervalo_min_minutos=60,
        )

        series = GestorSeriesPar("BTC/EUR")
        # Alimentamos 120 minutos (40 velas de 3m). Con intervalo de 60 min y calentamiento de 5 velas 3m (min 12):
        # solo debería consultar ~2 veces en 2 horas, nunca 40 veces.
        for m in range(120):
            v3, _, _ = series.agregar_vela_1m(_vela("BTC/EUR", m, 100.0 + m * 0.05))
            if v3 is not None:
                # Simula llamada doble en misma vela (realista y sin_comision) -> caché evita doble llamada.
                s1 = est.evaluar("BTC/EUR", series, False)
                s2 = est.evaluar("BTC/EUR", series, False)
                self.assertEqual(s1.accion, s2.accion)

        self.assertGreaterEqual(llamadas["n"], 1)
        self.assertLessEqual(llamadas["n"], 2)

    def test_reemplazo_estrategia_b_recorte_riesgo_y_panel_html(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            carpeta_export = str(Path(tmp) / "exportaciones")
            ruta_db = str(Path(tmp) / "sim.db")

            cfg: Dict[str, Any] = {
                "general": {
                    "pares": ["BTC/EUR"],
                    "capital_inicial_eur": 100.0,
                    "ruta_sqlite": ruta_db,
                    "carpeta_exportaciones": carpeta_export,
                    "csv_separador": ",",
                    "generar_grafico_al_exportar": False,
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
                    "ema_5_13_26_rsi_3m": {"activa": True, "nombre": "EMA_5_13_26_RSI_3m"},
                },
                "ia": {
                    "activa": True,
                    "nombre": "Estrategia_IA",
                    "proveedor": "ollama",
                    "modelo": "llama3.2",
                    "timeframe": "3m",
                    "intervalo_min_minutos": 60,
                    "reemplazar_estrategia_b": True,
                    "take_profit_ratio_rr": 2.0,
                    "prompt_estrategia": "Compra si sube.",
                },
            }

            def transporte_compra(sistema: str, usuario: str) -> str:
                # La IA pide 90 % de cartera -> el GestorRiesgo DEBE recortarlo a 20 %.
                return json.dumps(
                    {
                        "accion": "comprar",
                        "porcentaje_cartera": 90.0,
                        "stop_loss_pct": 0.5,
                        "motivo": "impulso_alcista",
                    }
                )

            estrategias = construir_estrategias_desde_config(
                cfg, transporte_ia_inyectado=transporte_compra
            )
            nombres = [e.nombre for e in estrategias]
            self.assertIn("Estrategia_IA", nombres)
            self.assertNotIn("EMA_5_13_26_RSI_3m", nombres)

            # 30 velas 1m (= 10 velas 3m) con subida clara para que la IA compre y cierre con beneficio.
            filas = [
                [_ts_utc(i), 100.0 + i * 0.2, 100.4 + i * 0.2, 99.9 + i * 0.2, 100.2 + i * 0.2, 10.0]
                for i in range(30)
            ]
            exchange = ExchangeFalso({"BTC/EUR": filas})
            cliente = ClienteMercadoKraken(
                cfg["datos"], exchange_inyectado=exchange, reloj_ms=lambda: _ts_utc(60)
            )
            almacen = AlmacenSQLite(ruta_db)
            exportador = ExportadorResultados(carpeta_export)

            motor = MotorSimulador(
                config=cfg,
                estrategias=estrategias,
                almacen=almacen,
                cliente_mercado=cliente,
                exportador=exportador,
            )
            motor.ejecutar_backtest(fuente="kraken")

            # Comprobar que la IA ejecutó operación recortada al 20 % (~20 € de coste, no 90 €).
            ops = almacen.cargar_operaciones()
            ops_ia_cero = [
                o for o in ops if o.estrategia == "Estrategia_IA" and o.cartera == "sin_comision"
            ]
            self.assertGreaterEqual(len(ops_ia_cero), 1)
            coste_aprox = ops_ia_cero[0].cantidad * ops_ia_cero[0].precio_entrada
            self.assertAlmostEqual(coste_aprox, 20.0, places=2)

            # Comprobar que se generó el panel HTML unificado y estado_live.json.
            ruta_html = Path(carpeta_export) / "panel_resultados.html"
            ruta_json = Path(carpeta_export) / "estado_live.json"
            self.assertTrue(ruta_html.exists())
            self.assertTrue(ruta_json.exists())
            contenido = ruta_html.read_text(encoding="utf-8")
            self.assertIn("Estrategia_IA", contenido)
            self.assertIn("impulso_alcista", contenido)
            self.assertIn("Dinero total CON comisiones", contenido)
            self.assertIn("Dinero total SIN comisiones", contenido)
            self.assertIn("Historial de operaciones: Compra, Venta y Por Qué", contenido)

            almacen.cerrar()

    def test_escaner_volatilidad_okx_filtra_liquidez_y_ordena(self) -> None:
        datos_mock = [
            {"instId": "BTC-USDC", "last": "90000", "open24h": "89000", "high24h": "91000", "low24h": "88000", "volCcy24h": "50000000"},
            {"instId": "PEPE-USDC", "last": "0.00002", "open24h": "0.000018", "high24h": "0.000022", "low24h": "0.000017", "volCcy24h": "8000000"},
            {"instId": "ILQ-USDC", "last": "1.5", "open24h": "1.0", "high24h": "2.0", "low24h": "0.5", "volCcy24h": "1000"},  # ilíquida -> descartada
            {"instId": "USDT-USDC", "last": "1.0", "open24h": "1.0", "high24h": "1.01", "low24h": "0.99", "volCcy24h": "99999999"},  # stable -> descartada
            {"instId": "DOGE-EUR", "last": "0.3", "open24h": "0.28", "high24h": "0.33", "low24h": "0.27", "volCcy24h": "4000000"},
        ]
        top_usdc = analizar_tickers_okx(datos_mock, divisa="USDC", volumen_min_24h=500_000, top_n=5)
        self.assertEqual([f.par for f in top_usdc], ["PEPE/USDC", "BTC/USDC"])
        self.assertGreater(top_usdc[0].rango_24h_pct, top_usdc[1].rango_24h_pct)


if __name__ == "__main__":
    unittest.main()
