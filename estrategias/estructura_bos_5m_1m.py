"""Estrategia del vídeo (4 pasos de Price Action puro: 5m / 3m / 1m, sin indicadores).

Implementación en spot (solo largos) de la estrategia de estructura y quiebre real:
1. Paso 1 (Estructura + BOS real de 3 velas en 5m):
   Se identifica el máximo estructural reciente (`nivel_bos`) y se exige que
   3 velas consecutivas cerradas de 5m cierren por encima de `nivel_bos`
   (evita mechas/amagues falsos).
2. Paso 2 (Impulso fuerte / desplazamiento):
   La ruptura debe estar acompañada por una vela alcista de cuerpo fuerte
   (>= `impulso_multiplicador_cuerpo` veces el cuerpo medio reciente en 5m).
3. Paso 3 (Última vela contraria / Order Block):
   Se busca la última vela bajista inmediatamente anterior al impulso en 5m
   (o en 3m si en 5m no aparece una clara). Su rango define la zona de entrada
   y su mínimo menos un margen (`buffer_sl_pct`) define el stop-loss estructural.
4. Paso 4 (Retest + vela limpia de confirmación en 1m):
   Cuando el precio retrocede a la zona dentro de la ventana de vigencia
   (`vigencia_zona_minutos`, defecto 90 min), se espera una vela 1m alcista
   limpia (cuerpo sólido y mecha superior de rechazo <= `max_mecha_contra_ratio`).
   Stop-loss dinámico en el punto estructural y objetivo fijo `ratio_riesgo_beneficio`
   (defecto 2.0, configurable a 1.8).

Diagnóstico exportado en resumen.csv y panel_resultados.html:
- cond_1_ok: quiebres BOS de 3 velas detectados en 5m.
- cond_2_ok: zonas válidas (BOS + impulso fuerte + última vela bajista OB).
- cond_3_ok: retests en 1m sobre zona activa.
- cond_todas_ok: confirmaciones limpias en 1m que disparan entrada.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

from datos.agregador import GestorSeriesPar
from estrategias.base import EstrategiaBase
from simulador.modelos import Accion, Senal, Vela


@dataclass
class ZonaSetupActiva:
    """Zona de entrada derivada de la última vela contraria previa al impulso."""

    nivel_bos: float
    zona_superior: float
    zona_inferior: float
    stop_estructural: float
    creada_ts_ms: int
    expira_ts_ms: int
    ultimo_retest_ts_ms: Optional[int] = None
    consumida: bool = False


class EstrategiaEstructuraBos5m1m(EstrategiaBase):
    """Estrategia de 4 pasos (BOS 3 velas 5m + impulso + OB 5m/3m + confirmación 1m)."""

    def __init__(
        self,
        nombre: str = "Estructura_BOS_5m_1m",
        lookback_estructura_5m: int = 12,
        impulso_multiplicador_cuerpo: float = 1.5,
        max_velas_busqueda_ob: int = 6,
        vigencia_zona_minutos: int = 90,
        retest_ventana_1m: int = 3,
        max_mecha_contra_ratio: float = 0.25,
        min_cuerpo_confirmacion_ratio: float = 0.50,
        buffer_sl_pct: float = 0.10,
        sl_min_pct: float = 0.40,
        sl_max_pct: float = 3.00,
        ratio_riesgo_beneficio: float = 2.0,
        max_velas_abierta: int = 90,
        porcentaje_cartera: float = 20.0,
    ) -> None:
        super().__init__(nombre=nombre, timeframe="1m")
        self.lookback_estructura_5m = max(5, int(lookback_estructura_5m))
        self.impulso_multiplicador_cuerpo = float(impulso_multiplicador_cuerpo)
        self.max_velas_busqueda_ob = max(2, int(max_velas_busqueda_ob))
        self.vigencia_zona_ms = max(10, int(vigencia_zona_minutos)) * 60_000
        self.retest_ventana_1m = max(1, int(retest_ventana_1m))
        self.max_mecha_contra_ratio = float(max_mecha_contra_ratio)
        self.min_cuerpo_confirmacion_ratio = float(min_cuerpo_confirmacion_ratio)
        self.buffer_sl_pct = float(buffer_sl_pct)
        self.sl_min_pct = float(sl_min_pct)
        self.sl_max_pct = float(sl_max_pct)
        self.ratio_riesgo_beneficio = float(ratio_riesgo_beneficio)
        self.max_velas_abierta = int(max_velas_abierta)
        self.porcentaje_cartera = float(porcentaje_cartera)

        self._zona_por_par: Dict[str, ZonaSetupActiva] = {}
        self._ultimo_ts_5m_evaluado: Dict[str, int] = {}
        self._ultimo_ts_1m_diag: Dict[str, int] = {}
        self._ultimo_nivel_bos_por_par: Dict[str, float] = {}

    @staticmethod
    def _cuerpo(v: Vela) -> float:
        return abs(v.close - v.open)

    def _buscar_ultima_vela_bajista(
        self, velas: List[Vela], antes_de_ts_ms: int
    ) -> Optional[Vela]:
        """Busca la última vela bajista (close < open) previa al inicio del impulso."""
        candidatas = [v for v in velas if v.timestamp_ms < antes_de_ts_ms]
        for v in reversed(candidatas[-self.max_velas_busqueda_ob :]):
            if v.close < v.open:
                return v
        return None

    def _actualizar_setup_5m(self, par: str, series: GestorSeriesPar) -> None:
        """Evalúa Pasos 1, 2 y 3 cada vez que cierra una nueva vela 5m."""
        velas_5m = series.velas_5m
        min_necesarias = self.lookback_estructura_5m + 5
        if len(velas_5m) < min_necesarias:
            return

        ultima_5m = velas_5m[-1]
        if self._ultimo_ts_5m_evaluado.get(par) == ultima_5m.timestamp_ms:
            return
        self._ultimo_ts_5m_evaluado[par] = ultima_5m.timestamp_ms

        diag = self.obtener_diagnostico(par)

        # Paso 1: Resistencia estructural previa a las últimas 3 velas 5m.
        ventana_previa = velas_5m[-(3 + self.lookback_estructura_5m) : -3]
        nivel_bos = max(v.high for v in ventana_previa)
        v_b1, v_b2, v_b3 = velas_5m[-3], velas_5m[-2], velas_5m[-1]

        # Quiebre real de 3 velas: las 3 cierran por encima de nivel_bos, y la vela
        # inmediatamente anterior (v[-4]) estaba aún por debajo o igual al nivel.
        vela_prev_ruptura = velas_5m[-4]
        es_bos_3_velas = (
            vela_prev_ruptura.close <= nivel_bos
            and v_b1.close > nivel_bos
            and v_b2.close > nivel_bos
            and v_b3.close > nivel_bos
        )
        if not es_bos_3_velas:
            return

        # Evitar repetir exactamente el mismo nivel BOS ya detectado.
        nivel_anterior = self._ultimo_nivel_bos_por_par.get(par)
        if nivel_anterior is not None and abs(nivel_anterior - nivel_bos) < 1e-12:
            return
        self._ultimo_nivel_bos_por_par[par] = nivel_bos
        diag.cond_1_ok += 1

        # Paso 2: Impulso fuerte (al menos una vela alcista de ruptura con cuerpo >= X * media).
        ventana_cuerpos = velas_5m[-23:-3]
        cuerpo_medio = (
            sum(self._cuerpo(v) for v in ventana_cuerpos) / float(len(ventana_cuerpos))
            if ventana_cuerpos
            else 0.0
        )
        umbral_impulso = cuerpo_medio * self.impulso_multiplicador_cuerpo

        velas_impulso = [v for v in (vela_prev_ruptura, v_b1, v_b2) if v.close > v.open]
        vela_fuerte = next(
            (v for v in velas_impulso if self._cuerpo(v) >= umbral_impulso and umbral_impulso > 0.0),
            None,
        )
        if vela_fuerte is None:
            return

        # Paso 3: Última vela contraria (bajista) antes del impulso en 5m (o 3m si no hay clara en 5m).
        ob = self._buscar_ultima_vela_bajista(velas_5m, vela_fuerte.timestamp_ms)
        if ob is None and series.velas_3m:
            ob = self._buscar_ultima_vela_bajista(series.velas_3m, vela_fuerte.timestamp_ms)
        if ob is None:
            return

        stop_estructural = ob.low * (1.0 - self.buffer_sl_pct / 100.0)
        self._zona_por_par[par] = ZonaSetupActiva(
            nivel_bos=nivel_bos,
            zona_superior=ob.high,
            zona_inferior=ob.low,
            stop_estructural=stop_estructural,
            creada_ts_ms=ultima_5m.timestamp_ms,
            expira_ts_ms=ultima_5m.timestamp_ms + self.vigencia_zona_ms,
        )
        diag.cond_2_ok += 1

    def _es_vela_confirmacion_limpia_1m(self, vela: Vela) -> bool:
        """Comprueba si la vela 1m es alcista fuerte y sin mecha superior de rechazo."""
        rango = vela.high - vela.low
        if rango <= 0.0 or vela.close <= vela.open:
            return False
        cuerpo = vela.close - vela.open
        mecha_superior = vela.high - vela.close
        ratio_cuerpo = cuerpo / rango
        ratio_mecha_contra = mecha_superior / rango
        return (
            ratio_cuerpo >= self.min_cuerpo_confirmacion_ratio
            and ratio_mecha_contra <= self.max_mecha_contra_ratio
        )

    def evaluar(
        self,
        par: str,
        series: GestorSeriesPar,
        tiene_posicion_abierta: bool,
    ) -> Senal:
        if not series.velas_1m:
            return Senal(Accion.MANTENER, motivo="sin_velas_1m")

        # Primero actualizamos la estructura y posible nueva zona en 5m.
        self._actualizar_setup_5m(par, series)

        vela_1m = series.velas_1m[-1]
        zona = self._zona_por_par.get(par)
        if zona is None or zona.consumida:
            return Senal(Accion.MANTENER, motivo="sin_zona_ob_activa")

        # Caducidad o invalidación si el precio cierra por debajo del stop estructural.
        if vela_1m.timestamp_ms > zona.expira_ts_ms or vela_1m.close < zona.stop_estructural:
            self._zona_por_par.pop(par, None)
            return Senal(Accion.MANTENER, motivo="zona_ob_expirada_o_invalidada")

        # Comprobamos retest sobre la zona en las últimas `retest_ventana_1m` velas 1m.
        recientes_1m = series.velas_1m[-self.retest_ventana_1m :]
        hubo_retest = any(
            v.low <= zona.zona_superior and v.low >= zona.stop_estructural
            for v in recientes_1m
        )

        # Registro de diagnóstico en 1m una sola vez por vela cerrada.
        es_nueva_vela_1m = self._ultimo_ts_1m_diag.get(par) != vela_1m.timestamp_ms
        if es_nueva_vela_1m:
            self._ultimo_ts_1m_diag[par] = vela_1m.timestamp_ms

        diag = self.obtener_diagnostico(par)
        if hubo_retest and es_nueva_vela_1m and zona.ultimo_retest_ts_ms != vela_1m.timestamp_ms:
            zona.ultimo_retest_ts_ms = vela_1m.timestamp_ms
            diag.cond_3_ok += 1

        if tiene_posicion_abierta:
            return Senal(Accion.MANTENER, motivo="posicion_abierta_gestion_sl_tp")

        if not hubo_retest:
            return Senal(Accion.MANTENER, motivo="esperando_retest_zona_ob")

        # Paso 4: Vela limpia alcista en 1m cerrando dentro/encima de la zona.
        if not (
            vela_1m.close >= zona.zona_inferior
            and self._es_vela_confirmacion_limpia_1m(vela_1m)
        ):
            return Senal(Accion.MANTENER, motivo="esperando_confirmacion_limpia_1m")

        # Stop-loss dinámico basado en la estructura del Order Block.
        sl_pct = ((vela_1m.close - zona.stop_estructural) / vela_1m.close) * 100.0
        if sl_pct > self.sl_max_pct:
            return Senal(Accion.MANTENER, motivo="stop_estructural_demasiado_amplio")
        sl_pct = max(self.sl_min_pct, sl_pct)
        tp_pct = sl_pct * self.ratio_riesgo_beneficio

        if es_nueva_vela_1m:
            diag.cond_todas_ok += 1
        zona.consumida = True

        return Senal(
            accion=Accion.COMPRAR,
            porcentaje_cartera=self.porcentaje_cartera,
            stop_loss_pct=sl_pct,
            take_profit_pct=tp_pct,
            max_velas_abierta=self.max_velas_abierta,
            motivo=(
                f"4 pasos (vídeo): BOS 3 velas 5m sobre {zona.nivel_bos:.6g} + impulso fuerte + "
                f"retest en OB [{zona.zona_inferior:.6g}-{zona.zona_superior:.6g}] + vela limpia 1m "
                f"(SL estructural {sl_pct:.2f}%, TP {tp_pct:.2f}%)."
            ),
        )
