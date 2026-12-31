"""Cliente de datos de mercado gratuitos usando endpoints públicos (ccxt: OKX, Kraken, etc.).

Características:
- Coste cero, sin API key ni cuenta. Nunca envía órdenes reales.
- Soporta OKX (por defecto), Kraken, Gate.io, Binance, Bybit u otro exchange público de ccxt.
- Respeta rate limits (`enableRateLimit=True`), reintentos con backoff y paginación en OKX.
- Filtra velas aún abiertas para evitar cualquier sesgo de mirar al futuro.
- Detecta huecos temporales en velas de 1m y registra incidencias.
- Incluye carga desde CSV y plan B con CoinGecko para precio actual de respaldo.
"""

from __future__ import annotations

import csv
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from datos.respaldo_coingecko import RespaldoCoinGecko
from simulador.modelos import HuecoDatos, Vela, ms_a_iso_utc

logger = logging.getLogger(__name__)

MS_POR_MINUTO = 60_000

# Límite máximo de velas por petición en endpoints públicos habituales.
LIMITE_POR_PETICION_EXCHANGE: Dict[str, int] = {
    "okx": 300,
    "kraken": 720,
    "binance": 1000,
    "gateio": 1000,
    "bybit": 1000,
}


class ClienteMercadoKraken:
    """Obtiene velas 1m públicas vía ccxt (OKX por defecto, o Kraken/otros) con reintentos.

    Nota: se mantiene el nombre de clase ClienteMercadoKraken por compatibilidad
    con los tests previos y también se expone como alias `ClienteMercadoPublico`.
    """

    def __init__(
        self,
        config_datos: Dict[str, Any],
        exchange_inyectado: Optional[Any] = None,
        reloj_ms: Optional[Callable[[], int]] = None,
    ) -> None:
        self.exchange_id = str(config_datos.get("exchange", "okx")).strip().lower()
        self.max_reintentos = int(config_datos.get("max_reintentos", 5))
        self.espera_inicial = float(config_datos.get("espera_inicial_reintento_seg", 2.0))
        self.backoff_factor = float(config_datos.get("backoff_factor", 2.0))
        self.timeout_ms = int(config_datos.get("timeout_ms", 15000))
        self._reloj_ms = reloj_ms or (lambda: int(time.time() * 1000))

        self.respaldo_coingecko = RespaldoCoinGecko(
            habilitado=bool(config_datos.get("coingecko_habilitado", True)),
            timeout_seg=int(config_datos.get("coingecko_timeout_seg", 10)),
            min_intervalo_seg=float(config_datos.get("coingecko_min_intervalo_seg", 6.0)),
        )

        self._exchange = exchange_inyectado

    def _obtener_exchange(self) -> Any:
        """Inicializa el cliente ccxt en modo estrictamente público (sin credenciales)."""
        if self._exchange is not None:
            return self._exchange

        try:
            import ccxt  # Importación diferida para facilitar pruebas offline.
        except ImportError as exc:
            raise RuntimeError(
                "Falta la librería 'ccxt'. Instala dependencias con: pip install -r requirements.txt"
            ) from exc

        if not hasattr(ccxt, self.exchange_id):
            raise ValueError(f"Exchange ccxt no reconocido: '{self.exchange_id}'")

        clase_exchange = getattr(ccxt, self.exchange_id)
        exchange = clase_exchange(
            {
                "enableRateLimit": True,
                "timeout": self.timeout_ms,
                # Nunca configurar apiKey ni secret en este simulador.
            }
        )
        if getattr(exchange, "apiKey", None) or getattr(exchange, "secret", None):
            raise RuntimeError(
                "Seguridad: se detectaron credenciales en el cliente ccxt. "
                "Este simulador solo permite endpoints públicos."
            )
        self._exchange = exchange
        return self._exchange

    def _fetch_lote_con_reintentos(
        self,
        exchange: Any,
        par: str,
        limite_lote: int,
        desde_ms: Optional[int] = None,
    ) -> Tuple[Optional[List[List[Any]]], Optional[Exception]]:
        espera = self.espera_inicial
        ultimo_error: Optional[Exception] = None

        for intento in range(1, self.max_reintentos + 1):
            try:
                crudo = exchange.fetch_ohlcv(
                    par,
                    timeframe="1m",
                    since=desde_ms,
                    limit=limite_lote,
                )
                return crudo, None
            except Exception as exc:
                ultimo_error = exc
                logger.warning(
                    "Error %s (%s) intento %d/%d: %s",
                    self.exchange_id.upper(),
                    par,
                    intento,
                    self.max_reintentos,
                    exc,
                )
                if intento < self.max_reintentos:
                    time.sleep(espera)
                    espera *= self.backoff_factor

        return None, ultimo_error

    def descargar_velas_1m(
        self,
        par: str,
        limite: int = 720,
        desde_ms: Optional[int] = None,
    ) -> Tuple[List[Vela], List[HuecoDatos]]:
        """Descarga velas CERRADAS de 1 minuto con reintentos y paginación si aplica.

        - En OKX cada llamada pública devuelve hasta 300 velas; si se piden más
          (p. ej. 720 para backtest de 12 h) y `desde_ms` es None, pagina hacia
          atrás automáticamente de forma respetuosa con el rate limit.
        - En Kraken el endpoint público OHLC entrega un máximo de 720 velas.
        """
        incidencias: List[HuecoDatos] = []
        exchange = self._obtener_exchange()
        max_lote = LIMITE_POR_PETICION_EXCHANGE.get(self.exchange_id, 300)

        crudo_total: List[List[Any]] = []
        primer_lote, err = self._fetch_lote_con_reintentos(
            exchange, par, limite_lote=min(limite, max_lote), desde_ms=desde_ms
        )

        if primer_lote is None:
            ahora_iso = ms_a_iso_utc(self._reloj_ms())
            incidencias.append(
                HuecoDatos(
                    fecha_utc=ahora_iso,
                    tipo="error_red",
                    par=par,
                    detalle=(
                        f"Fallo tras {self.max_reintentos} reintentos en "
                        f"{self.exchange_id.upper()}: {err}"
                    ),
                )
            )
            precio_respaldo = self.respaldo_coingecko.obtener_precio_actual(par)
            if precio_respaldo is not None:
                incidencias.append(
                    HuecoDatos(
                        fecha_utc=ahora_iso,
                        tipo="respaldo_coingecko",
                        par=par,
                        detalle=(
                            f"{self.exchange_id.upper()} caído; precio ticker respaldo "
                            f"CoinGecko={precio_respaldo:.6g}. No se inventan velas 1m."
                        ),
                    )
                )
            return [], incidencias

        crudo_total.extend(primer_lote)

        # Si el exchange (como OKX) devuelve bloques menores al límite solicitado,
        # paginamos hacia atrás hasta completar `limite` velas (con tope de seguridad).
        if (
            desde_ms is None
            and self.exchange_id != "kraken"
            and len(crudo_total) >= max_lote
            and len(crudo_total) < limite
        ):
            max_paginas = 10
            for _ in range(max_paginas):
                if len(crudo_total) >= limite:
                    break
                mas_antiguo_ms = min(int(f[0]) for f in crudo_total)
                faltan = limite - len(crudo_total)
                tam_pag = min(faltan, 100 if self.exchange_id == "okx" else max_lote)
                ventana_desde = mas_antiguo_ms - tam_pag * MS_POR_MINUTO
                lote_prev, err_prev = self._fetch_lote_con_reintentos(
                    exchange, par, limite_lote=tam_pag, desde_ms=ventana_desde
                )
                if not lote_prev or err_prev is not None:
                    break
                anteriores = [f for f in lote_prev if int(f[0]) < mas_antiguo_ms]
                if not anteriores:
                    break
                crudo_total.extend(anteriores)

        ahora_ms = self._reloj_ms()
        velas_cerradas: List[Vela] = []
        vistos = set()

        for fila in crudo_total:
            ts_ms = int(fila[0])
            # Descartar vela aún en formación (solo velas cerradas).
            if ts_ms + MS_POR_MINUTO > ahora_ms:
                continue
            if ts_ms in vistos:
                continue
            vistos.add(ts_ms)
            velas_cerradas.append(
                Vela(
                    par=par,
                    timeframe="1m",
                    timestamp_ms=ts_ms,
                    open=float(fila[1]),
                    high=float(fila[2]),
                    low=float(fila[3]),
                    close=float(fila[4]),
                    volume=float(fila[5]),
                )
            )

        velas_cerradas.sort(key=lambda v: v.timestamp_ms)
        if len(velas_cerradas) > limite:
            velas_cerradas = velas_cerradas[-limite:]

        return velas_cerradas, incidencias

    @staticmethod
    def detectar_huecos_1m(
        par: str,
        velas: List[Vela],
        ultimo_ts_conocido_ms: Optional[int] = None,
    ) -> List[HuecoDatos]:
        """Detecta saltos temporales > 1 minuto en la serie ordenada de velas 1m."""
        huecos: List[HuecoDatos] = []
        if not velas:
            return huecos

        prev_ts = ultimo_ts_conocido_ms
        for vela in velas:
            if prev_ts is not None:
                diferencia = vela.timestamp_ms - prev_ts
                if diferencia > MS_POR_MINUTO:
                    perdidas = (diferencia // MS_POR_MINUTO) - 1
                    huecos.append(
                        HuecoDatos(
                            fecha_utc=ms_a_iso_utc(vela.timestamp_ms),
                            tipo="hueco_velas",
                            par=par,
                            inicio_hueco_utc=ms_a_iso_utc(prev_ts + MS_POR_MINUTO),
                            fin_hueco_utc=ms_a_iso_utc(vela.timestamp_ms),
                            velas_perdidas=int(perdidas),
                            detalle=f"Faltan {perdidas} vela(s) consecutiva(s) de 1m.",
                        )
                    )
            prev_ts = vela.timestamp_ms
        return huecos


# Alias más descriptivo para multi-exchange (OKX, Kraken, Gate.io, etc.)
ClienteMercadoPublico = ClienteMercadoKraken


def _parsear_timestamp_ms(valor: str) -> int:
    """Acepta timestamp en segundos, milisegundos o fecha ISO-8601 UTC."""
    texto = valor.strip()
    try:
        num = float(texto)
        if num < 1e11:
            return int(round(num * 1000))
        return int(round(num))
    except ValueError:
        pass

    limpio = texto.replace("Z", "+00:00")
    dt = datetime.fromisoformat(limpio)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def cargar_velas_1m_desde_csv(ruta_csv: str, par: str) -> List[Vela]:
    """Carga velas 1m desde un CSV local (estándar con cabecera o OHLCVT sin cabecera)."""
    ruta = Path(ruta_csv)
    if not ruta.exists():
        raise FileNotFoundError(f"No se encontró el archivo CSV: {ruta_csv}")

    velas: List[Vela] = []
    vistos = set()

    with ruta.open("r", encoding="utf-8-sig", newline="") as f:
        muestra = f.read(2048)
        f.seek(0)
        delimitador = ";" if muestra.count(";") > muestra.count(",") else ","
        lector = csv.reader(f, delimiter=delimitador)

        primera_fila = next(lector, None)
        if not primera_fila:
            return []

        primera_celda = primera_fila[0].strip().lower()
        tiene_cabecera = not primera_celda.replace(".", "", 1).isdigit()

        if tiene_cabecera:
            cabecera = [c.strip().lower() for c in primera_fila]
            idx_ts = next(
                (i for i, c in enumerate(cabecera) if c in ("timestamp", "timestamp_ms", "fecha", "date", "time")),
                0,
            )
            idx_o = cabecera.index("open") if "open" in cabecera else 1
            idx_h = cabecera.index("high") if "high" in cabecera else 2
            idx_l = cabecera.index("low") if "low" in cabecera else 3
            idx_c = cabecera.index("close") if "close" in cabecera else 4
            idx_v = cabecera.index("volume") if "volume" in cabecera else 5
            filas_iter = lector
        else:
            idx_ts, idx_o, idx_h, idx_l, idx_c, idx_v = 0, 1, 2, 3, 4, 5
            filas_iter = [primera_fila] + list(lector)

        for fila in filas_iter:
            if not fila or len(fila) < 6:
                continue
            ts_ms = _parsear_timestamp_ms(fila[idx_ts])
            if ts_ms in vistos:
                continue
            vistos.add(ts_ms)
            velas.append(
                Vela(
                    par=par,
                    timeframe="1m",
                    timestamp_ms=ts_ms,
                    open=float(fila[idx_o]),
                    high=float(fila[idx_h]),
                    low=float(fila[idx_l]),
                    close=float(fila[idx_c]),
                    volume=float(fila[idx_v]),
                )
            )

    velas.sort(key=lambda v: v.timestamp_ms)
    return velas
