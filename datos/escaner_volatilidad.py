"""Escáner gratuito de volatilidad en vivo sobre los pares spot públicos de OKX.

Usa el endpoint público de OKX (/api/v5/market/tickers?instType=SPOT), sin API key,
para ordenar las criptomonedas con liquidez real por amplitud intradía 24h ((high - low) / low).
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from typing import List, Optional

try:
    import requests
except ImportError:
    requests = None

try:
    from tabulate import tabulate
except ImportError:
    tabulate = None


URL_TICKERS_OKX = "https://www.okx.com/api/v5/market/tickers?instType=SPOT"


@dataclass(frozen=True)
class FilaVolatilidadOKX:
    par: str
    precio_actual: float
    rango_24h_pct: float
    cambio_24h_pct: float
    volumen_24h_cotizada: float


def analizar_tickers_okx(
    datos_crudos: List[dict],
    divisa: str = "USDC",
    volumen_min_24h: float = 500_000.0,
    top_n: int = 10,
) -> List[FilaVolatilidadOKX]:
    """Filtra y ordena tickers spot de OKX por volatilidad intradía 24h con liquidez mínima."""
    divisa_up = divisa.strip().upper()
    sufijo = f"-{divisa_up}"
    filas: List[FilaVolatilidadOKX] = []

    for item in datos_crudos:
        inst_id = str(item.get("instId", ""))
        if not inst_id.endswith(sufijo):
            continue
        base = inst_id[: -len(sufijo)]
        # Excluir stablecoins contra stablecoins/fiat (no interesan para scalping volátil).
        if base in ("USDC", "USDT", "EUR", "EURC", "DAI", "FDUSD", "PYUSD", "USDG", "TUSD"):
            continue
        try:
            last = float(item.get("last") or 0.0)
            open24 = float(item.get("open24h") or 0.0)
            high24 = float(item.get("high24h") or 0.0)
            low24 = float(item.get("low24h") or 0.0)
            vol_ccy = float(item.get("volCcy24h") or 0.0)
        except (TypeError, ValueError):
            continue

        if last <= 0.0 or low24 <= 0.0 or open24 <= 0.0 or vol_ccy < volumen_min_24h:
            continue

        rango_pct = ((high24 - low24) / low24) * 100.0
        cambio_pct = ((last - open24) / open24) * 100.0
        filas.append(
            FilaVolatilidadOKX(
                par=f"{base}/{divisa_up}",
                precio_actual=last,
                rango_24h_pct=rango_pct,
                cambio_24h_pct=cambio_pct,
                volumen_24h_cotizada=vol_ccy,
            )
        )

    filas.sort(key=lambda f: f.rango_24h_pct, reverse=True)
    return filas[:top_n]


def escanear_volatilidad_okx(
    divisa: str = "USDC",
    volumen_min_24h: float = 500_000.0,
    top_n: int = 10,
    timeout_seg: int = 15,
) -> List[FilaVolatilidadOKX]:
    """Descarga los tickers spot públicos de OKX y devuelve el Top N por volatilidad 24h."""
    if requests is not None:
        resp = requests.get(URL_TICKERS_OKX, timeout=timeout_seg)
        resp.raise_for_status()
        payload = resp.json()
    else:
        req = urllib.request.Request(
            URL_TICKERS_OKX,
            headers={"User-Agent": "simulador-paper-trading/1.0"},
        )
        with urllib.request.urlopen(req, timeout=timeout_seg) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

    datos = payload.get("data", [])
    return analizar_tickers_okx(
        datos_crudos=datos,
        divisa=divisa,
        volumen_min_24h=volumen_min_24h,
        top_n=top_n,
    )


def imprimir_ranking_volatilidad(
    filas: List[FilaVolatilidadOKX], divisa: str
) -> None:
    if not filas:
        print(f"No se encontraron pares líquidos en OKX para {divisa}.")
        return

    cabeceras = [
        "#",
        "Par OKX",
        "Precio",
        "Amplitud 24h %",
        "Cambio 24h %",
        f"Volumen 24h ({divisa})",
    ]
    tabla = [
        [
            i + 1,
            f.par,
            f"{f.precio_actual:.6g}",
            f"{f.rango_24h_pct:.2f}%",
            f"{f.cambio_24h_pct:+.2f}%",
            f"{f.volumen_24h_cotizada:,.0f}",
        ]
        for i, f in enumerate(filas)
    ]

    print(f"\nTOP CRIPTOS MÁS VOLÁTILES Y LÍQUIDAS EN OKX ({divisa}) — ÚLTIMAS 24H")
    print("=" * 78)
    if tabulate is not None:
        print(tabulate(tabla, headers=cabeceras, tablefmt="github"))
    else:
        print(" | ".join(cabeceras))
        for fila in tabla:
            print(" | ".join(str(x) for x in fila))
    print("=" * 78 + "\n")
