"""Fábrica de estrategias a partir de config.yaml.

Permite activar/desactivar estrategias sin tocar el código y permite que el
módulo opcional de IA (Fase 4) sustituya limpiamente a la Estrategia B o corra
en paralelo con el resto.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from estrategias.base import EstrategiaBase
from estrategias.control import EstrategiaAleatoria, EstrategiaComprarYMantener
from estrategias.ema_5_13_26_rsi_3m import EstrategiaEma51326Rsi3m
from estrategias.ema_9_21_5m import EstrategiaEma9215m
from estrategias.estructura_bos_5m_1m import EstrategiaEstructuraBos5m1m
from estrategias.ia_estrategia import EstrategiaIA
from estrategias.vwap_rsi_1m import EstrategiaVwapRsi1m
from ia.decisor_ia import ConfigDecisorIA, DecisorIA


def _cargar_prompt_ia(cfg_ia: Dict[str, Any], base_dir: Optional[Path]) -> str:
    archivo = cfg_ia.get("archivo_prompt")
    if archivo:
        ruta = Path(archivo)
        if not ruta.is_absolute() and base_dir is not None:
            ruta = base_dir / ruta
        if ruta.exists():
            lineas_utiles = [
                l
                for l in ruta.read_text(encoding="utf-8").splitlines()
                if not l.strip().startswith("#")
            ]
            texto = "\n".join(lineas_utiles).strip()
            if texto:
                return texto
    return str(cfg_ia.get("prompt_estrategia", "")).strip()


def construir_estrategias_desde_config(
    config: Dict[str, Any],
    base_dir: Optional[Path] = None,
    transporte_ia_inyectado: Optional[Callable[[str, str], str]] = None,
) -> List[EstrategiaBase]:
    """Instancia todas las estrategias activas declaradas en config.yaml."""
    cfg_est = config.get("estrategias", {})
    cfg_ia = config.get("ia", {})
    tamano_defecto = float(
        config.get("riesgo", {}).get("max_porcentaje_cartera_por_operacion", 20.0)
    )

    ia_activa = bool(cfg_ia.get("activa", False))
    reemplazar_b = ia_activa and bool(cfg_ia.get("reemplazar_estrategia_b", False))

    activas: List[EstrategiaBase] = []

    # 1. Control: Comprar y mantener
    cfg_bh = cfg_est.get("comprar_y_mantener", {})
    if cfg_bh.get("activa", False):
        activas.append(
            EstrategiaComprarYMantener(nombre=cfg_bh.get("nombre", "ComprarYMantener"))
        )

    # 2. Control: Aleatoria (semilla fija)
    cfg_al = cfg_est.get("aleatoria", {})
    if cfg_al.get("activa", False):
        activas.append(
            EstrategiaAleatoria(
                nombre=cfg_al.get("nombre", "Aleatoria"),
                semilla=int(cfg_al.get("semilla", 42)),
                probabilidad_compra=float(cfg_al.get("probabilidad_compra", 0.05)),
                porcentaje_cartera=float(cfg_al.get("porcentaje_cartera", tamano_defecto)),
                stop_loss_pct=float(cfg_al.get("stop_loss_pct", 0.5)),
                take_profit_pct=float(cfg_al.get("take_profit_pct", 1.0)),
                max_velas_abierta=int(cfg_al.get("max_velas_abierta", 30)),
            )
        )

    # 3. Estrategia A (1m): VWAP + EMA + RSI(14)
    cfg_a = cfg_est.get("vwap_rsi_1m", {})
    if cfg_a.get("activa", False):
        activas.append(
            EstrategiaVwapRsi1m(
                nombre=cfg_a.get("nombre", "VWAP_RSI_1m"),
                ema_tendencia_periodo=int(cfg_a.get("ema_tendencia_periodo", 50)),
                vwap_tolerancia_pct=float(cfg_a.get("vwap_tolerancia_pct", 0.05)),
                rsi_periodo=int(cfg_a.get("rsi_periodo", 14)),
                rsi_nivel_entrada=float(cfg_a.get("rsi_nivel_entrada", 30.0)),
                rsi_nivel_salida=cfg_a.get("rsi_nivel_salida"),
                rsi_ventana_cruce_velas=int(cfg_a.get("rsi_ventana_cruce_velas", 3)),
                porcentaje_cartera=float(cfg_a.get("porcentaje_cartera", tamano_defecto)),
                take_profit_pct=float(cfg_a.get("take_profit_pct", 0.6)),
                stop_loss_pct=float(cfg_a.get("stop_loss_pct", 0.3)),
                max_velas_abierta=int(cfg_a.get("max_velas_abierta", 30)),
            )
        )

    # 3b. Variante opcional A2 (1m): RSI(4) 20/80 (desactivada por defecto)
    cfg_a2 = cfg_est.get("vwap_rsi_1m_rapido", {})
    if cfg_a2.get("activa", False):
        activas.append(
            EstrategiaVwapRsi1m(
                nombre=cfg_a2.get("nombre", "VWAP_RSI_1m_Rapido"),
                ema_tendencia_periodo=int(cfg_a2.get("ema_tendencia_periodo", 50)),
                vwap_tolerancia_pct=float(cfg_a2.get("vwap_tolerancia_pct", 0.05)),
                rsi_periodo=int(cfg_a2.get("rsi_periodo", 4)),
                rsi_nivel_entrada=float(cfg_a2.get("rsi_nivel_entrada", 20.0)),
                rsi_nivel_salida=float(cfg_a2.get("rsi_nivel_salida", 80.0)),
                rsi_ventana_cruce_velas=int(cfg_a2.get("rsi_ventana_cruce_velas", 3)),
                porcentaje_cartera=float(cfg_a2.get("porcentaje_cartera", tamano_defecto)),
                take_profit_pct=float(cfg_a2.get("take_profit_pct", 0.6)),
                stop_loss_pct=float(cfg_a2.get("stop_loss_pct", 0.3)),
                max_velas_abierta=int(cfg_a2.get("max_velas_abierta", 30)),
            )
        )

    # 4. Estrategia B (3m): EMA 5/13/26 + VWAP + RSI(14) > 50
    #    Si ia.activa y ia.reemplazar_estrategia_b están activos, la IA ocupa este lugar.
    cfg_b = cfg_est.get("ema_5_13_26_rsi_3m", {})
    if cfg_b.get("activa", False) and not reemplazar_b:
        activas.append(
            EstrategiaEma51326Rsi3m(
                nombre=cfg_b.get("nombre", "EMA_5_13_26_RSI_3m"),
                ema_rapida=int(cfg_b.get("ema_rapida", 5)),
                ema_media=int(cfg_b.get("ema_media", 13)),
                ema_lenta=int(cfg_b.get("ema_lenta", 26)),
                rsi_periodo=int(cfg_b.get("rsi_periodo", 14)),
                rsi_minimo=float(cfg_b.get("rsi_minimo", 50.0)),
                porcentaje_cartera=float(cfg_b.get("porcentaje_cartera", tamano_defecto)),
                stop_loss_pct=float(cfg_b.get("stop_loss_pct", 0.5)),
                take_profit_pct=float(cfg_b.get("take_profit_pct", 1.0)),
            )
        )

    # 4b. Estrategia opcional con IA (Fase 4)
    if ia_activa:
        prompt = _cargar_prompt_ia(cfg_ia, base_dir)
        decisor = DecisorIA(
            config=ConfigDecisorIA(
                proveedor=str(cfg_ia.get("proveedor", "ollama")),
                modelo=str(cfg_ia.get("modelo", "llama3.2")),
                prompt_estrategia=prompt,
                timeout_seg=int(cfg_ia.get("timeout_seg", 30)),
                temperatura=float(cfg_ia.get("temperatura", 0.1)),
                ollama_base_url=str(
                    cfg_ia.get("ollama_base_url", "http://localhost:11434")
                ),
            ),
            transporte_inyectado=transporte_ia_inyectado,
        )
        activas.append(
            EstrategiaIA(
                decisor=decisor,
                nombre=str(cfg_ia.get("nombre", "Estrategia_IA")),
                timeframe=str(cfg_ia.get("timeframe", "3m")),
                intervalo_min_minutos=int(cfg_ia.get("intervalo_min_minutos", 60)),
                take_profit_ratio_rr=float(cfg_ia.get("take_profit_ratio_rr", 2.0)),
                max_velas_abierta=cfg_ia.get("max_velas_abierta"),
                ultimas_velas_contexto=int(cfg_ia.get("ultimas_velas_contexto", 12)),
            )
        )

    # 5. Estrategia C (5m): EMA 9/21 con filtro anti-lateralidad
    cfg_c = cfg_est.get("ema_9_21_5m", {})
    if cfg_c.get("activa", False):
        activas.append(
            EstrategiaEma9215m(
                nombre=cfg_c.get("nombre", "EMA_9_21_5m"),
                ema_rapida=int(cfg_c.get("ema_rapida", 9)),
                ema_lenta=int(cfg_c.get("ema_lenta", 21)),
                pendiente_min_ema21_pct=float(cfg_c.get("pendiente_min_ema21_pct", 0.01)),
                separacion_min_emas_pct=float(cfg_c.get("separacion_min_emas_pct", 0.02)),
                porcentaje_cartera=float(cfg_c.get("porcentaje_cartera", tamano_defecto)),
                stop_loss_pct=float(cfg_c.get("stop_loss_pct", 0.6)),
                take_profit_pct=float(cfg_c.get("take_profit_pct", 1.2)),
            )
        )

    # 6. Estrategia del vídeo (5m/3m/1m): Estructura + BOS 3 velas + OB + confirmación 1m
    cfg_bos = cfg_est.get("estructura_bos_5m_1m", {})
    if cfg_bos.get("activa", False):
        activas.append(
            EstrategiaEstructuraBos5m1m(
                nombre=cfg_bos.get("nombre", "Estructura_BOS_5m_1m"),
                lookback_estructura_5m=int(cfg_bos.get("lookback_estructura_5m", 12)),
                impulso_multiplicador_cuerpo=float(
                    cfg_bos.get("impulso_multiplicador_cuerpo", 1.5)
                ),
                max_velas_busqueda_ob=int(cfg_bos.get("max_velas_busqueda_ob", 6)),
                vigencia_zona_minutos=int(cfg_bos.get("vigencia_zona_minutos", 90)),
                retest_ventana_1m=int(cfg_bos.get("retest_ventana_1m", 3)),
                max_mecha_contra_ratio=float(cfg_bos.get("max_mecha_contra_ratio", 0.25)),
                min_cuerpo_confirmacion_ratio=float(
                    cfg_bos.get("min_cuerpo_confirmacion_ratio", 0.50)
                ),
                buffer_sl_pct=float(cfg_bos.get("buffer_sl_pct", 0.10)),
                sl_min_pct=float(cfg_bos.get("sl_min_pct", 0.40)),
                sl_max_pct=float(cfg_bos.get("sl_max_pct", 3.00)),
                ratio_riesgo_beneficio=float(cfg_bos.get("ratio_riesgo_beneficio", 2.0)),
                max_velas_abierta=int(cfg_bos.get("max_velas_abierta", 90)),
                porcentaje_cartera=float(cfg_bos.get("porcentaje_cartera", tamano_defecto)),
            )
        )

    if not activas:
        raise ValueError("Debe haber al menos una estrategia activa en config.yaml.")
    if len(activas) > 10:
        raise ValueError("El simulador admite un máximo de 10 estrategias en paralelo.")

    return activas
