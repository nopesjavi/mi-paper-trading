"""Punto de entrada CLI del simulador de paper trading (Fase 3)."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Any, Dict, List

import yaml

from datos.escaner_volatilidad import (
    escanear_volatilidad_okx,
    imprimir_ranking_volatilidad,
)
from datos.mercado import ClienteMercadoPublico
from estrategias.fabrica import construir_estrategias_desde_config
from ia.decisor_ia import cargar_dotenv_simple
from persistencia.estado_sqlite import AlmacenSQLite
from reportes.exportador import ExportadorResultados
from reportes.servidor_web import (
    ejecutar_servidor_web_bloqueante,
    iniciar_servidor_web_en_hilo,
)
from simulador.motor import MotorSimulador


def configurar_logging(nivel: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, nivel.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def cargar_config(ruta_config: Path) -> Dict[str, Any]:
    if not ruta_config.exists():
        raise FileNotFoundError(f"No se encontró el archivo de configuración: {ruta_config}")
    with ruta_config.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def parsear_rutas_csv(argumentos_csv: List[str], pares: List[str]) -> Dict[str, str]:
    """Interpreta --csv PAR=RUTA o --csv RUTA (si solo hay un par configurado)."""
    rutas: Dict[str, str] = {}
    for item in argumentos_csv:
        if "=" in item:
            par, ruta = item.split("=", 1)
            rutas[par.strip().upper()] = ruta.strip()
        elif len(pares) == 1:
            rutas[pares[0].upper()] = item.strip()
        else:
            raise ValueError(
                f"Con múltiples pares ({pares}), indica cada CSV como PAR=RUTA. Recibido: '{item}'"
            )
    return rutas


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Simulador de paper trading multi-estrategia con precios reales (coste cero)."
    )
    parser.add_argument(
        "--modo",
        choices=["backtest", "live", "ciclo", "web"],
        default="backtest",
        help="Modo: 'backtest' (histórico), 'live' (tiempo real), 'ciclo' (GitHub Actions) o 'web' (solo visor http://localhost:8050).",
    )
    parser.add_argument(
        "--fuente",
        choices=["exchange", "okx", "kraken", "sqlite", "csv"],
        default="exchange",
        help="Fuente de velas 1m en modo backtest (exchange/okx/kraken=API pública configurada, sqlite=histórico propio, csv=archivo local).",
    )
    parser.add_argument(
        "--escanear-volatilidad",
        action="store_true",
        help="Muestra en vivo las criptos más volátiles y líquidas de OKX en las últimas 24h y termina.",
    )
    parser.add_argument(
        "--divisa",
        default="USDC",
        help="Divisa cotizada para --escanear-volatilidad (ej. USDC o EUR).",
    )
    parser.add_argument(
        "--csv",
        action="append",
        default=[],
        help="Ruta de CSV en modo --fuente csv. Formato: BTC/EUR=ruta_btc.csv (repetible por par).",
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="Ruta al archivo de configuración YAML (por defecto: config.yaml).",
    )
    parser.add_argument(
        "--reiniciar-estado",
        action="store_true",
        help="En modo live, limpia carteras/operaciones previas antes de arrancar (conservando las velas 1m acumuladas).",
    )
    parser.add_argument(
        "--cerrar-al-detener",
        action="store_true",
        help="En modo live, cierra las posiciones abiertas al detener el programa con Ctrl+C.",
    )
    parser.add_argument(
        "--grafico",
        action="store_true",
        help="Genera el gráfico PNG exportaciones/evolucion_carteras.png con matplotlib.",
    )
    parser.add_argument(
        "--web",
        action="store_true",
        help="En modo live, abre además el servidor web local en http://127.0.0.1:<puerto>.",
    )
    parser.add_argument(
        "--puerto",
        type=int,
        default=8050,
        help="Puerto local para el panel web (por defecto: 8050).",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Nivel de detalle de logs.",
    )
    args = parser.parse_args()

    configurar_logging(args.log_level)
    logger = logging.getLogger("main")

    if args.escanear_volatilidad:
        filas = escanear_volatilidad_okx(divisa=args.divisa, top_n=10)
        imprimir_ranking_volatilidad(filas, divisa=args.divisa.upper())
        return

    base_dir = Path(__file__).resolve().parent
    cargar_dotenv_simple(base_dir / ".env")
    ruta_config = Path(args.config)
    if not ruta_config.is_absolute():
        ruta_config = base_dir / ruta_config

    config = cargar_config(ruta_config)
    if args.fuente in ("okx", "kraken"):
        config["datos"]["exchange"] = args.fuente
    if args.grafico:
        config["general"]["generar_grafico_al_exportar"] = True

    estrategias = construir_estrategias_desde_config(config, base_dir=base_dir)
    logger.info(
        "Exchange público: %s | Estrategias activas (%d): %s",
        config["datos"].get("exchange", "okx").upper(),
        len(estrategias),
        ", ".join(e.nombre for e in estrategias),
    )

    ruta_sqlite_live = base_dir / config["general"]["ruta_sqlite"]
    carpeta_export = base_dir / config["general"]["carpeta_exportaciones"]
    separador_csv = config["general"].get("csv_separador", ",")

    if args.modo == "web":
        ejecutar_servidor_web_bloqueante(carpeta_export, puerto=args.puerto)
        return

    cliente_mercado = ClienteMercadoPublico(config["datos"])
    exportador = ExportadorResultados(str(carpeta_export), separador_csv=separador_csv)

    if args.modo == "backtest":
        almacen_bt = AlmacenSQLite(":memory:")
        almacen_historico = None
        try:
            if args.fuente == "sqlite":
                almacen_historico = AlmacenSQLite(str(ruta_sqlite_live))

            rutas_csv = (
                parsear_rutas_csv(args.csv, config["general"]["pares"])
                if args.fuente == "csv"
                else None
            )

            motor = MotorSimulador(
                config=config,
                estrategias=estrategias,
                almacen=almacen_bt,
                cliente_mercado=cliente_mercado,
                exportador=exportador,
            )
            motor.ejecutar_backtest(
                fuente=args.fuente,
                rutas_csv_por_par=rutas_csv,
                almacen_historico_sqlite=almacen_historico,
            )
            logger.info("Exportaciones guardadas en: %s", carpeta_export)
        finally:
            almacen_bt.cerrar()
            if almacen_historico is not None:
                almacen_historico.cerrar()
    else:
        almacen_live = AlmacenSQLite(str(ruta_sqlite_live))
        servidor_web = None
        try:
            if args.reiniciar_estado:
                logger.info("Reiniciando estado de carteras (conservando velas 1m acumuladas)...")
                almacen_live.reiniciar_estado_simulacion(conservar_velas=True)

            if args.modo == "live" and args.web:
                servidor_web, _ = iniciar_servidor_web_en_hilo(
                    carpeta_export, puerto=args.puerto
                )

            motor = MotorSimulador(
                config=config,
                estrategias=estrategias,
                almacen=almacen_live,
                cliente_mercado=cliente_mercado,
                exportador=exportador,
            )
            if args.modo == "ciclo":
                motor.ejecutar_ciclo_unico(cerrar_al_detener=args.cerrar_al_detener)
            else:
                motor.ejecutar_live(cerrar_al_detener=args.cerrar_al_detener)
        finally:
            if servidor_web is not None:
                servidor_web.shutdown()
                servidor_web.server_close()
            almacen_live.cerrar()


if __name__ == "__main__":
    main()
