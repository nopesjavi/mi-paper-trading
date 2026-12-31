"""Agregación estricta de velas 1m -> 3m y 5m (UTC exacto) e indicadores técnicos.

Decisiones metodológicas documentadas:
- Alineación UTC exacta:
  * 3m: bloques [00-02], [03-05], ..., [57-59] (timestamp_ms % 180_000 == 0).
  * 5m: bloques [00-04], [05-09], ..., [55-59] (timestamp_ms % 300_000 == 0).
- Descarte de agrupaciones incompletas:
  Si dentro de un bloque falta cualquiera de las velas 1m (por inicio a mitad de
  bloque o por hueco de red), el bloque se descarta y se registra una incidencia.
- VWAP diario UTC:
  Se reinicia cada día a las 00:00 UTC (o la hora UTC configurada):
  VWAP = sum(precio_tipico * volumen) / sum(volumen), donde
  precio_tipico = (high + low + close) / 3.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple

from simulador.modelos import HuecoDatos, Vela, ms_a_iso_utc

MS_POR_MINUTO = 60_000


class CalculadoraVWAP:
    """Calcula el VWAP incremental reiniciándolo cada día a una hora UTC fija."""

    def __init__(self, hora_reinicio_utc: int = 0) -> None:
        self.hora_reinicio_utc = hora_reinicio_utc
        self._clave_sesion_actual: Optional[str] = None
        self._suma_pv: float = 0.0
        self._suma_vol: float = 0.0
        self.ultimo_vwap: Optional[float] = None

    def _clave_sesion(self, timestamp_ms: int) -> str:
        """Identifica la sesión diaria UTC teniendo en cuenta la hora de reinicio."""
        dt = datetime.fromtimestamp(timestamp_ms / 1000.0, tz=timezone.utc)
        # Si la hora actual es anterior a la hora de reinicio, pertenece a la sesión previa.
        ts_ajustado = timestamp_ms - self.hora_reinicio_utc * 3600 * 1000
        dt_ajustado = datetime.fromtimestamp(ts_ajustado / 1000.0, tz=timezone.utc)
        return dt_ajustado.strftime("%Y-%m-%d")

    def actualizar(self, vela: Vela) -> float:
        """Actualiza el VWAP con una nueva vela cerrada y devuelve el valor resultante."""
        clave = self._clave_sesion(vela.timestamp_ms)
        if clave != self._clave_sesion_actual:
            self._clave_sesion_actual = clave
            self._suma_pv = 0.0
            self._suma_vol = 0.0

        precio_tipico = vela.precio_tipico
        volumen = max(0.0, float(vela.volume))
        self._suma_pv += precio_tipico * volumen
        self._suma_vol += volumen

        if self._suma_vol > 0.0:
            self.ultimo_vwap = self._suma_pv / self._suma_vol
        else:
            # Si una vela aislada llega con volumen 0 al abrir el día, usamos precio típico.
            self.ultimo_vwap = precio_tipico
        return self.ultimo_vwap


class AgregadorTimeframe:
    """Agrupa velas cerradas de 1m en bloques exactos de N minutos alineados a UTC."""

    def __init__(self, par: str, minutos: int) -> None:
        if minutos not in (3, 5):
            raise ValueError("Solo se soportan agrupaciones exactas de 3 o 5 minutos.")
        self.par = par
        self.minutos = minutos
        self.timeframe = f"{minutos}m"
        self.ms_bloque = minutos * MS_POR_MINUTO
        self._bloque_actual_ms: Optional[int] = None
        self._velas_bloque: Dict[int, Vela] = {}

    def _inicio_bloque(self, timestamp_ms: int) -> int:
        return (timestamp_ms // self.ms_bloque) * self.ms_bloque

    def _cerrar_bloque(self) -> Tuple[Optional[Vela], Optional[HuecoDatos]]:
        """Evalúa el bloque acumulado: emite vela si está completo o descarta si falta alguna."""
        if self._bloque_actual_ms is None:
            return None, None

        inicio = self._bloque_actual_ms
        esperados = [inicio + i * MS_POR_MINUTO for i in range(self.minutos)]
        if len(self._velas_bloque) == self.minutos and all(
            ts in self._velas_bloque for ts in esperados
        ):
            ordenadas = [self._velas_bloque[ts] for ts in esperados]
            vela_agregada = Vela(
                par=self.par,
                timeframe=self.timeframe,
                timestamp_ms=inicio,
                open=ordenadas[0].open,
                high=max(v.high for v in ordenadas),
                low=min(v.low for v in ordenadas),
                close=ordenadas[-1].close,
                volume=sum(v.volume for v in ordenadas),
            )
            self._bloque_actual_ms = None
            self._velas_bloque = {}
            return vela_agregada, None

        # Bloque incompleto: se descarta y se registra la incidencia.
        presentes = len(self._velas_bloque)
        faltantes = self.minutos - presentes
        incidencia = HuecoDatos(
            fecha_utc=ms_a_iso_utc(inicio + self.ms_bloque),
            tipo="agrupacion_descartada",
            par=self.par,
            inicio_hueco_utc=ms_a_iso_utc(inicio),
            fin_hueco_utc=ms_a_iso_utc(inicio + self.ms_bloque),
            velas_perdidas=faltantes,
            detalle=(
                f"Bloque {self.timeframe} descartado por incompleto "
                f"({presentes}/{self.minutos} velas 1m presentes)."
            ),
        )
        self._bloque_actual_ms = None
        self._velas_bloque = {}
        return None, incidencia

    def procesar_vela_1m(self, vela: Vela) -> Tuple[Optional[Vela], Optional[HuecoDatos]]:
        """Procesa una vela cerrada de 1m.

        Devuelve (vela_agregada_cerrada, incidencia_descarte).
        Si la vela completa el bloque actual (último minuto del bloque), se cierra
        inmediatamente sin esperar a la vela siguiente (evita retraso innecesario).
        """
        bloque_ms = self._inicio_bloque(vela.timestamp_ms)
        vela_emitida: Optional[Vela] = None
        incidencia: Optional[HuecoDatos] = None

        # Si pasamos a un bloque posterior, cerramos/descartamos el bloque previo pendiente.
        if self._bloque_actual_ms is not None and bloque_ms > self._bloque_actual_ms:
            vela_emitida, incidencia = self._cerrar_bloque()
        elif self._bloque_actual_ms is not None and bloque_ms < self._bloque_actual_ms:
            # Vela fuera de orden antiguo: la ignoramos para preservar orden estricto.
            return None, None

        if self._bloque_actual_ms is None:
            self._bloque_actual_ms = bloque_ms
            self._velas_bloque = {}

        self._velas_bloque[vela.timestamp_ms] = vela

        # Si esta vela es la última del bloque exacto (ej. minuto 2 para 3m, minuto 4 para 5m),
        # cerramos el bloque de inmediato.
        ultimo_ts_esperado = bloque_ms + (self.minutos - 1) * MS_POR_MINUTO
        if vela.timestamp_ms == ultimo_ts_esperado:
            vela_actual, inc_actual = self._cerrar_bloque()
            if vela_actual is not None:
                vela_emitida = vela_actual
            if inc_actual is not None and incidencia is None:
                incidencia = inc_actual

        return vela_emitida, incidencia


class GestorSeriesPar:
    """Mantiene historial de velas 1m, 3m y 5m y sus VWAPs diarios UTC para un par."""

    def __init__(self, par: str, hora_reinicio_vwap_utc: int = 0) -> None:
        self.par = par
        self.velas_1m: List[Vela] = []
        self.velas_3m: List[Vela] = []
        self.velas_5m: List[Vela] = []
        self.vwap_1m: List[float] = []
        self.vwap_3m: List[float] = []
        self.vwap_5m: List[float] = []

        self._calc_vwap_1m = CalculadoraVWAP(hora_reinicio_vwap_utc)
        self._calc_vwap_3m = CalculadoraVWAP(hora_reinicio_vwap_utc)
        self._calc_vwap_5m = CalculadoraVWAP(hora_reinicio_vwap_utc)
        self._agregador_3m = AgregadorTimeframe(par, 3)
        self._agregador_5m = AgregadorTimeframe(par, 5)

    def agregar_vela_1m(
        self, vela: Vela
    ) -> Tuple[Optional[Vela], Optional[Vela], List[HuecoDatos]]:
        """Inserta una vela cerrada de 1m, actualiza VWAP y construye velas 3m y 5m."""
        incidencias: List[HuecoDatos] = []

        self.velas_1m.append(vela)
        self.vwap_1m.append(self._calc_vwap_1m.actualizar(vela))

        vela_3m, inc_3m = self._agregador_3m.procesar_vela_1m(vela)
        if inc_3m is not None:
            incidencias.append(inc_3m)
        if vela_3m is not None:
            self.velas_3m.append(vela_3m)
            self.vwap_3m.append(self._calc_vwap_3m.actualizar(vela_3m))

        vela_5m, inc_5m = self._agregador_5m.procesar_vela_1m(vela)
        if inc_5m is not None:
            incidencias.append(inc_5m)
        if vela_5m is not None:
            self.velas_5m.append(vela_5m)
            self.vwap_5m.append(self._calc_vwap_5m.actualizar(vela_5m))

        return vela_3m, vela_5m, incidencias


# ==============================================================================
# Indicadores técnicos base (listos para Fase 3)
# ==============================================================================

def calcular_ema(valores: Sequence[float], periodo: int) -> List[Optional[float]]:
    """Calcula la Media Móvil Exponencial (EMA) estándar.

    Devuelve una lista de la misma longitud que `valores`, con None antes de
    completar el periodo inicial (semilla = SMA de los primeros `periodo` datos).
    """
    if periodo <= 0:
        raise ValueError("El periodo de la EMA debe ser mayor que 0.")
    n = len(valores)
    resultado: List[Optional[float]] = [None] * n
    if n < periodo:
        return resultado

    sma_inicial = sum(valores[:periodo]) / float(periodo)
    resultado[periodo - 1] = sma_inicial
    alpha = 2.0 / (periodo + 1.0)
    ema_prev = sma_inicial

    for i in range(periodo, n):
        ema_actual = (valores[i] - ema_prev) * alpha + ema_prev
        resultado[i] = ema_actual
        ema_prev = ema_actual
    return resultado


def calcular_rsi(cierres: Sequence[float], periodo: int = 14) -> List[Optional[float]]:
    """Calcula el RSI con suavizado de Wilder (estándar TradingView).

    Devuelve una lista de igual longitud que `cierres`, con None mientras no haya
    suficientes datos (`periodo + 1` cierres mínimo).
    """
    if periodo <= 0:
        raise ValueError("El periodo del RSI debe ser mayor que 0.")
    n = len(cierres)
    resultado: List[Optional[float]] = [None] * n
    if n <= periodo:
        return resultado

    ganancias: List[float] = []
    perdidas: List[float] = []
    for i in range(1, n):
        cambio = cierres[i] - cierres[i - 1]
        ganancias.append(max(cambio, 0.0))
        perdidas.append(max(-cambio, 0.0))

    avg_gain = sum(ganancias[:periodo]) / float(periodo)
    avg_loss = sum(perdidas[:periodo]) / float(periodo)

    def _rsi_desde_promedios(g: float, p: float) -> float:
        if p == 0.0 and g == 0.0:
            return 50.0
        if p == 0.0:
            return 100.0
        rs = g / p
        return 100.0 - (100.0 / (1.0 + rs))

    resultado[periodo] = _rsi_desde_promedios(avg_gain, avg_loss)

    for i in range(periodo, len(ganancias)):
        avg_gain = ((avg_gain * (periodo - 1)) + ganancias[i]) / float(periodo)
        avg_loss = ((avg_loss * (periodo - 1)) + perdidas[i]) / float(periodo)
        resultado[i + 1] = _rsi_desde_promedios(avg_gain, avg_loss)

    return resultado
