"""Plan B gratuito con la API pública de CoinGecko (sin API key).

Limitaciones importantes (documentadas para el usuario):
1. Rate limits estrictos (~10-30 peticiones/min por IP en la API pública gratuita).
2. NO proporciona velas de 1m, 3m ni 5m ni volumen por vela en la capa gratuita.
3. El precio es un agregado global, no idéntico al libro de órdenes de Kraken.

Por tanto, se usa ÚNICAMENTE como respaldo de precio actual (ticker) si Kraken
falla temporalmente, sin fabricar velas falsas ni disparar entradas técnicas.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, Optional, Tuple

try:
    import requests
except ImportError:  # Fallback a librería estándar si aún no se instalaron dependencias.
    requests = None

logger = logging.getLogger(__name__)

# Mapa de símbolos base habituales a IDs de CoinGecko.
MAPA_MONEDAS_COINGECKO: Dict[str, str] = {
    "BTC": "bitcoin",
    "XBT": "bitcoin",
    "ETH": "ethereum",
    "SOL": "solana",
    "XRP": "ripple",
    "ADA": "cardano",
    "LTC": "litecoin",
    "DOT": "polkadot",
    "LINK": "chainlink",
    "DOGE": "dogecoin",
    "PEPE": "pepe",
    "WIF": "dogwifcoin",
    "BONK": "bonk",
    "SUI": "sui",
    "AVAX": "avalanche-2",
    "SHIB": "shiba-inu",
    "FLOKI": "floki",
    "POPCAT": "popcat",
    "PENGU": "pudgy-penguins",
    "ARB": "arbitrum",
    "OP": "optimism",
    "NEAR": "near",
    "APT": "aptos",
}


class RespaldoCoinGecko:
    """Cliente minimalista y gratuito para consultar precios spot en CoinGecko."""

    URL_PRECIO = "https://api.coingecko.com/api/v3/simple/price"

    def __init__(
        self,
        habilitado: bool = True,
        timeout_seg: int = 10,
        min_intervalo_seg: float = 6.0,
    ) -> None:
        self.habilitado = habilitado
        self.timeout_seg = timeout_seg
        self.min_intervalo_seg = min_intervalo_seg
        self._ultima_peticion_ts: float = 0.0

    @staticmethod
    def _parsear_par(par: str) -> Optional[Tuple[str, str]]:
        """Convierte 'BTC/EUR' en ('bitcoin', 'eur') o 'PEPE/USDC' en ('pepe', 'usd')."""
        if "/" not in par:
            return None
        base, cotizada = par.upper().split("/", 1)
        coin_id = MAPA_MONEDAS_COINGECKO.get(base)
        if not coin_id:
            return None
        divisa = "usd" if cotizada in ("USDC", "USDT", "USD") else cotizada.lower()
        return coin_id, divisa

    def obtener_precio_actual(self, par: str) -> Optional[float]:
        """Obtiene el precio actual de respaldo o None si no está disponible."""
        if not self.habilitado:
            return None

        mapeado = self._parsear_par(par)
        if not mapeado:
            logger.warning("CoinGecko respaldo: par '%s' no mapeado.", par)
            return None

        coin_id, divisa = mapeado

        # Respetar intervalo mínimo para no saturar la cuota gratuita pública.
        ahora = time.monotonic()
        espera = self.min_intervalo_seg - (ahora - self._ultima_peticion_ts)
        if espera > 0:
            time.sleep(espera)

        try:
            self._ultima_peticion_ts = time.monotonic()
            if requests is not None:
                resp = requests.get(
                    self.URL_PRECIO,
                    params={"ids": coin_id, "vs_currencies": divisa},
                    timeout=self.timeout_seg,
                )
                if resp.status_code == 429:
                    logger.warning(
                        "CoinGecko respaldo devolvió HTTP 429 (rate limit gratuito alcanzado)."
                    )
                    return None
                resp.raise_for_status()
                datos = resp.json()
            else:
                qs = urllib.parse.urlencode({"ids": coin_id, "vs_currencies": divisa})
                url = f"{self.URL_PRECIO}?{qs}"
                with urllib.request.urlopen(url, timeout=self.timeout_seg) as resp:
                    datos = json.loads(resp.read().decode("utf-8"))
            precio = datos.get(coin_id, {}).get(divisa)
            return float(precio) if precio is not None else None
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                logger.warning(
                    "CoinGecko respaldo devolvió HTTP 429 (rate limit gratuito alcanzado)."
                )
            else:
                logger.warning("Error HTTP en respaldo CoinGecko para %s: %s", par, exc)
            return None
        except Exception as exc:
            logger.warning("Error consultando respaldo CoinGecko para %s: %s", par, exc)
            return None
