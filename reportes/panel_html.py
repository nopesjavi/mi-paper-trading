"""Panel HTML local ultra-claro + datos JSON en vivo (100 % offline, coste cero).

Diseñado para entenderse en segundos:
- Dos tarjetas grandes arriba: dinero total CON comisiones vs SIN comisiones
  (dinero inicial -> dinero actual -> ganancia/pérdida en € y %).
- Contadores claros: total operaciones, abiertas, cerradas, ganadas y perdidas.
- Lista visual de cada operación (abiertas primero, luego cerradas de más nueva a más vieja)
  con fechas legibles y dos cajas lado a lado:
    * COMPRA (cuándo, precio y POR QUÉ compró)
    * VENTA  (cuándo, precio, resultado y POR QUÉ vendió)
- Actualización automática en vivo cada 10 s leyendo /estado_live.json sin recargar la página.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from reportes.metricas import ResumenCartera
from simulador.modelos import HuecoDatos, OperacionCerrada, SnapshotCartera

COLORES_LINEAS = [
    "#2563eb",
    "#ea580c",
    "#16a34a",
    "#dc2626",
    "#9333ea",
    "#0891b2",
    "#ca8a04",
    "#db2777",
    "#4f46e5",
    "#64748b",
]


def _explicacion_entrada_respaldo(estrategia: str) -> str:
    """Genera una explicación clara para operaciones antiguas guardadas antes de la mejora."""
    mapa = {
        "ComprarYMantener": "Referencia Comprar y Mantener: compra inicial del 100 % para comparar contra el resto.",
        "Aleatoria": "Control aleatorio (semilla fija): compra al azar para medir si las demás estrategias superan a la suerte.",
        "VWAP_RSI_1m": "1m alcista: precio sobre EMA de tendencia, rebote en VWAP y cruce alcista de RSI.",
        "VWAP_RSI_1m_Rapido": "1m alcista rápido: precio sobre EMA, rebote en VWAP y cruce RSI(4) > 20.",
        "EMA_5_13_26_RSI_3m": "3m cruce alcista: EMA 5 cruzó por encima de EMA 13 y 26, precio sobre VWAP y RSI > 50.",
        "EMA_9_21_5m": "5m cruce alcista: EMA 9 cruzó por encima de EMA 21 con tendencia (medias no planas).",
        "Estructura_BOS_5m_1m": "Estrategia 4 pasos: ruptura real de 3 velas en 5m + impulso + retroceso a zona OB + vela limpia 1m.",
    }
    return mapa.get(estrategia, f"Señal de compra generada por {estrategia}.")


def _explicacion_salida_respaldo(motivo: str) -> str:
    mapa = {
        "objetivo": "Se vendió con beneficio al alcanzar el precio objetivo (Take Profit).",
        "stop": "Se vendió automáticamente al tocar el stop-loss para limitar la pérdida.",
        "cruce": "Se vendió porque la estrategia dio señal contraria de salida (cruce a la baja).",
        "tiempo": "Se vendió por tiempo máximo: pasó el límite de minutos sin tocar stop ni objetivo.",
        "cierre_final": "Cierre automático al finalizar la sesión o prueba.",
    }
    return mapa.get(motivo, f"Venta ejecutada por motivo: {motivo}.")


def construir_payload_live(
    resumenes: List[ResumenCartera],
    operaciones: List[OperacionCerrada],
    snapshots: List[SnapshotCartera],
    decisiones: List[Dict[str, Any]],
    huecos: List[HuecoDatos],
    config_segura: Dict[str, Any],
    posiciones_abiertas: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Construye el diccionario JSON completo que consume el panel web en vivo."""
    ahora_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    capital_inicial_por_cartera = float(
        config_segura.get("general", {}).get("capital_inicial_eur", 100.0)
    )
    exchange_nombre = str(config_segura.get("datos", {}).get("exchange", "OKX")).upper()

    carteras_data = [
        {
            "estrategia": r.estrategia,
            "par": r.par,
            "cartera": r.cartera,
            "capital_inicial": capital_inicial_por_cartera,
            "valor_final_eur": round(r.valor_final_eur, 4),
            "rentabilidad_pct": round(r.rentabilidad_pct, 3),
            "caida_maxima_pct": round(r.caida_maxima_pct, 3),
            "num_operaciones": r.num_operaciones,
            "porcentaje_aciertos": round(r.porcentaje_aciertos, 1),
            "comisiones_totales": round(r.comisiones_totales, 4),
            "vs_comprar_y_mantener_pct": round(r.vs_comprar_y_mantener_pct, 3),
            "diag_cond_1_ok": r.diag_cond_1_ok,
            "diag_cond_2_ok": r.diag_cond_2_ok,
            "diag_cond_3_ok": r.diag_cond_3_ok,
            "diag_cond_todas_ok": r.diag_cond_todas_ok,
        }
        for r in resumenes
    ]

    abiertas_data = []
    for p in posiciones_abiertas or []:
        abiertas_data.append(
            {
                "estrategia": p["estrategia"],
                "par": p["par"],
                "cartera": p["cartera"],
                "fecha_entrada": p["fecha_entrada"],
                "precio_entrada": p["precio_entrada"],
                "precio_actual": p["precio_actual"],
                "stop_loss": p.get("stop_loss"),
                "take_profit": p.get("take_profit"),
                "pnl_eur": round(float(p["pnl_eur"]), 4),
                "pnl_pct": round(float(p["pnl_pct"]), 3),
                "por_que_entrada": p.get("por_que_entrada")
                or _explicacion_entrada_respaldo(str(p["estrategia"])),
            }
        )

    ops_ordenadas = list(reversed(operaciones))
    ops_data = [
        {
            "id": o.id,
            "estrategia": o.estrategia,
            "par": o.par,
            "cartera": o.cartera,
            "fecha_entrada": o.fecha_entrada,
            "precio_entrada": o.precio_entrada,
            "fecha_salida": o.fecha_salida,
            "precio_salida": o.precio_salida,
            "motivo_salida": o.motivo_salida,
            "cantidad": round(o.cantidad, 6),
            "comision_pagada": round(o.comision_pagada, 4),
            "resultado_eur": round(o.resultado_eur, 4),
            "resultado_pct": round(o.resultado_pct, 3),
            "duracion_minutos": round(o.duracion_minutos, 1),
            "por_que_entrada": o.por_que_entrada
            or _explicacion_entrada_respaldo(o.estrategia),
            "por_que_salida": o.por_que_salida
            or _explicacion_salida_respaldo(o.motivo_salida),
        }
        for o in ops_ordenadas
    ]

    # Series comprimidas para gráficos SVG en cliente.
    series_por_par: Dict[str, Dict[str, List[List[float]]]] = {}
    agrupado: Dict[Tuple[str, str, str], List[Tuple[int, float]]] = {}
    for s in snapshots:
        agrupado.setdefault((s.par, s.estrategia, s.cartera), []).append(
            (s.timestamp_ms, s.valor_total)
        )
    for (par, est, car), pts in agrupado.items():
        paso = max(1, len(pts) // 240)
        muestra = pts[::paso]
        if muestra[-1] != pts[-1]:
            muestra.append(pts[-1])
        series_por_par.setdefault(par, {})[f"{est}|{car}"] = [
            [ts, round(val, 4)] for ts, val in muestra
        ]

    huecos_data = [
        {
            "fecha_utc": h.fecha_utc,
            "tipo": h.tipo,
            "par": h.par,
            "inicio_hueco_utc": h.inicio_hueco_utc,
            "fin_hueco_utc": h.fin_hueco_utc,
            "velas_perdidas": h.velas_perdidas,
            "detalle": h.detalle,
        }
        for h in huecos[-100:]
    ]

    return {
        "actualizado_utc": ahora_utc,
        "exchange": exchange_nombre,
        "capital_inicial_por_cartera": capital_inicial_por_cartera,
        "carteras": carteras_data,
        "posiciones_abiertas": abiertas_data,
        "operaciones": ops_data,
        "decisiones": decisiones[:300],
        "huecos": huecos_data,
        "series": series_por_par,
        "config": config_segura,
    }


def generar_panel_html(
    carpeta_destino: Path,
    resumenes: List[ResumenCartera],
    operaciones: List[OperacionCerrada],
    snapshots: List[SnapshotCartera],
    decisiones: List[Dict[str, Any]],
    huecos: List[HuecoDatos],
    config_segura: Dict[str, Any],
    posiciones_abiertas: Optional[List[Dict[str, Any]]] = None,
) -> Path:
    """Escribe estado_live.json y panel_resultados.html (con datos iniciales embebidos + live polling)."""
    payload = construir_payload_live(
        resumenes=resumenes,
        operaciones=operaciones,
        snapshots=snapshots,
        decisiones=decisiones,
        huecos=huecos,
        config_segura=config_segura,
        posiciones_abiertas=posiciones_abiertas,
    )

    ruta_json = carpeta_destino / "estado_live.json"
    ruta_json.write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )

    payload_embebido = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    pagina = f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Mi Simulador de Trading — Panel en Vivo</title>
<style>
  :root {{
    --bg: #f1f5f9; --card: #ffffff; --text: #0f172a; --muted: #64748b;
    --border: #e2e8f0; --green: #16a34a; --green-bg: #dcfce7; --green-text: #166534;
    --red: #dc2626; --red-bg: #fee2e2; --red-text: #991b1b;
    --blue: #2563eb; --blue-bg: #dbeafe; --blue-text: #1e40af;
    --amber-bg: #fef3c7; --amber-text: #92400e;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg); color: var(--text); line-height: 1.5;
  }}
  header {{
    background: #0f172a; color: #f8fafc; padding: 16px 24px;
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;
    position: sticky; top: 0; z-index: 20; box-shadow: 0 2px 10px rgba(0,0,0,0.12);
  }}
  .titulo-bloque h1 {{ margin: 0; font-size: 19px; display: flex; align-items: center; gap: 10px; }}
  .titulo-bloque p {{ margin: 3px 0 0; font-size: 12px; color: #94a3b8; }}
  .live-pill {{
    display: inline-flex; align-items: center; gap: 6px;
    background: rgba(22,163,74,0.2); color: #86efac; border: 1px solid rgba(134,239,172,0.35);
    padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 700;
  }}
  .dot {{
    width: 8px; height: 8px; border-radius: 50%; background: #4ade80;
    animation: pulso 1.6s infinite;
  }}
  @keyframes pulso {{
    0%, 100% {{ opacity: 1; transform: scale(1); }}
    50% {{ opacity: 0.4; transform: scale(0.8); }}
  }}
  .acciones-top {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
  .btn {{
    background: var(--blue); color: #fff; border: none; border-radius: 8px;
    padding: 8px 14px; font-size: 13px; font-weight: 600; cursor: pointer;
  }}
  .btn:hover {{ background: #1d4ed8; }}
  main {{ max-width: 1280px; margin: 20px auto; padding: 0 18px 60px; }}

  /* Barra de filtros principales arriba (afecta a TODO: dinero total + operaciones) */
  .barra-filtros {{
    background: var(--card); border: 1px solid var(--border); border-radius: 12px;
    padding: 14px 18px; margin-bottom: 18px;
    display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between;
  }}
  .grupo-filtros {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }}
  .barra-filtros label {{ font-size: 12px; font-weight: 700; color: var(--muted); text-transform: uppercase; }}
  .barra-filtros select, .barra-filtros input {{
    padding: 8px 12px; border: 1px solid #cbd5e1; border-radius: 8px; font-size: 14px; background: #fff;
  }}

  /* 2 Tarjetas GIGANTES de Dinero Total: Con Comisiones vs Sin Comisiones */
  .dinero-grid {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
    gap: 16px; margin-bottom: 16px;
  }}
  .dinero-card {{
    background: var(--card); border: 1px solid var(--border); border-radius: 14px;
    padding: 20px 22px; box-shadow: 0 1px 3px rgba(0,0,0,0.04);
  }}
  .dinero-card.realista {{ border-top: 5px solid var(--blue); }}
  .dinero-card.sin-com {{ border-top: 5px solid #64748b; }}
  .dinero-etiqueta {{ font-size: 13px; font-weight: 700; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }}
  .dinero-cifra {{ font-size: 34px; font-weight: 800; margin: 8px 0 4px; font-variant-numeric: tabular-nums; }}
  .dinero-sub {{ font-size: 14px; color: var(--muted); display: flex; flex-wrap: wrap; gap: 14px; align-items: center; }}
  .pill-diff {{ padding: 3px 10px; border-radius: 999px; font-weight: 700; font-size: 14px; }}
  .pill-pos {{ background: var(--green-bg); color: var(--green-text); }}
  .pill-neg {{ background: var(--red-bg); color: var(--red-text); }}

  /* 4 Contadores simples */
  .contadores-grid {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    gap: 12px; margin-bottom: 22px;
  }}
  .contador-box {{
    background: var(--card); border: 1px solid var(--border); border-radius: 12px;
    padding: 14px 16px; text-align: center;
  }}
  .contador-num {{ font-size: 28px; font-weight: 800; font-variant-numeric: tabular-nums; }}
  .contador-lbl {{ font-size: 13px; color: var(--muted); margin-top: 2px; font-weight: 600; }}

  /* Secciones */
  .seccion {{
    background: var(--card); border: 1px solid var(--border); border-radius: 14px;
    padding: 20px; margin-bottom: 20px;
  }}
  .seccion h2 {{ margin: 0 0 6px; font-size: 18px; }}
  .seccion .ayuda {{ margin: 0 0 16px; font-size: 13px; color: var(--muted); }}

  /* Tarjetas de cada operación (estilo súper visual) */
  .lista-tarjetas {{ display: flex; flex-direction: column; gap: 14px; }}
  .op-card {{
    border: 1px solid var(--border); border-radius: 12px; padding: 16px;
    background: #fcfdff;
  }}
  .op-card.ganada {{ border-left: 5px solid var(--green); }}
  .op-card.perdida {{ border-left: 5px solid var(--red); }}
  .op-card.abierta {{ border-left: 5px solid var(--blue); background: #f8fbff; }}

  .op-top {{
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap;
    gap: 10px; margin-bottom: 12px; padding-bottom: 10px; border-bottom: 1px dashed var(--border);
  }}
  .op-identidad {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
  .moneda-tag {{ font-size: 16px; font-weight: 800; }}
  .badge {{
    padding: 3px 9px; border-radius: 999px; font-size: 12px; font-weight: 700; display: inline-block;
  }}
  .badge-est {{ background: #e2e8f0; color: #1e293b; }}
  .badge-realista {{ background: var(--blue-bg); color: var(--blue-text); }}
  .badge-sin_comision {{ background: #f1f5f9; color: #475569; }}
  .badge-abierta {{ background: var(--blue); color: #fff; }}
  .op-resultado {{ font-size: 20px; font-weight: 800; font-variant-numeric: tabular-nums; text-align: right; }}
  .txt-pos {{ color: var(--green); }}
  .txt-neg {{ color: var(--red); }}

  /* Dos columnas lado a lado: COMPRA vs VENTA */
  .compra-venta-grid {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
    gap: 12px;
  }}
  .lado-box {{
    border-radius: 10px; padding: 12px 14px; border: 1px solid var(--border); background: #fff;
  }}
  .lado-compra {{ background: #f0fdf4; border-color: #bbf7d0; }}
  .lado-venta-gan {{ background: #f0fdf4; border-color: #86efac; }}
  .lado-venta-per {{ background: #fef2f2; border-color: #fecaca; }}
  .lado-abierta {{ background: #eff6ff; border-color: #bfdbfe; }}
  .lado-titulo {{
    font-size: 13px; font-weight: 800; margin-bottom: 6px;
    display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap;
  }}
  .lado-precio {{ font-size: 14px; font-weight: 700; margin-bottom: 6px; font-variant-numeric: tabular-nums; }}
  .lado-porque {{ font-size: 13.5px; color: #1e293b; margin: 0; }}
  .lado-extra {{ font-size: 12px; color: var(--muted); margin-top: 6px; }}

  /* Calendario mensual interactivo de operaciones */
  .cal-wrap {{
    border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px;
    background: #f8fafc; margin-bottom: 16px;
  }}
  .cal-header {{
    display: flex; justify-content: space-between; align-items: center;
    flex-wrap: wrap; gap: 10px; margin-bottom: 12px;
  }}
  .cal-nav {{ display: flex; align-items: center; gap: 8px; }}
  .cal-mes-titulo {{ font-size: 16px; font-weight: 800; text-transform: capitalize; min-width: 140px; text-align: center; }}
  .btn-sec {{
    background: #fff; color: var(--text); border: 1px solid #cbd5e1; border-radius: 8px;
    padding: 6px 11px; font-size: 13px; font-weight: 600; cursor: pointer;
  }}
  .btn-sec:hover {{ background: #f1f5f9; }}
  .btn-sec.activo {{ background: var(--blue); color: #fff; border-color: var(--blue); }}
  .cal-grid {{
    display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 6px;
  }}
  .cal-dow {{
    text-align: center; font-size: 11px; font-weight: 700; color: var(--muted);
    text-transform: uppercase; padding: 4px 0;
  }}
  .cal-celda {{
    min-height: 70px; border-radius: 10px; padding: 7px 8px; border: 1px solid var(--border);
    background: #fff; display: flex; flex-direction: column; justify-content: space-between;
    transition: transform 0.08s ease, box-shadow 0.08s ease;
  }}
  .cal-celda.vacia {{ background: transparent; border-color: transparent; min-height: 0; }}
  .cal-celda.con-ops {{ cursor: pointer; }}
  .cal-celda.con-ops:hover {{ transform: translateY(-1px); box-shadow: 0 2px 6px rgba(15,23,42,0.08); }}
  .cal-celda.dia-pos {{ background: #f0fdf4; border-color: #86efac; }}
  .cal-celda.dia-neg {{ background: #fef2f2; border-color: #fca5a5; }}
  .cal-celda.seleccionado {{ border: 2px solid var(--blue); box-shadow: 0 0 0 3px rgba(37,99,235,0.18); }}
  .cal-num {{ font-size: 12px; font-weight: 700; color: #475569; }}
  .cal-pnl {{ font-size: 13px; font-weight: 800; font-variant-numeric: tabular-nums; margin-top: 2px; }}
  .cal-ops {{ font-size: 11px; color: var(--muted); font-weight: 600; }}
  .banner-dia {{
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
    background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 10px;
    padding: 10px 14px; margin-bottom: 14px; font-size: 13.5px;
  }}

  /* Tablas secundarias plegables */
  .tabla-wrap {{ overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; }}
  th {{ background: #f8fafc; color: #334155; font-weight: 700; white-space: nowrap; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  .vacio {{ color: var(--muted); font-style: italic; text-align: center; padding: 18px; }}
  .svg-chart {{ width: 100%; height: auto; border: 1px solid var(--border); border-radius: 10px; background: #fff; }}
  .leyenda {{ display: flex; flex-wrap: wrap; gap: 10px; margin: 8px 0 18px; font-size: 12px; color: var(--muted); }}
  .leyenda-item {{ display: inline-flex; align-items: center; gap: 5px; }}
  .swatch {{ width: 12px; height: 4px; border-radius: 2px; display: inline-block; }}
  details summary {{ cursor: pointer; font-weight: 700; color: var(--blue); font-size: 15px; padding: 4px 0; }}
  pre {{ background: #0f172a; color: #e2e8f0; padding: 14px; border-radius: 8px; overflow-x: auto; font-size: 12px; }}
</style>
</head>
<body>
<header>
  <div class="titulo-bloque">
    <h1>
      Mi Simulador de Trading
      <span class="live-pill" id="estado-live-pill"><span class="dot"></span> EN VIVO</span>
    </h1>
    <p id="subtitulo-live">Cargando datos en directo...</p>
  </div>
  <div class="acciones-top">
    <button class="btn" id="btn-refrescar">Actualizar ahora</button>
  </div>
</header>

<main>
  <!-- Filtros principales: al cambiarlos se recalcula el dinero total y las operaciones -->
  <div class="barra-filtros">
    <div class="grupo-filtros">
      <label for="f-est">Estrategia:</label>
      <select id="f-est"><option value="">Todas las estrategias</option></select>

      <label for="f-par">Moneda:</label>
      <select id="f-par"><option value="">Todas las monedas</option></select>

      <label for="f-car">Ver operaciones:</label>
      <select id="f-car">
        <option value="realista" selected>Con comisiones (realista)</option>
        <option value="sin_comision">Sin comisiones</option>
        <option value="">Ambas juntas</option>
      </select>
    </div>
    <div class="grupo-filtros">
      <input type="search" id="f-buscar" placeholder="Buscar motivo (ej. BOS, stop, objetivo...)" />
    </div>
  </div>

  <!-- BLOQUE 1: ¿CUÁNTO DINERO TENEMOS EN TOTAL? (Con comisiones vs Sin comisiones) -->
  <div class="dinero-grid">
    <div class="dinero-card realista">
      <div class="dinero-etiqueta">💶 Dinero total CON comisiones (Realista)</div>
      <div class="dinero-cifra" id="dinero-real-actual">—</div>
      <div class="dinero-sub">
        <span>Empezaste con: <strong id="dinero-real-inicio">—</strong></span>
        <span class="pill-diff" id="dinero-real-diff">—</span>
      </div>
      <div class="dinero-sub" style="margin-top:8px; font-size:13px;">
        <span>Pagado en comisiones: <strong id="dinero-real-comisiones">—</strong></span>
      </div>
    </div>

    <div class="dinero-card sin-com">
      <div class="dinero-etiqueta">🧪 Dinero total SIN comisiones (Solo la estrategia)</div>
      <div class="dinero-cifra" id="dinero-cero-actual">—</div>
      <div class="dinero-sub">
        <span>Empezaste con: <strong id="dinero-cero-inicio">—</strong></span>
        <span class="pill-diff" id="dinero-cero-diff">—</span>
      </div>
      <div class="dinero-sub" style="margin-top:8px; font-size:13px;">
        <span>Sirve para ver si la estrategia gana dinero antes de costes.</span>
      </div>
    </div>
  </div>

  <!-- BLOQUE 2: CONTADORES FÁCILES DE LEER -->
  <div class="contadores-grid">
    <div class="contador-box">
      <div class="contador-num" id="cnt-total">0</div>
      <div class="contador-lbl">Operaciones totales</div>
    </div>
    <div class="contador-box">
      <div class="contador-num" style="color:var(--blue);" id="cnt-abiertas">0</div>
      <div class="contador-lbl">Abiertas ahora</div>
    </div>
    <div class="contador-box">
      <div class="contador-num" id="cnt-cerradas">0</div>
      <div class="contador-lbl">Cerradas</div>
    </div>
    <div class="contador-box">
      <div class="contador-num">
        <span class="txt-pos" id="cnt-ganadas">0</span> / <span class="txt-neg" id="cnt-perdidas">0</span>
      </div>
      <div class="contador-lbl">Ganadas / Perdidas</div>
    </div>
  </div>

  <!-- BLOQUE 3: OPERACIONES ABIERTAS AHORA MISMO -->
  <section class="seccion" id="sec-abiertas" style="display:none;">
    <h2>🟢 Operaciones ABIERTAS ahora mismo (<span id="titulo-abiertas">0</span>)</h2>
    <p class="ayuda">Son compras activas en este instante que todavía no se han vendido.</p>
    <div class="lista-tarjetas" id="lista-abiertas"></div>
  </section>

  <!-- BLOQUE 4: CALENDARIO + OPERACIONES CERRADAS CON COMPRA Y VENTA EXPLICADAS -->
  <section class="seccion">
    <h2>📅 Calendario e Historial de operaciones (<span id="titulo-cerradas">0</span>)</h2>
    <p class="ayuda">Pulsa cualquier día con color en el calendario para ver solo las operaciones de ese día (verde = día en positivo, rojo = día en negativo), o pulsa «Ver todos los días» para ver la lista completa.</p>

    <div class="cal-wrap">
      <div class="cal-header">
        <div class="cal-nav">
          <button class="btn-sec" id="cal-prev">‹ Mes anterior</button>
          <span class="cal-mes-titulo" id="cal-mes-titulo">—</span>
          <button class="btn-sec" id="cal-next">Mes siguiente ›</button>
        </div>
        <div class="cal-nav">
          <button class="btn-sec" id="cal-ultimo">Ir al último día</button>
          <button class="btn-sec" id="cal-todos">Ver todos los días</button>
        </div>
      </div>
      <div class="cal-grid" id="cal-grid"></div>
    </div>

    <div class="banner-dia" id="banner-dia" style="display:none;"></div>
    <div class="lista-tarjetas" id="lista-cerradas"></div>
  </section>

  <!-- BLOQUE 5: RESUMEN POR ESTRATEGIA -->
  <section class="seccion">
    <h2>🏆 Comparativa rápida: qué estrategia va mejor</h2>
    <p class="ayuda">Cada cartera empieza con <strong id="lbl-cap-ini">100 €</strong> ficticios. «vs Comprar y mantener» te dice si la estrategia supera a simplemente comprar al principio y no tocar nada.</p>
    <div class="tabla-wrap">
      <table>
        <thead>
          <tr>
            <th>Estrategia</th><th>Moneda</th><th>Tipo</th>
            <th class="num">Dinero ahora</th><th class="num">Ganancia / Pérdida</th>
            <th class="num">Ops</th><th class="num">Aciertos</th>
            <th class="num">Comisiones</th><th class="num">vs Comprar y mantener</th>
          </tr>
        </thead>
        <tbody id="tbody-resumen"></tbody>
      </table>
    </div>
  </section>

  <!-- BLOQUE 6: GRÁFICOS + DETALLES TÉCNICOS (PLEGABLE PARA NO SATURAR) -->
  <section class="seccion">
    <details open>
      <summary>📈 Ver gráficos de evolución del dinero</summary>
      <div id="contenedor-graficos" style="margin-top:14px;"></div>
    </details>
  </section>

  <section class="seccion">
    <details>
      <summary>🛠️ Detalles técnicos (registro de decisiones, huecos de red y configuración)</summary>
      <h3 style="margin-top:14px;">Registro de decisiones</h3>
      <div class="tabla-wrap">
        <table>
          <thead>
            <tr><th>Cuándo</th><th>Estrategia</th><th>Moneda</th><th>Tipo</th><th>Acción</th><th>Estado</th><th>Motivo</th></tr>
          </thead>
          <tbody id="tbody-dec"></tbody>
        </table>
      </div>
      <h3 style="margin-top:18px;">Huecos o errores de red</h3>
      <div class="tabla-wrap">
        <table>
          <thead>
            <tr><th>Cuándo</th><th>Tipo</th><th>Moneda</th><th>Velas perdidas</th><th>Detalle</th></tr>
          </thead>
          <tbody id="tbody-huecos"></tbody>
        </table>
      </div>
      <h3 style="margin-top:18px;">Configuración exacta (config_usada.json)</h3>
      <pre id="pre-config"></pre>
    </details>
  </section>
</main>

<script>
let DATOS = {payload_embebido};
const COLORES = {json.dumps(COLORES_LINEAS)};
let filtrosInicializados = false;
let calAnio = null;
let calMes = null;          // 0..11
let diaSeleccionado = null; // "YYYY-MM-DD" en hora local o null = todos los días
let calInicializado = false;

function claveDiaLocal(iso) {{
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${{y}}-${{m}}-${{day}}`;
}}

function fmtDiaLargo(clave) {{
  if (!clave) return '';
  const [y, m, d] = clave.split('-').map(Number);
  const dt = new Date(y, m - 1, d);
  return dt.toLocaleDateString('es-ES', {{
    weekday: 'long', day: 'numeric', month: 'long', year: 'numeric'
  }});
}}

function esc(txt) {{
  return String(txt ?? '').replace(/[&<>"']/g, m => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[m]));
}}

function fmtEur(n, conSigno = false) {{
  const num = Number(n) || 0;
  const signo = conSigno && num > 0 ? '+' : '';
  return signo + num.toFixed(2).replace('.', ',') + ' €';
}}

function fmtPrecio(n) {{
  const num = Number(n);
  if (!Number.isFinite(num)) return '—';
  if (Math.abs(num) < 0.01) return num.toFixed(6);
  if (Math.abs(num) < 10) return num.toFixed(4);
  return num.toFixed(2);
}}

function fmtFechaHumana(iso) {{
  if (!iso) return '—';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return d.toLocaleString('es-ES', {{
    day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit'
  }});
}}

function poblarFiltrosUnaVez() {{
  const selEst = document.getElementById('f-est');
  const selPar = document.getElementById('f-par');
  const prevEst = selEst.value;
  const prevPar = selPar.value;

  const ests = [...new Set(DATOS.carteras.map(c => c.estrategia))].sort();
  const pars = [...new Set(DATOS.carteras.map(c => c.par))].sort();

  selEst.innerHTML = '<option value="">Todas las estrategias</option>' +
    ests.map(e => `<option value="${{esc(e)}}">${{esc(e)}}</option>`).join('');
  selPar.innerHTML = '<option value="">Todas las monedas</option>' +
    pars.map(p => `<option value="${{esc(p)}}">${{esc(p)}}</option>`).join('');

  selEst.value = prevEst;
  selPar.value = prevPar;
  filtrosInicializados = true;
}}

function dibujarGraficos() {{
  const cont = document.getElementById('contenedor-graficos');
  const filtroEst = document.getElementById('f-est').value;
  const filtroPar = document.getElementById('f-par').value;
  const pares = Object.keys(DATOS.series || {{}}).sort().filter(p => !filtroPar || p === filtroPar);

  if (!pares.length) {{
    cont.innerHTML = '<p class="vacio">Todavía no hay suficientes velas para dibujar gráficos.</p>';
    return;
  }}

  cont.innerHTML = pares.map(par => {{
    const seriesPar = DATOS.series[par] || {{}};
    const claves = Object.keys(seriesPar).filter(k => !filtroEst || k.startsWith(filtroEst + '|'));
    if (!claves.length) return '';

    const todosTs = [];
    const todosVal = [];
    claves.forEach(k => seriesPar[k].forEach(([t, v]) => {{ todosTs.push(t); todosVal.push(v); }}));
    if (!todosTs.length) return '';

    let minT = Math.min(...todosTs), maxT = Math.max(...todosTs);
    if (maxT === minT) maxT = minT + 60000;
    let minV = Math.min(...todosVal), maxV = Math.max(...todosVal);
    const margen = Math.max(0.5, (maxV - minV) * 0.12);
    minV -= margen; maxV += margen;

    const W = 940, H = 260, pL = 64, pR = 20, pT = 18, pB = 30;
    const sx = t => pL + ((t - minT) / (maxT - minT)) * (W - pL - pR);
    const sy = v => pT + (H - pT - pB) - ((v - minV) / (maxV - minV)) * (H - pT - pB);

    let grid = '';
    for (let i = 0; i <= 4; i++) {{
      const v = minV + (i / 4) * (maxV - minV);
      const y = sy(v);
      grid += `<line x1="${{pL}}" y1="${{y.toFixed(1)}}" x2="${{W - pR}}" y2="${{y.toFixed(1)}}" stroke="#e2e8f0" />`;
      grid += `<text x="${{pL - 8}}" y="${{(y + 4).toFixed(1)}}" text-anchor="end" font-size="11" fill="#64748b">${{v.toFixed(1)}} €</text>`;
    }}
    grid += `<text x="${{pL}}" y="${{H - 6}}" font-size="11" fill="#64748b">${{fmtFechaHumana(new Date(minT).toISOString())}}</text>`;
    grid += `<text x="${{W - pR}}" y="${{H - 6}}" text-anchor="end" font-size="11" fill="#64748b">${{fmtFechaHumana(new Date(maxT).toISOString())}}</text>`;

    const estUnicas = [...new Set(claves.map(k => k.split('|')[0]))].sort();
    const colorDe = Object.fromEntries(estUnicas.map((e, i) => [e, COLORES[i % COLORES.length]]));

    let lineas = '', leyenda = '';
    claves.sort().forEach(k => {{
      const [est, modo] = k.split('|');
      const col = colorDe[est];
      const pts = seriesPar[k].map(([t, v]) => `${{sx(t).toFixed(1)}},${{sy(v).toFixed(1)}}`).join(' ');
      const dash = modo === 'sin_comision' ? 'stroke-dasharray="5,4"' : '';
      const op = modo === 'realista' ? '0.95' : '0.55';
      const sw = modo === 'realista' ? '2.2' : '1.4';
      lineas += `<polyline fill="none" stroke="${{col}}" stroke-width="${{sw}}" opacity="${{op}}" ${{dash}} points="${{pts}}" />`;
      leyenda += `<span class="leyenda-item"><span class="swatch" style="background:${{col}};opacity:${{op}};"></span>${{esc(est)}} (${{modo === 'realista' ? 'con comisiones' : 'sin comisiones'}})</span>`;
    }});

    return `<div><h3 style="margin:6px 0 8px;">${{esc(par)}}</h3><svg class="svg-chart" viewBox="0 0 ${{W}} ${{H}}">${{grid}}${{lineas}}</svg><div class="leyenda">${{leyenda}}</div></div>`;
  }}).join('');
}}

function renderizarTodo() {{
  poblarFiltrosUnaVez();

  const est = document.getElementById('f-est').value;
  const par = document.getElementById('f-par').value;
  const car = document.getElementById('f-car').value;
  const q = document.getElementById('f-buscar').value.trim().toLowerCase();

  document.getElementById('subtitulo-live').textContent =
    `Exchange: ${{DATOS.exchange}} · Dinero 100 % ficticio · Última actualización: ${{fmtFechaHumana(DATOS.actualizado_utc)}} · Se actualiza automáticamente cada hora`;
  document.getElementById('lbl-cap-ini').textContent = fmtEur(DATOS.capital_inicial_por_cartera);

  // 1. Dinero total CON comisiones vs SIN comisiones (según filtro de estrategia y moneda)
  const carterasBase = DATOS.carteras.filter(c => (!est || c.estrategia === est) && (!par || c.par === par));
  const realistas = carterasBase.filter(c => c.cartera === 'realista');
  const sinCom = carterasBase.filter(c => c.cartera === 'sin_comision');

  const iniReal = realistas.reduce((a, c) => a + c.capital_inicial, 0);
  const actReal = realistas.reduce((a, c) => a + c.valor_final_eur, 0);
  const diffReal = actReal - iniReal;
  const pctReal = iniReal > 0 ? (diffReal / iniReal) * 100 : 0;
  const comReal = realistas.reduce((a, c) => a + c.comisiones_totales, 0);

  const iniCero = sinCom.reduce((a, c) => a + c.capital_inicial, 0);
  const actCero = sinCom.reduce((a, c) => a + c.valor_final_eur, 0);
  const diffCero = actCero - iniCero;
  const pctCero = iniCero > 0 ? (diffCero / iniCero) * 100 : 0;

  document.getElementById('dinero-real-inicio').textContent = fmtEur(iniReal);
  document.getElementById('dinero-real-actual').textContent = fmtEur(actReal);
  document.getElementById('dinero-real-actual').className = 'dinero-cifra ' + (diffReal >= 0 ? 'txt-pos' : 'txt-neg');
  const elDiffReal = document.getElementById('dinero-real-diff');
  elDiffReal.textContent = `${{fmtEur(diffReal, true)}} (${{pctReal >= 0 ? '+' : ''}}${{pctReal.toFixed(2)}}%)`;
  elDiffReal.className = 'pill-diff ' + (diffReal >= 0 ? 'pill-pos' : 'pill-neg');
  document.getElementById('dinero-real-comisiones').textContent = fmtEur(comReal);

  document.getElementById('dinero-cero-inicio').textContent = fmtEur(iniCero);
  document.getElementById('dinero-cero-actual').textContent = fmtEur(actCero);
  document.getElementById('dinero-cero-actual').className = 'dinero-cifra ' + (diffCero >= 0 ? 'txt-pos' : 'txt-neg');
  const elDiffCero = document.getElementById('dinero-cero-diff');
  elDiffCero.textContent = `${{fmtEur(diffCero, true)}} (${{pctCero >= 0 ? '+' : ''}}${{pctCero.toFixed(2)}}%)`;
  elDiffCero.className = 'pill-diff ' + (diffCero >= 0 ? 'pill-pos' : 'pill-neg');

  // 2. Filtrar operaciones abiertas y cerradas
  const abiertas = (DATOS.posiciones_abiertas || []).filter(p =>
    (!est || p.estrategia === est) &&
    (!par || p.par === par) &&
    (!car || p.cartera === car) &&
    (!q || (p.por_que_entrada + ' ' + p.estrategia + ' ' + p.par).toLowerCase().includes(q))
  );

  const cerradas = (DATOS.operaciones || []).filter(o =>
    (!est || o.estrategia === est) &&
    (!par || o.par === par) &&
    (!car || o.cartera === car) &&
    (!q || (o.por_que_entrada + ' ' + o.por_que_salida + ' ' + o.estrategia + ' ' + o.par + ' ' + o.motivo_salida).toLowerCase().includes(q))
  );

  const ganadas = cerradas.filter(o => o.resultado_eur > 0).length;
  const perdidas = cerradas.filter(o => o.resultado_eur <= 0).length;

  document.getElementById('cnt-total').textContent = abiertas.length + cerradas.length;
  document.getElementById('cnt-abiertas').textContent = abiertas.length;
  document.getElementById('cnt-cerradas').textContent = cerradas.length;
  document.getElementById('cnt-ganadas').textContent = ganadas;
  document.getElementById('cnt-perdidas').textContent = perdidas;

  // 3. Renderizar ABIERTAS
  const secAb = document.getElementById('sec-abiertas');
  document.getElementById('titulo-abiertas').textContent = abiertas.length;
  if (abiertas.length) {{
    secAb.style.display = 'block';
    document.getElementById('lista-abiertas').innerHTML = abiertas.map(p => {{
      const cls = p.pnl_eur >= 0 ? 'txt-pos' : 'txt-neg';
      const signo = p.pnl_eur >= 0 ? '+' : '';
      return `<div class="op-card abierta">
        <div class="op-top">
          <div class="op-identidad">
            <span class="badge badge-abierta">ABIERTA</span>
            <span class="moneda-tag">${{esc(p.par)}}</span>
            <span class="badge badge-est">${{esc(p.estrategia)}}</span>
            <span class="badge badge-${{esc(p.cartera)}}">${{p.cartera === 'realista' ? 'Con comisiones' : 'Sin comisiones'}}</span>
          </div>
          <div class="op-resultado ${{cls}}">
            ${{fmtEur(p.pnl_eur, true)}} (${{signo}}${{p.pnl_pct.toFixed(2)}}%)
          </div>
        </div>
        <div class="compra-venta-grid">
          <div class="lado-box lado-compra">
            <div class="lado-titulo"><span>🟢 COMPRA</span><span>${{fmtFechaHumana(p.fecha_entrada)}}</span></div>
            <div class="lado-precio">Precio de compra: ${{fmtPrecio(p.precio_entrada)}}</div>
            <p class="lado-porque"><strong>Por qué compró:</strong> ${{esc(p.por_que_entrada)}}</p>
          </div>
          <div class="lado-box lado-abierta">
            <div class="lado-titulo"><span>⏳ EN CURSO (todavía no vendida)</span><span>Ahora: ${{fmtPrecio(p.precio_actual)}}</span></div>
            <div class="lado-precio">Stop-Loss: ${{p.stop_loss ? fmtPrecio(p.stop_loss) : 'Sin SL'}} · Objetivo: ${{p.take_profit ? fmtPrecio(p.take_profit) : '—'}}</div>
            <p class="lado-porque">Se cerrará automáticamente cuando toque su objetivo, su stop-loss o la señal de salida.</p>
          </div>
        </div>
      </div>`;
    }}).join('');
  }} else {{
    secAb.style.display = 'none';
  }}

  // 4. Calendario mensual + operaciones cerradas del día seleccionado (o todos los días)
  const resumenPorDia = {{}};
  cerradas.forEach(o => {{
    const k = claveDiaLocal(o.fecha_salida);
    if (!k) return;
    if (!resumenPorDia[k]) resumenPorDia[k] = {{ ops: 0, gan: 0, per: 0, pnl: 0 }};
    resumenPorDia[k].ops += 1;
    resumenPorDia[k].pnl += Number(o.resultado_eur) || 0;
    if (o.resultado_eur > 0) resumenPorDia[k].gan += 1;
    else resumenPorDia[k].per += 1;
  }});

  const diasConOps = Object.keys(resumenPorDia).sort();
  const ultimoDia = diasConOps.length ? diasConOps[diasConOps.length - 1] : null;

  if (!calInicializado) {{
    if (ultimoDia) {{
      const [y, m] = ultimoDia.split('-').map(Number);
      calAnio = y;
      calMes = m - 1;
      diaSeleccionado = ultimoDia;
    }} else {{
      const hoy = new Date();
      calAnio = hoy.getFullYear();
      calMes = hoy.getMonth();
      diaSeleccionado = null;
    }}
    calInicializado = true;
  }}

  // Renderizar cuadrícula del calendario (Lunes a Domingo)
  const dtMes = new Date(calAnio, calMes, 1);
  document.getElementById('cal-mes-titulo').textContent = dtMes.toLocaleDateString('es-ES', {{
    month: 'long', year: 'numeric'
  }});
  const btnTodos = document.getElementById('cal-todos');
  btnTodos.className = 'btn-sec' + (diaSeleccionado === null ? ' activo' : '');
  btnTodos.textContent = `Ver todos los días (${{cerradas.length}})`;

  const primerDiaSemana = (dtMes.getDay() + 6) % 7; // Lunes = 0, Domingo = 6
  const diasEnMes = new Date(calAnio, calMes + 1, 0).getDate();
  const cabDias = ['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom']
    .map(d => `<div class="cal-dow">${{d}}</div>`).join('');

  let celdasHtml = cabDias;
  for (let i = 0; i < primerDiaSemana; i++) {{
    celdasHtml += '<div class="cal-celda vacia"></div>';
  }}
  for (let dia = 1; dia <= diasEnMes; dia++) {{
    const k = `${{calAnio}}-${{String(calMes + 1).padStart(2, '0')}}-${{String(dia).padStart(2, '0')}}`;
    const info = resumenPorDia[k];
    const sel = diaSeleccionado === k ? ' seleccionado' : '';
    if (info) {{
      const clsColor = info.pnl >= 0 ? 'dia-pos' : 'dia-neg';
      const clsTxt = info.pnl >= 0 ? 'txt-pos' : 'txt-neg';
      celdasHtml += `<div class="cal-celda con-ops ${{clsColor}}${{sel}}" data-dia="${{k}}">
        <span class="cal-num">${{dia}}</span>
        <div>
          <div class="cal-pnl ${{clsTxt}}">${{fmtEur(info.pnl, true)}}</div>
          <div class="cal-ops">${{info.ops}} ops</div>
        </div>
      </div>`;
    }} else {{
      celdasHtml += `<div class="cal-celda${{sel}}"><span class="cal-num" style="color:#cbd5e1;">${{dia}}</span></div>`;
    }}
  }}
  const calGrid = document.getElementById('cal-grid');
  calGrid.innerHTML = celdasHtml;
  calGrid.querySelectorAll('.cal-celda.con-ops').forEach(el => {{
    el.addEventListener('click', () => {{
      const k = el.getAttribute('data-dia');
      diaSeleccionado = (diaSeleccionado === k) ? null : k;
      renderizarTodo();
    }});
  }});

  // Si hay búsqueda de texto activa, buscamos en todos los días; si no, aplicamos día seleccionado.
  const cerradasVisibles = (!q && diaSeleccionado)
    ? cerradas.filter(o => claveDiaLocal(o.fecha_salida) === diaSeleccionado)
    : cerradas;

  const bannerDia = document.getElementById('banner-dia');
  if (!q && diaSeleccionado) {{
    const info = resumenPorDia[diaSeleccionado] || {{ ops: 0, gan: 0, per: 0, pnl: 0 }};
    const clsPnl = info.pnl >= 0 ? 'txt-pos' : 'txt-neg';
    bannerDia.style.display = 'flex';
    bannerDia.innerHTML = `<div>
        📅 Viendo <strong>${{esc(fmtDiaLargo(diaSeleccionado))}}</strong> ·
        <strong>${{info.ops}} operaciones</strong>
        (<span class="txt-pos">${{info.gan}} ganadas</span> / <span class="txt-neg">${{info.per}} perdidas</span>) ·
        Balance del día: <strong class="${{clsPnl}}">${{fmtEur(info.pnl, true)}}</strong>
      </div>
      <button class="btn-sec" id="btn-quitar-dia">✕ Ver todos los días (${{cerradas.length}})</button>`;
    document.getElementById('btn-quitar-dia').addEventListener('click', () => {{
      diaSeleccionado = null;
      renderizarTodo();
    }});
  }} else {{
    bannerDia.style.display = 'none';
  }}

  document.getElementById('titulo-cerradas').textContent = cerradasVisibles.length;
  const contCer = document.getElementById('lista-cerradas');
  if (!cerradasVisibles.length) {{
    contCer.innerHTML = '<p class="vacio">No hay operaciones cerradas en este día con el filtro seleccionado.</p>';
  }} else {{
    contCer.innerHTML = cerradasVisibles.map(o => {{
      const gano = o.resultado_eur > 0;
      const clsCard = gano ? 'ganada' : 'perdida';
      const clsTxt = gano ? 'txt-pos' : 'txt-neg';
      const clsVenta = gano ? 'lado-venta-gan' : 'lado-venta-per';
      const iconoRes = gano ? '✅ GANÓ' : '❌ PERDIÓ';
      const signo = o.resultado_eur >= 0 ? '+' : '';
      return `<div class="op-card ${{clsCard}}">
        <div class="op-top">
          <div class="op-identidad">
            <span class="moneda-tag">${{esc(o.par)}}</span>
            <span class="badge badge-est">${{esc(o.estrategia)}}</span>
            <span class="badge badge-${{esc(o.cartera)}}">${{o.cartera === 'realista' ? 'Con comisiones' : 'Sin comisiones'}}</span>
            <span style="font-size:12px; color:var(--muted);">⏱️ Duró ${{o.duracion_minutos.toFixed(0)}} min</span>
          </div>
          <div class="op-resultado ${{clsTxt}}">
            ${{iconoRes}} ${{fmtEur(o.resultado_eur, true)}} (${{signo}}${{o.resultado_pct.toFixed(2)}}%)
          </div>
        </div>
        <div class="compra-venta-grid">
          <div class="lado-box lado-compra">
            <div class="lado-titulo"><span>🟢 COMPRA</span><span>${{fmtFechaHumana(o.fecha_entrada)}}</span></div>
            <div class="lado-precio">Compró a ${{fmtPrecio(o.precio_entrada)}}</div>
            <p class="lado-porque"><strong>Por qué compró:</strong> ${{esc(o.por_que_entrada)}}</p>
          </div>
          <div class="lado-box ${{clsVenta}}">
            <div class="lado-titulo"><span>🔴 VENTA (${{esc(o.motivo_salida)}})</span><span>${{fmtFechaHumana(o.fecha_salida)}}</span></div>
            <div class="lado-precio">Vendió a ${{fmtPrecio(o.precio_salida)}} · Resultado: <span class="${{clsTxt}}">${{fmtEur(o.resultado_eur, true)}}</span></div>
            <p class="lado-porque"><strong>Por qué vendió:</strong> ${{esc(o.por_que_salida)}}</p>
            <div class="lado-extra">Comisión total pagada en esta operación: ${{fmtEur(o.comision_pagada)}}</div>
          </div>
        </div>
      </div>`;
    }}).join('');
  }}

  // 5. Tabla resumen por estrategia
  const tbodyRes = document.getElementById('tbody-resumen');
  const carterasTabla = carterasBase.filter(c => !car || c.cartera === car);
  tbodyRes.innerHTML = carterasTabla.map(c => {{
    const cls = c.rentabilidad_pct >= 0 ? 'txt-pos' : 'txt-neg';
    const clsBh = c.vs_comprar_y_mantener_pct >= 0 ? 'txt-pos' : 'txt-neg';
    return `<tr>
      <td><strong>${{esc(c.estrategia)}}</strong></td>
      <td>${{esc(c.par)}}</td>
      <td><span class="badge badge-${{esc(c.cartera)}}">${{c.cartera === 'realista' ? 'Con comisiones' : 'Sin comisiones'}}</span></td>
      <td class="num"><strong>${{fmtEur(c.valor_final_eur)}}</strong></td>
      <td class="num ${{cls}}">${{c.rentabilidad_pct >= 0 ? '+' : ''}}${{c.rentabilidad_pct.toFixed(2)}}%</td>
      <td class="num">${{c.num_operaciones}}</td>
      <td class="num">${{c.porcentaje_aciertos.toFixed(1)}}%</td>
      <td class="num">${{fmtEur(c.comisiones_totales)}}</td>
      <td class="num ${{clsBh}}">${{c.vs_comprar_y_mantener_pct >= 0 ? '+' : ''}}${{c.vs_comprar_y_mantener_pct.toFixed(2)}} pp</td>
    </tr>`;
  }}).join('');

  // 6. Gráficos + detalles técnicos
  dibujarGraficos();

  const decs = (DATOS.decisiones || []).filter(d => (!est || d.estrategia === est) && (!par || d.par === par));
  document.getElementById('tbody-dec').innerHTML = decs.length
    ? decs.slice(0, 120).map(d => `<tr>
        <td>${{fmtFechaHumana(d.fecha_utc)}}</td>
        <td><strong>${{esc(d.estrategia)}}</strong></td>
        <td>${{esc(d.par)}}</td>
        <td>${{d.cartera === 'realista' ? 'Con comis.' : 'Sin comis.'}}</td>
        <td>${{esc(d.accion)}}</td>
        <td>${{d.aprobada ? '✅ Aprobada' : '⛔ Bloqueada'}}</td>
        <td>${{esc(d.motivo)}}</td>
      </tr>`).join('')
    : '<tr><td colspan="7" class="vacio">Sin decisiones aún.</td></tr>';

  const huecos = DATOS.huecos || [];
  document.getElementById('tbody-huecos').innerHTML = huecos.length
    ? huecos.map(h => `<tr>
        <td>${{fmtFechaHumana(h.fecha_utc)}}</td>
        <td>${{esc(h.tipo)}}</td>
        <td>${{esc(h.par)}}</td>
        <td class="num">${{h.velas_perdidas}}</td>
        <td>${{esc(h.detalle)}}</td>
      </tr>`).join('')
    : '<tr><td colspan="5" class="vacio">Sin huecos ni errores de red.</td></tr>';

  document.getElementById('pre-config').textContent = JSON.stringify(DATOS.config || {{}}, null, 2);
}}

async function actualizarEnVivo() {{
  try {{
    const resp = await fetch('estado_live.json?t=' + Date.now(), {{ cache: 'no-store' }});
    if (!resp.ok) return;
    DATOS = await resp.json();
    renderizarTodo();
  }} catch (e) {{
    // Si se abre como archivo local file:// sin servidor, usa los datos embebidos.
  }}
}}

['f-est','f-par','f-car'].forEach(id => document.getElementById(id).addEventListener('change', renderizarTodo));
document.getElementById('f-buscar').addEventListener('input', renderizarTodo);
document.getElementById('btn-refrescar').addEventListener('click', actualizarEnVivo);
document.getElementById('cal-prev').addEventListener('click', () => {{
  calMes -= 1;
  if (calMes < 0) {{ calMes = 11; calAnio -= 1; }}
  renderizarTodo();
}});
document.getElementById('cal-next').addEventListener('click', () => {{
  calMes += 1;
  if (calMes > 11) {{ calMes = 0; calAnio += 1; }}
  renderizarTodo();
}});
document.getElementById('cal-todos').addEventListener('click', () => {{
  diaSeleccionado = null;
  renderizarTodo();
}});
document.getElementById('cal-ultimo').addEventListener('click', () => {{
  const dias = [...new Set((DATOS.operaciones || []).map(o => claveDiaLocal(o.fecha_salida)).filter(Boolean))].sort();
  if (dias.length) {{
    const ult = dias[dias.length - 1];
    const [y, m] = ult.split('-').map(Number);
    calAnio = y; calMes = m - 1; diaSeleccionado = ult;
    renderizarTodo();
  }}
}});

renderizarTodo();
// Actualización automática en vivo cada 10 segundos sin recargar la página.
setInterval(actualizarEnVivo, 10000);
</script>
</body>
</html>
"""

    ruta = carpeta_destino / "panel_resultados.html"
    ruta.write_text(pagina, encoding="utf-8")
    return ruta
