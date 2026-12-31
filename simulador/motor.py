"""Motor principal de simulación (backtest y live) sin mirar al futuro.

Regla anti-lookahead:
1. Al llegar una vela cerrada de 1m (t):
   a) Se ejecuta al precio OPEN de (t) cualquier orden pendiente generada en (t-1).
   b) Se comprueban salidas intravela (stop-loss, objetivo, tiempo) en (t).
   c) Se actualiza el control diario UTC y el snapshot de valoración al CLOSE de (t).
   d) Se incorpora (t) al agregador (actualizando VWAP 1m y construyendo 3m/5m UTC exactos).
   e) Se evalúan las estrategias cuyo timeframe acaba de cerrar; las señales aprobadas
      por GestorRiesgo se programan como orden pendiente para el OPEN de (t+1).
"""

from __future__ import annotations

import logging
import signal
import time
from typing import Any, Dict, List, Optional, Tuple

from datos.agregador import GestorSeriesPar
from datos.mercado import ClienteMercadoKraken, cargar_velas_1m_desde_csv
from estrategias.base import EstrategiaBase
from persistencia.estado_sqlite import AlmacenSQLite
from reportes.exportador import ExportadorResultados
from reportes.metricas import ResumenCartera, calcular_resumenes
from reportes.visualizacion import generar_grafico_evolucion, imprimir_tabla_resumen
from simulador.cartera import CarteraVirtual
from simulador.modelos import (
    Accion,
    ModoCartera,
    MotivoSalida,
    Senal,
    Vela,
    ms_a_iso_utc,
)
from simulador.riesgo import GestorRiesgo

logger = logging.getLogger(__name__)


class MotorSimulador:
    """Coordina datos, carteras duales, riesgo, persistencia y exportación."""

    def __init__(
        self,
        config: Dict[str, Any],
        estrategias: List[EstrategiaBase],
        almacen: AlmacenSQLite,
        cliente_mercado: ClienteMercadoKraken,
        exportador: ExportadorResultados,
    ) -> None:
        self.config = config
        self.estrategias = estrategias
        self.almacen = almacen
        self.cliente_mercado = cliente_mercado
        self.exportador = exportador

        self.pares: List[str] = list(config["general"]["pares"])
        self.capital_inicial = float(config["general"]["capital_inicial_eur"])
        self.gestor_riesgo = GestorRiesgo(self.pares, config["riesgo"])

        hora_vwap = int(config["datos"].get("vwap_hora_reinicio_utc", 0))
        self.series_por_par: Dict[str, GestorSeriesPar] = {
            par: GestorSeriesPar(par, hora_reinicio_vwap_utc=hora_vwap)
            for par in self.pares
        }

        # Doble cartera por cada (estrategia, par): 'realista' y 'sin_comision'.
        self.carteras: Dict[Tuple[str, str, str], CarteraVirtual] = {}
        self._inicializar_carteras()

        self._detener = False
        self._ultimo_dia_exportado_utc: Optional[str] = None
        self._ultima_vela_por_par: Dict[str, Vela] = {}

    def _inicializar_carteras(self) -> None:
        cfg_real = self.config["carteras"]["realista"]
        cfg_cero = self.config["carteras"]["sin_comision"]
        modos = [
            (
                ModoCartera.REALISTA.value,
                float(cfg_real["comision_pct"]),
                float(cfg_real["slippage_pct"]),
            ),
            (
                ModoCartera.SIN_COMISION.value,
                float(cfg_cero["comision_pct"]),
                float(cfg_cero["slippage_pct"]),
            ),
        ]

        diagnosticos_guardados = self.almacen.cargar_diagnosticos()

        for est in self.estrategias:
            for par in self.pares:
                if (est.nombre, par) in diagnosticos_guardados:
                    est.restaurar_diagnostico(par, diagnosticos_guardados[(est.nombre, par)])

                for modo, comision, slippage in modos:
                    cartera = CarteraVirtual(
                        estrategia=est.nombre,
                        par=par,
                        modo=modo,
                        capital_inicial=self.capital_inicial,
                        comision_pct=comision,
                        slippage_pct=slippage,
                    )
                    recuperado = self.almacen.cargar_estado_cartera(cartera.clave)
                    if recuperado is not None:
                        estado, posicion = recuperado
                        cartera.restaurar_estado(estado, posicion)
                        logger.info(
                            "Estado recuperado para %s (efectivo=%.2f €, pos=%s)",
                            cartera.clave,
                            cartera.saldo_efectivo,
                            "abierta" if posicion else "ninguna",
                        )
                    self.carteras[(est.nombre, par, modo)] = cartera

    def _guardar_estado_cartera(self, cartera: CarteraVirtual) -> None:
        self.almacen.guardar_estado_cartera(
            clave=cartera.clave,
            estrategia=cartera.estrategia,
            par=cartera.par,
            modo=cartera.modo,
            capital_inicial=cartera.capital_inicial,
            saldo_efectivo=cartera.saldo_efectivo,
            dia_referencia_utc=cartera.dia_referencia_utc,
            valor_inicio_dia=cartera.valor_inicio_dia,
            pausada_hasta_dia_utc=cartera.pausada_hasta_dia_utc,
            orden_pendiente=cartera.orden_pendiente,
            posicion=cartera.posicion,
        )

    def procesar_vela_1m(self, vela: Vela, solo_calentamiento: bool = False) -> None:
        """Procesa una vela cerrada de 1m respetando estrictamente anti-lookahead."""
        par = vela.par
        series = self.series_por_par[par]
        self._ultima_vela_por_par[par] = vela

        if solo_calentamiento:
            _, _, incidencias = series.agregar_vela_1m(vela)
            for inc in incidencias:
                self.almacen.guardar_hueco(inc)
            return

        # 1 y 2. Para cada estrategia/modo de este par:
        #        - Ejecutar orden pendiente al OPEN de la vela actual.
        #        - Comprobar salidas intravela (stop, objetivo, tiempo).
        #        - Actualizar control diario UTC y guardar snapshot.
        for est in self.estrategias:
            for modo in (ModoCartera.REALISTA.value, ModoCartera.SIN_COMISION.value):
                cartera = self.carteras[(est.nombre, par, modo)]

                op_pendiente = cartera.ejecutar_orden_pendiente(vela)
                if op_pendiente is not None:
                    self.almacen.guardar_operacion(op_pendiente)

                op_salida = cartera.comprobar_salidas_intravela(vela)
                if op_salida is not None:
                    self.almacen.guardar_operacion(op_salida)

                cartera.actualizar_control_diario(
                    vela,
                    self.gestor_riesgo,
                    es_buy_and_hold=est.es_buy_and_hold,
                )
                self.almacen.guardar_snapshot(cartera.crear_snapshot(vela))

        # 3. Incorporar la vela cerrada al agregador (actualiza VWAP 1m y construye 3m/5m UTC).
        vela_3m, vela_5m, incidencias = series.agregar_vela_1m(vela)
        for inc in incidencias:
            self.almacen.guardar_hueco(inc)

        # 4. Evaluar estrategias cuyo timeframe acaba de cerrar.
        #    Las señales aprobadas quedan programadas para el OPEN de la siguiente vela 1m.
        for est in self.estrategias:
            if est.timeframe == "3m" and vela_3m is None:
                continue
            if est.timeframe == "5m" and vela_5m is None:
                continue

            # Evaluamos usando el estado de cada cartera (realista y sin_comision).
            # Nota: evaluamos la lógica de diagnóstico una vez por estrategia/par
            # si ambas carteras comparten estado de posición, o individualmente si divergen.
            cartera_real = self.carteras[(est.nombre, par, ModoCartera.REALISTA.value)]
            cartera_cero = self.carteras[(est.nombre, par, ModoCartera.SIN_COMISION.value)]

            mismo_estado_pos = (cartera_real.posicion is not None) == (
                cartera_cero.posicion is not None
            )

            if mismo_estado_pos:
                senal_compartida = est.evaluar(
                    par=par,
                    series=series,
                    tiene_posicion_abierta=(cartera_real.posicion is not None),
                )
                senales_por_cartera = [
                    (cartera_real, senal_compartida),
                    (cartera_cero, senal_compartida),
                ]
            else:
                senales_por_cartera = [
                    (
                        cartera_real,
                        est.evaluar(par, series, cartera_real.posicion is not None),
                    ),
                    (
                        cartera_cero,
                        est.evaluar(par, series, cartera_cero.posicion is not None),
                    ),
                ]

            self.almacen.guardar_diagnostico(
                est.nombre, par, est.obtener_diagnostico(par)
            )

            for cartera, senal in senales_por_cartera:
                validacion = self.gestor_riesgo.validar_senal(
                    par=par,
                    senal=senal,
                    tiene_posicion_abierta=(cartera.posicion is not None),
                    cartera_pausada=cartera.esta_pausada(vela.dia_utc),
                    saldo_efectivo=cartera.saldo_efectivo,
                )
                if senal.accion != Accion.MANTENER:
                    self.almacen.guardar_decision(
                        timestamp_ms=vela.timestamp_ms,
                        fecha_utc=vela.fecha_utc,
                        estrategia=est.nombre,
                        par=par,
                        cartera=cartera.modo,
                        accion=senal.accion.value,
                        motivo=senal.motivo,
                        aprobada=validacion.aprobada,
                        detalle_riesgo=validacion.motivo,
                    )
                if validacion.aprobada and validacion.senal_ajustada.accion != Accion.MANTENER:
                    cartera.programar_orden(validacion.senal_ajustada)

                self._guardar_estado_cartera(cartera)

    def cerrar_posiciones_finales(self) -> None:
        """Cierra posiciones abiertas al cierre de la última vela (p. ej. fin de backtest)."""
        for (_, par, _), cartera in self.carteras.items():
            ultima = self._ultima_vela_por_par.get(par)
            if ultima is None or cartera.posicion is None:
                continue
            op = cartera.cerrar_posicion(
                precio_base=ultima.close,
                timestamp_ms=ultima.timestamp_ms,
                motivo_salida=MotivoSalida.CIERRE_FINAL.value,
            )
            if op is not None:
                self.almacen.guardar_operacion(op)
                self.almacen.guardar_snapshot(cartera.crear_snapshot(ultima))
                self._guardar_estado_cartera(cartera)

    def generar_resumen_y_exportar(
        self,
        mostrar_tabla: bool = True,
        generar_grafico: Optional[bool] = None,
    ) -> List[ResumenCartera]:
        """Calcula métricas actuales, exporta /exportaciones y muestra tabla en consola."""
        operaciones = self.almacen.cargar_operaciones()
        snapshots = self.almacen.cargar_snapshots()
        diagnosticos = self.almacen.cargar_diagnosticos()
        huecos = self.almacen.cargar_huecos()
        decisiones = self.almacen.cargar_decisiones()

        ultimos_precios = {
            par: vela.close for par, vela in self._ultima_vela_por_par.items()
        }

        resumenes = calcular_resumenes(
            carteras=list(self.carteras.values()),
            operaciones=operaciones,
            snapshots=snapshots,
            diagnosticos=diagnosticos,
            ultimos_precios=ultimos_precios,
        )

        posiciones_abiertas = []
        for cartera in self.carteras.values():
            if cartera.posicion is None:
                continue
            pos = cartera.posicion
            precio_act = ultimos_precios.get(cartera.par, pos.precio_entrada)
            valor_actual = pos.cantidad * precio_act
            pnl_eur = valor_actual - pos.coste_total_eur
            pnl_pct = (pnl_eur / pos.coste_total_eur) * 100.0 if pos.coste_total_eur > 0 else 0.0
            posiciones_abiertas.append(
                {
                    "estrategia": cartera.estrategia,
                    "par": cartera.par,
                    "cartera": cartera.modo,
                    "fecha_entrada": ms_a_iso_utc(pos.timestamp_entrada_ms),
                    "precio_entrada": round(pos.precio_entrada, 6),
                    "precio_actual": round(precio_act, 6),
                    "stop_loss": round(pos.stop_loss_precio, 6) if pos.stop_loss_precio else None,
                    "take_profit": round(pos.take_profit_precio, 6) if pos.take_profit_precio else None,
                    "pnl_eur": round(pnl_eur, 4),
                    "pnl_pct": round(pnl_pct, 3),
                    "por_que_entrada": pos.motivo_entrada,
                }
            )

        self.exportador.exportar_todo(
            operaciones=operaciones,
            snapshots=snapshots,
            resumenes=resumenes,
            huecos=huecos,
            config=self.config,
            decisiones=decisiones,
            posiciones_abiertas=posiciones_abiertas,
        )

        debe_graficar = (
            generar_grafico
            if generar_grafico is not None
            else bool(self.config["general"].get("generar_grafico_al_exportar", False))
        )
        if debe_graficar:
            generar_grafico_evolucion(
                snapshots=snapshots,
                carpeta_destino=str(self.exportador.carpeta),
                pares=self.pares,
            )

        if mostrar_tabla:
            imprimir_tabla_resumen(resumenes)

        return resumenes

    # ------------------------------------------------------------------
    # Modo BACKTEST
    # ------------------------------------------------------------------

    def ejecutar_backtest(
        self,
        fuente: str = "kraken",
        rutas_csv_por_par: Optional[Dict[str, str]] = None,
        almacen_historico_sqlite: Optional[AlmacenSQLite] = None,
    ) -> List[ResumenCartera]:
        """Ejecuta simulación histórica desde 'kraken' (720 velas), 'sqlite' o 'csv'."""
        velas_por_par: Dict[str, List[Vela]] = {}

        for par in self.pares:
            if fuente in ("exchange", "okx", "kraken"):
                limite = int(self.config["general"].get("velas_backtest_kraken", 720))
                logger.info(
                    "Descargando hasta %d velas 1m de %s desde %s...",
                    limite,
                    par,
                    self.cliente_mercado.exchange_id.upper(),
                )
                velas, incidencias = self.cliente_mercado.descargar_velas_1m(
                    par=par, limite=limite
                )
                for inc in incidencias:
                    self.almacen.guardar_hueco(inc)
            elif fuente == "sqlite":
                bd_fuente = almacen_historico_sqlite or self.almacen
                velas = bd_fuente.cargar_velas_1m(par)
                logger.info("Cargadas %d velas 1m de %s desde SQLite.", len(velas), par)
            elif fuente == "csv":
                if not rutas_csv_por_par or par not in rutas_csv_por_par:
                    raise ValueError(
                        f"Falta la ruta CSV para el par '{par}' en modo backtest CSV."
                    )
                velas = cargar_velas_1m_desde_csv(rutas_csv_por_par[par], par)
                logger.info("Cargadas %d velas 1m de %s desde CSV.", len(velas), par)
            else:
                raise ValueError(f"Fuente de backtest no soportada: {fuente}")

            for hueco in self.cliente_mercado.detectar_huecos_1m(par, velas):
                self.almacen.guardar_hueco(hueco)
            velas_por_par[par] = velas

        # Mezclamos y procesamos cronológicamente todas las velas de todos los pares.
        linea_temporal: List[Vela] = []
        for velas in velas_por_par.values():
            linea_temporal.extend(velas)
        linea_temporal.sort(key=lambda v: (v.timestamp_ms, v.par))

        if not linea_temporal:
            logger.warning("No hay velas disponibles para ejecutar el backtest.")
            return []

        logger.info(
            "Iniciando backtest con %d velas totales (%s -> %s).",
            len(linea_temporal),
            linea_temporal[0].fecha_utc,
            linea_temporal[-1].fecha_utc,
        )

        for vela in linea_temporal:
            self.procesar_vela_1m(vela, solo_calentamiento=False)

        # Al terminar el backtest cerramos todas las posiciones abiertas (incluye Buy & Hold
        # con comisión y slippage en realista, y 0 en sin_comision).
        self.cerrar_posiciones_finales()
        return self.generar_resumen_y_exportar(mostrar_tabla=True)

    # ------------------------------------------------------------------
    # Modo CICLO ÚNICO (ideal para GitHub Actions cada 4-6 h con el PC apagado)
    # ------------------------------------------------------------------

    def ejecutar_ciclo_unico(
        self, cerrar_al_detener: bool = False
    ) -> List[ResumenCartera]:
        """Pone al día todas las velas 1m cerradas desde el último estado en SQLite y termina."""
        calentamiento = int(self.config["general"].get("velas_calentamiento_live", 120))
        limite_descarga = int(self.config["general"].get("velas_backtest_kraken", 720))

        velas_nuevas_por_par: Dict[str, List[Vela]] = {}

        for par in self.pares:
            ultimo_bd = self.almacen.obtener_ultimo_timestamp_1m(par)
            velas_previas = self.almacen.cargar_velas_1m(par, limite_ultimas=max(calentamiento, 300))
            for v in velas_previas:
                self.procesar_vela_1m(v, solo_calentamiento=True)

            velas_recientes, incidencias = self.cliente_mercado.descargar_velas_1m(
                par=par, limite=limite_descarga
            )
            for inc in incidencias:
                self.almacen.guardar_hueco(inc)

            if not velas_recientes:
                continue

            self.almacen.guardar_velas_1m(velas_recientes)

            if ultimo_bd is not None:
                nuevas = [v for v in velas_recientes if v.timestamp_ms > ultimo_bd]
                for hueco in self.cliente_mercado.detectar_huecos_1m(
                    par, nuevas, ultimo_ts_conocido_ms=ultimo_bd
                ):
                    self.almacen.guardar_hueco(hueco)
                velas_nuevas_por_par[par] = nuevas
            else:
                # Primera ejecución del histórico continuo: calentamos indicadores con
                # las velas previas y empezamos a operar con las velas posteriores.
                corte = min(calentamiento, max(0, len(velas_recientes) - 1))
                for v in velas_recientes[:corte]:
                    self.procesar_vela_1m(v, solo_calentamiento=True)
                velas_nuevas_por_par[par] = velas_recientes[corte:]

        linea_temporal: List[Vela] = []
        for velas in velas_nuevas_por_par.values():
            linea_temporal.extend(velas)
        linea_temporal.sort(key=lambda v: (v.timestamp_ms, v.par))

        logger.info(
            "Modo CICLO: procesando %d vela(s) nueva(s) de 1m.", len(linea_temporal)
        )
        for vela in linea_temporal:
            self.procesar_vela_1m(vela, solo_calentamiento=False)

        if cerrar_al_detener:
            self.cerrar_posiciones_finales()

        return self.generar_resumen_y_exportar(mostrar_tabla=True)

    # ------------------------------------------------------------------
    # Modo LIVE (diseñado para correr durante días/semanas con recuperación)
    # ------------------------------------------------------------------

    def ejecutar_live(
        self,
        cerrar_al_detener: bool = False,
        max_ciclos: Optional[int] = None,
    ) -> List[ResumenCartera]:
        """Ejecuta el simulador en tiempo real usando precios públicos de Kraken."""
        intervalo_seg = int(self.config["general"].get("intervalo_consulta_live_seg", 15))
        calentamiento = int(self.config["general"].get("velas_calentamiento_live", 120))

        def _manejar_senal(signum: int, frame: Any) -> None:
            logger.info("Señal de parada recibida (%s). Cerrando limpiamente...", signum)
            self._detener = True

        signal.signal(signal.SIGINT, _manejar_senal)
        signal.signal(signal.SIGTERM, _manejar_senal)

        ultimo_ts_por_par: Dict[str, Optional[int]] = {}

        # Calentamiento inicial: cargamos histórico reciente desde SQLite o Kraken.
        for par in self.pares:
            ultimo_bd = self.almacen.obtener_ultimo_timestamp_1m(par)
            velas_previas = self.almacen.cargar_velas_1m(par, limite_ultimas=calentamiento)
            for v in velas_previas:
                self.procesar_vela_1m(v, solo_calentamiento=True)

            velas_recientes, incidencias = self.cliente_mercado.descargar_velas_1m(
                par=par, limite=calentamiento
            )
            for inc in incidencias:
                self.almacen.guardar_hueco(inc)

            if velas_recientes:
                self.almacen.guardar_velas_1m(velas_recientes)
                # Si ya teníamos histórico en SQLite, detectamos hueco de tiempo parado.
                if ultimo_bd is not None:
                    nuevas_tras_bd = [v for v in velas_recientes if v.timestamp_ms > ultimo_bd]
                    for hueco in self.cliente_mercado.detectar_huecos_1m(
                        par, nuevas_tras_bd, ultimo_ts_conocido_ms=ultimo_bd
                    ):
                        self.almacen.guardar_hueco(hueco)
                    for v in nuevas_tras_bd:
                        self.procesar_vela_1m(v, solo_calentamiento=False)
                else:
                    # Arranque limpio: calentamos con las velas previas y evaluamos desde la última.
                    for v in velas_recientes[:-1]:
                        self.procesar_vela_1m(v, solo_calentamiento=True)
                    self.procesar_vela_1m(velas_recientes[-1], solo_calentamiento=False)

                ultimo_ts_por_par[par] = velas_recientes[-1].timestamp_ms
            else:
                ultimo_ts_por_par[par] = ultimo_bd

        logger.info("Modo LIVE iniciado. Pulsa Ctrl+C para detener y exportar resultados.")
        self.generar_resumen_y_exportar(mostrar_tabla=True)
        ciclos = 0

        try:
            while not self._detener:
                ciclos += 1
                hubo_velas_nuevas = False
                dia_actual_utc: Optional[str] = None

                for par in self.pares:
                    ultimo_ts = ultimo_ts_por_par.get(par)
                    desde_ms = (ultimo_ts - 120_000) if ultimo_ts else None
                    velas, incidencias = self.cliente_mercado.descargar_velas_1m(
                        par=par, limite=60, desde_ms=desde_ms
                    )
                    for inc in incidencias:
                        self.almacen.guardar_hueco(inc)

                    nuevas = [
                        v for v in velas if ultimo_ts is None or v.timestamp_ms > ultimo_ts
                    ]
                    if nuevas:
                        hubo_velas_nuevas = True
                        self.almacen.guardar_velas_1m(nuevas)
                        for hueco in self.cliente_mercado.detectar_huecos_1m(
                            par, nuevas, ultimo_ts_conocido_ms=ultimo_ts
                        ):
                            self.almacen.guardar_hueco(hueco)

                        for v in nuevas:
                            self.procesar_vela_1m(v, solo_calentamiento=False)
                            dia_actual_utc = v.dia_utc
                        ultimo_ts_por_par[par] = nuevas[-1].timestamp_ms

                if hubo_velas_nuevas:
                    # Exportación automática al cambiar de día UTC y tabla en consola tras cada ciclo.
                    if (
                        dia_actual_utc is not None
                        and self._ultimo_dia_exportado_utc is not None
                        and dia_actual_utc != self._ultimo_dia_exportado_utc
                    ):
                        logger.info(
                            "Cambio de día UTC (%s -> %s). Exportando resultados diarios...",
                            self._ultimo_dia_exportado_utc,
                            dia_actual_utc,
                        )
                        self.generar_resumen_y_exportar(mostrar_tabla=True)
                    else:
                        # Mostramos la tabla comparativa actualizada al final de cada ciclo con nuevas velas.
                        self.generar_resumen_y_exportar(mostrar_tabla=True)

                    if dia_actual_utc is not None:
                        self._ultimo_dia_exportado_utc = dia_actual_utc
                else:
                    # Mantiene estado_live.json actualizado en cada ciclo (15 s) para el panel web.
                    self.generar_resumen_y_exportar(
                        mostrar_tabla=False, generar_grafico=False
                    )

                if max_ciclos is not None and ciclos >= max_ciclos:
                    break

                # Espera fraccionada para responder rápido a Ctrl+C.
                for _ in range(intervalo_seg):
                    if self._detener:
                        break
                    time.sleep(1)
        finally:
            if cerrar_al_detener:
                logger.info("Cerrando todas las posiciones abiertas por --cerrar-al-detener...")
                self.cerrar_posiciones_finales()
            resumenes = self.generar_resumen_y_exportar(mostrar_tabla=True)
            logger.info("Simulador detenido limpiamente. Exportaciones actualizadas.")

        return resumenes
