"""Visualización en consola (tabla comparativa) y gráfico opcional con matplotlib."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from reportes.metricas import ResumenCartera
from simulador.modelos import SnapshotCartera

logger = logging.getLogger(__name__)

try:
    from tabulate import tabulate
except ImportError:  # Fallback simple si tabulate aún no está instalado.
    tabulate = None


def formatear_tabla_resumen(resumenes: List[ResumenCartera]) -> str:
    """Formatea la tabla comparativa de carteras para consola."""
    if not resumenes:
        return "(Sin datos para mostrar aún)"

    cabeceras = [
        "Estrategia",
        "Par",
        "Cartera",
        "Valor (€)",
        "Rentab. %",
        "Max DD %",
        "Ops",
        "Aciertos %",
        "Comis. (€)",
        "vs B&H (pp)",
    ]
    filas = [
        [
            r.estrategia,
            r.par,
            r.cartera,
            f"{r.valor_final_eur:.2f}",
            f"{r.rentabilidad_pct:+.2f}%",
            f"{r.caida_maxima_pct:.2f}%",
            r.num_operaciones,
            f"{r.porcentaje_aciertos:.1f}%",
            f"{r.comisiones_totales:.4f}",
            f"{r.vs_comprar_y_mantener_pct:+.2f}",
        ]
        for r in resumenes
    ]

    if tabulate is not None:
        return tabulate(filas, headers=cabeceras, tablefmt="github")

    lineas = [" | ".join(cabeceras)]
    lineas.append("-" * len(lineas[0]))
    for fila in filas:
        lineas.append(" | ".join(str(x) for x in fila))
    return "\n".join(lineas)


def formatear_diagnosticos(resumenes: List[ResumenCartera]) -> str:
    """Resume los contadores de diagnóstico por estrategia/par (evitando duplicar realista/sin_comision)."""
    vistos = set()
    filas = []
    for r in resumenes:
        if r.diag_cond_1_ok is None and r.diag_cond_2_ok is None and r.diag_cond_3_ok is None:
            continue
        clave = (r.estrategia, r.par)
        if clave in vistos:
            continue
        vistos.add(clave)
        filas.append(
            [
                r.estrategia,
                r.par,
                r.diag_cond_1_ok or 0,
                r.diag_cond_2_ok or 0,
                r.diag_cond_3_ok or 0,
                r.diag_cond_todas_ok or 0,
            ]
        )

    if not filas:
        return ""

    cabeceras = ["Estrategia", "Par", "Cond 1 OK", "Cond 2 OK", "Cond 3 OK", "Todas OK"]
    if tabulate is not None:
        return tabulate(filas, headers=cabeceras, tablefmt="github")
    lineas = [" | ".join(cabeceras)]
    lineas.append("-" * len(lineas[0]))
    for f in filas:
        lineas.append(" | ".join(str(x) for x in f))
    return "\n".join(lineas)


def imprimir_tabla_resumen(resumenes: List[ResumenCartera]) -> None:
    print("\n" + "=" * 102)
    print("RESUMEN COMPARATIVO DE CARTERAS (PAPER TRADING - DINERO FICTICIO)")
    print("=" * 102)
    print(formatear_tabla_resumen(resumenes))

    bloque_diag = formatear_diagnosticos(resumenes)
    if bloque_diag:
        print("\nDIAGNÓSTICO DE CONDICIONES POR ESTRATEGIA / PAR:")
        print(bloque_diag)

    print("=" * 102 + "\n")


def generar_grafico_evolucion(
    snapshots: List[SnapshotCartera],
    carpeta_destino: str,
    pares: List[str],
    nombre_archivo: str = "evolucion_carteras.png",
) -> Optional[Path]:
    """Genera un gráfico PNG con la evolución temporal de cada cartera por par.

    Usa backend no interactivo ('Agg') para no bloquear ejecuciones largas en modo live.
    Línea sólida = cartera realista; línea discontinua = sin comisión.
    """
    if not snapshots:
        return None

    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.dates as mdates
        import matplotlib.pyplot as plt
    except ImportError:
        logger.warning(
            "matplotlib no está instalado; se omite la generación del gráfico."
        )
        return None

    por_par: Dict[str, Dict[Tuple[str, str], List[Tuple[datetime, float]]]] = {
        par: {} for par in pares
    }
    for s in snapshots:
        if s.par not in por_par:
            por_par[s.par] = {}
        dt = datetime.fromtimestamp(s.timestamp_ms / 1000.0, tz=timezone.utc)
        por_par[s.par].setdefault((s.estrategia, s.cartera), []).append(
            (dt, s.valor_total)
        )

    pares_con_datos = [p for p, series in por_par.items() if series]
    if not pares_con_datos:
        return None

    fig, ejes = plt.subplots(
        nrows=len(pares_con_datos),
        ncols=1,
        figsize=(12, 4.5 * len(pares_con_datos)),
        squeeze=False,
    )

    colores_base = [
        "#1f77b4",
        "#ff7f0e",
        "#2ca02c",
        "#d62728",
        "#9467bd",
        "#8c564b",
        "#e377c2",
        "#7f7f7f",
        "#bcbd22",
        "#17becf",
    ]

    for idx, par in enumerate(pares_con_datos):
        ax = ejes[idx][0]
        series = por_par[par]
        estrategias_ordenadas = sorted({est for (est, _) in series.keys()})
        mapa_color = {
            est: colores_base[i % len(colores_base)]
            for i, est in enumerate(estrategias_ordenadas)
        }

        for est in estrategias_ordenadas:
            for modo, estilo, alpha in (
                ("realista", "-", 0.95),
                ("sin_comision", "--", 0.65),
            ):
                puntos = series.get((est, modo))
                if not puntos:
                    continue
                fechas = [p[0] for p in puntos]
                valores = [p[1] for p in puntos]
                ax.plot(
                    fechas,
                    valores,
                    linestyle=estilo,
                    alpha=alpha,
                    linewidth=1.6 if modo == "realista" else 1.2,
                    color=mapa_color[est],
                    label=f"{est} ({modo})",
                )

        ax.set_title(f"Evolución de carteras — {par} (UTC)")
        ax.set_ylabel("Valor total (€)")
        ax.grid(True, alpha=0.3)
        ax.legend(loc="best", fontsize=8, ncol=2)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d %H:%M"))

    fig.autofmt_xdate()
    fig.tight_layout()

    ruta_salida = Path(carpeta_destino) / nombre_archivo
    ruta_salida.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(ruta_salida, dpi=140)
    plt.close(fig)
    logger.info("Gráfico de evolución guardado en: %s", ruta_salida)
    return ruta_salida
