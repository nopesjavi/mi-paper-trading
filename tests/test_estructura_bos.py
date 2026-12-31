"""Pruebas automáticas para Estructura_BOS_5m_1m (4 pasos) y el modo ciclo (GitHub Actions)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

from datos.agregador import GestorSeriesPar
from datos.mercado import ClienteMercadoPublico
from estrategias.control import EstrategiaComprarYMantener
from estrategias.estructura_bos_5m_1m import EstrategiaEstructuraBos5m1m
from persistencia.estado_sqlite import AlmacenSQLite
from reportes.exportador import ExportadorResultados
from simulador.modelos import Accion, Vela
from simulador.motor import MotorSimulador


def _ts(minuto: int) -> int:
    base = int(datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    return base + minuto * 60_000


def _v(par: str, minuto: int, o: float, h: float, l: float, c: float, vol: float = 10.0) -> Vela:
    return Vela(par=par, timeframe="1m", timestamp_ms=_ts(minuto), open=o, high=h, low=l, close=c, volume=vol)


class ExchangeProgresivo:
    """Simula dos pasadas consecutivas de descarga de velas (para probar --modo ciclo)."""

    def __init__(self, lotes: List[List[List[float]]]) -> None:
        self.lotes = lotes
        self.indice = 0

    def fetch_ohlcv(
        self, par: str, timeframe: str = "1m", since: int = None, limit: int = 720
    ) -> List[List[float]]:
        lote = self.lotes[min(self.indice, len(self.lotes) - 1)]
        return lote[:limit]


class TestEstructuraBosYCiclo(unittest.TestCase):
    def test_cuatro_pasos_estructura_bos_5m_1m(self) -> None:
        est = EstrategiaEstructuraBos5m1m(
            lookback_estructura_5m=10,
            impulso_multiplicador_cuerpo=1.5,
            max_velas_busqueda_ob=6,
            vigencia_zona_minutos=90,
            retest_ventana_1m=3,
            max_mecha_contra_ratio=0.25,
            min_cuerpo_confirmacion_ratio=0.50,
            buffer_sl_pct=0.10,
            sl_min_pct=0.40,
            sl_max_pct=5.00,
            ratio_riesgo_beneficio=2.0,
        )
        series = GestorSeriesPar("SOL/USDC")
        minuto = 0

        # 1. 12 bloques de 5m en consolidación tranquila entre 99 y 101 (resistencia nivel_bos = 101.0).
        for b in range(12):
            base = 100.0 + (0.2 if b % 2 == 0 else -0.2)
            for k in range(5):
                series.agregar_vela_1m(_v("SOL/USDC", minuto, base, 101.0, 99.0, base + 0.1))
                est.evaluar("SOL/USDC", series, False)
                minuto += 1

        # 2. Última vela bajista (Order Block) justo antes del impulso: bloque 12 (open=100.5 -> close=99.6, low=99.4, high=100.6).
        precios_ob = [100.5, 100.2, 100.0, 99.8, 99.6]
        for k, p in enumerate(precios_ob):
            o = 100.5 if k == 0 else precios_ob[k - 1]
            series.agregar_vela_1m(_v("SOL/USDC", minuto, o, max(o, p) + 0.1, min(o, p) - 0.2, p))
            est.evaluar("SOL/USDC", series, False)
            minuto += 1

        # 3. Quiebre BOS real de 3 velas 5m (bloques 13, 14, 15):
        #    Bloque 13 = gran impulso alcista que rompe 101.0 (open=99.6 -> close=102.8, cuerpo=3.2 >> media).
        #    Bloques 14 y 15 permanecen cerrando por encima de 101.0.
        bloques_bos = [
            (99.6, 102.8),  # v_b1: gran impulso rompiendo 101.0
            (102.8, 103.2),  # v_b2: permanece arriba
            (103.2, 102.5),  # v_b3: permanece arriba -> confirma BOS 3 velas y activa zona OB!
        ]
        for o_b, c_b in bloques_bos:
            paso = (c_b - o_b) / 5.0
            for k in range(5):
                vo = o_b + k * paso
                vc = o_b + (k + 1) * paso
                series.agregar_vela_1m(
                    _v("SOL/USDC", minuto, vo, max(vo, vc) + 0.1, min(vo, vc) - 0.1, vc)
                )
                est.evaluar("SOL/USDC", series, False)
                minuto += 1

        diag = est.obtener_diagnostico("SOL/USDC")
        self.assertEqual(diag.cond_1_ok, 1, "Debe detectar exactamente 1 BOS de 3 velas.")
        self.assertEqual(diag.cond_2_ok, 1, "Debe activar 1 zona OB válida.")

        # 4. Retest en 1m sobre la zona OB [99.4..100.6]:
        #    Primero una vela con gran mecha superior de rechazo -> debe RECHAZARSE (mantener).
        series.agregar_vela_1m(_v("SOL/USDC", minuto, 100.2, 102.0, 100.0, 100.4))
        sen_mecha = est.evaluar("SOL/USDC", series, False)
        self.assertEqual(sen_mecha.accion, Accion.MANTENER)
        minuto += 1

        #    Después una vela limpia alcista sin mecha superior (open=100.2, low=100.1, high=101.0, close=100.95) -> DEBE COMPRAR.
        series.agregar_vela_1m(_v("SOL/USDC", minuto, 100.2, 101.0, 100.1, 100.95))
        sen_ok = est.evaluar("SOL/USDC", series, False)
        self.assertEqual(sen_ok.accion, Accion.COMPRAR)
        self.assertIsNotNone(sen_ok.stop_loss_pct)
        self.assertIsNotNone(sen_ok.take_profit_pct)
        assert sen_ok.stop_loss_pct is not None and sen_ok.take_profit_pct is not None
        self.assertAlmostEqual(sen_ok.take_profit_pct / sen_ok.stop_loss_pct, 2.0, places=3)
        self.assertEqual(diag.cond_todas_ok, 1)

    def test_modo_ciclo_continuo_sin_duplicar_velas(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            carpeta_export = str(Path(tmp) / "exportaciones")
            ruta_db = str(Path(tmp) / "estado.db")
            cfg = {
                "general": {
                    "pares": ["SOL/USDC"],
                    "capital_inicial_eur": 100.0,
                    "ruta_sqlite": ruta_db,
                    "carpeta_exportaciones": carpeta_export,
                    "csv_separador": ",",
                    "generar_grafico_al_exportar": False,
                    "velas_calentamiento_live": 3,
                    "velas_backtest_kraken": 100,
                },
                "datos": {
                    "exchange": "okx",
                    "max_reintentos": 2,
                    "espera_inicial_reintento_seg": 0.01,
                    "backoff_factor": 1.0,
                    "timeout_ms": 5000,
                    "coingecko_habilitado": False,
                    "vwap_hora_reinicio_utc": 0,
                },
                "carteras": {
                    "realista": {"comision_pct": 0.20, "slippage_pct": 0.03},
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
            }

            lote1 = [[_ts(i), 50.0 + i, 51.0 + i, 49.0 + i, 50.5 + i, 10.0] for i in range(6)]
            # El lote 2 se solapa con el lote 1 (velas 2..9), igual que GitHub Actions cada 4 h.
            lote2 = [[_ts(i), 50.0 + i, 51.0 + i, 49.0 + i, 50.5 + i, 10.0] for i in range(2, 10)]
            exch = ExchangeProgresivo([lote1, lote2])

            # Ciclo 1
            bd1 = AlmacenSQLite(ruta_db)
            motor1 = MotorSimulador(
                config=cfg,
                estrategias=[EstrategiaComprarYMantener()],
                almacen=bd1,
                cliente_mercado=ClienteMercadoPublico(
                    cfg["datos"], exchange_inyectado=exch, reloj_ms=lambda: _ts(20)
                ),
                exportador=ExportadorResultados(carpeta_export),
            )
            motor1.ejecutar_ciclo_unico()
            self.assertEqual(len(bd1.cargar_velas_1m("SOL/USDC")), 6)
            bd1.cerrar()

            # Ciclo 2 (simulando nuevo arranque de GitHub Actions horas después)
            exch.indice = 1
            bd2 = AlmacenSQLite(ruta_db)
            motor2 = MotorSimulador(
                config=cfg,
                estrategias=[EstrategiaComprarYMantener()],
                almacen=bd2,
                cliente_mercado=ClienteMercadoPublico(
                    cfg["datos"], exchange_inyectado=exch, reloj_ms=lambda: _ts(20)
                ),
                exportador=ExportadorResultados(carpeta_export),
            )
            motor2.ejecutar_ciclo_unico(cerrar_al_detener=True)
            self.assertEqual(len(bd2.cargar_velas_1m("SOL/USDC")), 10)
            self.assertEqual(len(bd2.cargar_huecos()), 0)
            # Debe haber cerrado 2 operaciones finales (realista y sin_comision) sin duplicar compra.
            self.assertEqual(len(bd2.cargar_operaciones()), 2)
            bd2.cerrar()


if __name__ == "__main__":
    unittest.main()
