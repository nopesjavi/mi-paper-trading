"""Exportación de resultados a /exportaciones en formato compatible con Excel.

Archivos generados (codificación UTF-8 con BOM 'utf-8-sig', sin claves ni datos personales):
1. operaciones.csv
2. valor_cartera.csv
3. resumen.csv
4. config_usada.json
5. huecos_y_errores.csv
"""

from __future__ import annotations

import copy
import csv
import json
from pathlib import Path
from typing import Any, Dict, List

from reportes.metricas import ResumenCartera
from reportes.panel_html import generar_panel_html
from simulador.modelos import HuecoDatos, OperacionCerrada, SnapshotCartera

CLAVES_SENSIBLES = ("api_key", "apikey", "secret", "password", "token", "clave")


def _limpiar_config_sin_secretos(obj: Any) -> Any:
    """Elimina preventivamente cualquier campo que parezca una credencial."""
    if isinstance(obj, dict):
        limpio = {}
        for k, v in obj.items():
            if any(s in str(k).lower() for s in CLAVES_SENSIBLES):
                continue
            limpio[k] = _limpiar_config_sin_secretos(v)
        return limpio
    if isinstance(obj, list):
        return [_limpiar_config_sin_secretos(x) for x in obj]
    return obj


class ExportadorResultados:
    """Escribe todos los informes CSV y JSON en la carpeta configurada."""

    def __init__(self, carpeta_destino: str, separador_csv: str = ",") -> None:
        self.carpeta = Path(carpeta_destino)
        self.separador = separador_csv
        self.carpeta.mkdir(parents=True, exist_ok=True)

    def exportar_todo(
        self,
        operaciones: List[OperacionCerrada],
        snapshots: List[SnapshotCartera],
        resumenes: List[ResumenCartera],
        huecos: List[HuecoDatos],
        config: Dict[str, Any],
        decisiones: List[Dict[str, Any]] = None,
        posiciones_abiertas: List[Dict[str, Any]] = None,
    ) -> None:
        self.carpeta.mkdir(parents=True, exist_ok=True)
        self._exportar_operaciones(operaciones)
        self._exportar_valor_cartera(snapshots)
        self._exportar_resumen(resumenes)
        config_segura = self._exportar_config(config)
        self._exportar_huecos(huecos)
        generar_panel_html(
            carpeta_destino=self.carpeta,
            resumenes=resumenes,
            operaciones=operaciones,
            snapshots=snapshots,
            decisiones=decisiones or [],
            huecos=huecos,
            config_segura=config_segura,
            posiciones_abiertas=posiciones_abiertas or [],
        )

    def _exportar_operaciones(self, operaciones: List[OperacionCerrada]) -> None:
        ruta = self.carpeta / "operaciones.csv"
        cabecera = [
            "id",
            "estrategia",
            "par",
            "cartera",
            "fecha_entrada",
            "precio_entrada",
            "fecha_salida",
            "precio_salida",
            "motivo_salida",
            "cantidad",
            "comision_pagada",
            "resultado_eur",
            "resultado_pct",
            "duracion_minutos",
            "por_que_entrada",
            "por_que_salida",
        ]
        with ruta.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=self.separador)
            writer.writerow(cabecera)
            for op in operaciones:
                writer.writerow(
                    [
                        op.id,
                        op.estrategia,
                        op.par,
                        op.cartera,
                        op.fecha_entrada,
                        f"{op.precio_entrada:.6f}",
                        op.fecha_salida,
                        f"{op.precio_salida:.6f}",
                        op.motivo_salida,
                        f"{op.cantidad:.8f}",
                        f"{op.comision_pagada:.6f}",
                        f"{op.resultado_eur:.6f}",
                        f"{op.resultado_pct:.4f}",
                        f"{op.duracion_minutos:.2f}",
                        op.por_que_entrada,
                        op.por_que_salida,
                    ]
                )

    def _exportar_valor_cartera(self, snapshots: List[SnapshotCartera]) -> None:
        ruta = self.carpeta / "valor_cartera.csv"
        cabecera = [
            "fecha",
            "estrategia",
            "par",
            "cartera",
            "saldo_efectivo",
            "valor_total",
        ]
        with ruta.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=self.separador)
            writer.writerow(cabecera)
            for s in snapshots:
                writer.writerow(
                    [
                        s.fecha,
                        s.estrategia,
                        s.par,
                        s.cartera,
                        f"{s.saldo_efectivo:.6f}",
                        f"{s.valor_total:.6f}",
                    ]
                )

    def _exportar_resumen(self, resumenes: List[ResumenCartera]) -> None:
        ruta = self.carpeta / "resumen.csv"
        cabecera = [
            "estrategia",
            "par",
            "cartera",
            "rentabilidad_pct",
            "caida_maxima_pct",
            "num_operaciones",
            "porcentaje_aciertos",
            "beneficio_medio_eur",
            "perdida_media_eur",
            "comisiones_totales",
            "vs_comprar_y_mantener_pct",
            "diag_cond_1_ok",
            "diag_cond_2_ok",
            "diag_cond_3_ok",
            "diag_cond_todas_ok",
        ]
        with ruta.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=self.separador)
            writer.writerow(cabecera)
            for r in resumenes:
                writer.writerow(
                    [
                        r.estrategia,
                        r.par,
                        r.cartera,
                        f"{r.rentabilidad_pct:.4f}",
                        f"{r.caida_maxima_pct:.4f}",
                        r.num_operaciones,
                        f"{r.porcentaje_aciertos:.2f}",
                        f"{r.beneficio_medio_eur:.6f}",
                        f"{r.perdida_media_eur:.6f}",
                        f"{r.comisiones_totales:.6f}",
                        f"{r.vs_comprar_y_mantener_pct:.4f}",
                        "" if r.diag_cond_1_ok is None else r.diag_cond_1_ok,
                        "" if r.diag_cond_2_ok is None else r.diag_cond_2_ok,
                        "" if r.diag_cond_3_ok is None else r.diag_cond_3_ok,
                        "" if r.diag_cond_todas_ok is None else r.diag_cond_todas_ok,
                    ]
                )

    def _exportar_config(self, config: Dict[str, Any]) -> Dict[str, Any]:
        ruta = self.carpeta / "config_usada.json"
        segura = _limpiar_config_sin_secretos(copy.deepcopy(config))
        with ruta.open("w", encoding="utf-8") as f:
            json.dump(segura, f, indent=2, ensure_ascii=False)
        return segura

    def _exportar_huecos(self, huecos: List[HuecoDatos]) -> None:
        ruta = self.carpeta / "huecos_y_errores.csv"
        cabecera = [
            "fecha_utc",
            "tipo",
            "par",
            "inicio_hueco_utc",
            "fin_hueco_utc",
            "velas_perdidas",
            "detalle",
        ]
        with ruta.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=self.separador)
            writer.writerow(cabecera)
            for h in huecos:
                writer.writerow(
                    [
                        h.fecha_utc,
                        h.tipo,
                        h.par,
                        h.inicio_hueco_utc,
                        h.fin_hueco_utc,
                        h.velas_perdidas,
                        h.detalle,
                    ]
                )
