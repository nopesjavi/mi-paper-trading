# Simulador de Paper Trading (Coste Cero)

Simulador de trading con **dinero 100 % ficticio** que utiliza precios reales en directo de **Kraken** (endpoints públicos vía `ccxt`, sin cuenta ni API key). Ejecuta varias estrategias en paralelo en **doble cartera (`realista` vs. `sin_comision`)** y genera un **panel web local unificado** junto con todos los CSV para auditar cada operación.

> **Proyecto completo (Fases 1–4 completadas)**
> - **Control:** `ComprarYMantener` (100 % inicial sin SL) y `Aleatoria` (semilla fija reproducible).
> - **Scalping por reglas:** `VWAP_RSI_1m` (+ variante A2 opcional RSI 4 `20/80` y contadores de diagnóstico), `EMA_5_13_26_RSI_3m` y `EMA_9_21_5m` (con filtro anti-lateralidad).
> - **Módulo opcional IA (desactivado por defecto):** `decisor_ia` compatible con **Ollama (local)**, **Gemini (capa gratuita)** o **Groq (capa gratuita)**, validación estricta JSON, *throttling* por horas y reemplazo enchufable de la Estrategia B.
> - **Todo en un solo sitio:** `exportaciones/panel_resultados.html` (100 % local, sin servidor) con tabla comparativa, gráficos de evolución, todas las operaciones filtrables, registro de decisiones y huecos de datos.

---

## 1. Instalación paso a paso (Windows y macOS)

### Requisitos previos
- Python **3.9 o superior** instalado.

### macOS / Linux
```bash
cd /Users/Usuario/Downloads/radar-b2b-malaga/simulador-paper-trading
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### Windows (PowerShell)
```powershell
cd simulador-paper-trading
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

---

## 2. Cómo ejecutarlo

### A) Backtest rápido con Kraken (últimas 720 velas de 1m ≈ 12 horas)
```bash
python main.py --modo backtest --fuente kraken --grafico
```

### B) Backtest con tu propio histórico acumulado en SQLite (tras correr en live)
```bash
python main.py --modo backtest --fuente sqlite --grafico
```

### C) Backtest con CSV históricos gratuitos (p. ej. OHLCVT oficiales de Kraken)
```bash
python main.py --modo backtest --fuente csv --csv BTC/EUR=datos_btc_1m.csv --csv ETH/EUR=datos_eth_1m.csv
```

### D) Modo Live en tu ordenador (precios reales en directo en OKX)
```bash
python main.py --modo live
```
- Guarda continuamente cada vela cerrada de `1m` y el estado de todas las carteras en `datos_locales/simulador.db`.
- Si hay un corte de red o reinicias el ordenador, vuelve a lanzar `python main.py --modo live`: retomará las carteras donde estaban y anotará el hueco en `exportaciones/huecos_y_errores.csv`.
- Pulsa `Ctrl+C` para parar limpiamente.
- Al terminar tu semana de prueba, para cerrar posiciones abiertas con comisión final:
  ```bash
  python main.py --modo live --cerrar-al-detener
  ```
- Para empezar una nueva semana desde cero conservando tus velas `1m` acumuladas:
  ```bash
  python main.py --modo live --reiniciar-estado
  ```

### E) Modo Automático 24/7 con el ordenador apagado (GitHub Actions gratis)
Se incluye `.github/workflows/simulador.yml`, que ejecuta `python main.py --modo ciclo --grafico` cada **4 horas** (descargando las últimas 12 h de velas `1m` de OKX sin perder ni un minuto) y guarda automáticamente `datos_locales/simulador.db` y `exportaciones/` en tu repositorio privado de GitHub (coste 0 €, sin tarjeta).

### F) Escáner de volatilidad en vivo de OKX
```bash
python main.py --escanear-volatilidad --divisa USDC
python main.py --escanear-volatilidad --divisa EUR
```

---

## 3. Dónde ver TODO en un solo sitio (`/exportaciones`)

Cada día a las `00:00 UTC` y al detener el programa se actualizan automáticamente estos archivos (sin claves ni datos personales):

- **`exportaciones/panel_resultados.html`** ← **Ábrelo con doble clic en tu navegador** (Chrome, Safari, Edge). Muestra en un solo sitio:
  1. Resumen comparativo de todas las carteras (`realista` vs `sin_comision`) y contadores de diagnóstico.
  2. Gráficos de evolución de cada cartera por par.
  3. **Tabla filtrable con todas las operaciones realizadas** (estrategia, par, cartera, entrada, salida, motivo, comisión, € y %, duración).
  4. **Bitácora de decisiones** (qué decidió cada estrategia o la IA y si el gestor de riesgo la aprobó o la bloqueó).
  5. Huecos/errores de red y parámetros exactos usados.
- **`exportaciones/operaciones.csv`** (UTF-8 con BOM, compatible con Excel).
- **`exportaciones/valor_cartera.csv`**
- **`exportaciones/resumen.csv`**
- **`exportaciones/config_usada.json`**
- **`exportaciones/huecos_y_errores.csv`**
- **`exportaciones/evolucion_carteras.png`** *(si ejecutas con `--grafico` o activas `generar_grafico_al_exportar: true`)*.

---

## 4. Cómo activar el módulo opcional de IA (Fase 4 — coste cero)

La IA viene **desactivada por defecto** (`ia.activa: false` en `config.yaml`). Cuando quieras probar tu estrategia con IA:

1. Escribe tu prompt en **`prompt_ia.txt`** (o en `ia.prompt_estrategia` dentro de `config.yaml`).
2. En `config.yaml`, pon `ia.activa: true`.
   - Con `ia.reemplazar_estrategia_b: true` sustituirá automáticamente a `EMA_5_13_26_RSI_3m`.
   - Con `ia.reemplazar_estrategia_b: false` correrá además de las otras 5 estrategias.
3. Ajusta `ia.intervalo_min_minutos: 60` (por defecto consulta como máximo 1 vez cada 60 minutos por par para no agotar capas gratuitas).
4. Elige una de estas **3 opciones gratuitas** en `ia.proveedor`:

### Opción A: Ollama (100 % local, sin cuenta ni límites de cuota)
1. Instala Ollama gratis desde su web oficial y descarga un modelo ligero (p. ej. `ollama pull llama3.2` o `ollama pull qwen2.5:7b`).
2. En `config.yaml`:
   ```yaml
   ia:
     activa: true
     proveedor: "ollama"
     modelo: "llama3.2"
   ```
3. **Límites a tener en cuenta:** coste cero y peticiones ilimitadas, pero depende de tu CPU/GPU/RAM. Modelos muy pequeños pueden fallar al emitir JSON estricto (el simulador valida siempre y hace *fallback* seguro a `"mantener"`).

### Opción B: Google Gemini (capa gratuita sin tarjeta)
1. Crea una API key gratuita en **Google AI Studio** (`aistudio.google.com`).
2. Copia `.env.example` a `.env` y rellena `GEMINI_API_KEY=tu_clave`.
3. En `config.yaml`:
   ```yaml
   ia:
     activa: true
     proveedor: "gemini"
     modelo: "gemini-2.0-flash"
   ```
4. **Límites actuales que debes comprobar tú en Google AI Studio antes de activarlo:** peticiones por minuto (RPM), peticiones por día (RPD) y tokens por minuto (TPM) del modelo elegido, así como las condiciones de privacidad de la capa gratuita. Con `intervalo_min_minutos: 60` y 2 pares harás solo ~48 llamadas al día.

### Opción C: Groq (capa gratuita sin tarjeta)
1. Crea una API key gratuita en **Groq Console** (`console.groq.com`).
2. Copia `.env.example` a `.env` y rellena `GROQ_API_KEY=tu_clave`.
3. En `config.yaml`:
   ```yaml
   ia:
     activa: true
     proveedor: "groq"
     modelo: "llama-3.1-8b-instant"
   ```
4. **Límites actuales que debes comprobar tú en Groq Console:** RPM, RPD, TPM y tokens diarios (TPD) del modelo seleccionado, ya que varían con frecuencia.

> **Seguridad garantizada en código:** aunque la IA devolviera `"porcentaje_cartera": 95`, un JSON roto o sin stop-loss, `decisor_ia.py` valida el esquema (si es inválido → `"mantener"`) y `GestorRiesgo` recorta en código cualquier operación al máximo configurado (`20 %`), exige stop-loss y respeta la pausa por pérdida diaria (`5 %`).

---

## 5. Supuestos y limitaciones gratuitas

- **Solo spot en largo (long):** nunca se opera con apalancamiento ni cortos, ni se piden claves de Kraken.
- **Anti-*lookahead*:** señales calculadas solo con velas cerradas; ejecución al `open` de la vela `1m` siguiente.
- **Alineación UTC exacta (`3m` y `5m`):** bloques exactos de reloj UTC; cualquier bloque incompleto se descarta y se registra.
- **VWAP diario UTC:** se reinicia cada día a las `00:00 UTC`.
- **Kraken OHLC (`720` velas max):** en `1m` equivalen a 12 h. Para backtests largos usa `--fuente sqlite` (tu histórico acumulado en live) o `--fuente csv`.
- **Plan B CoinGecko:** solo respaldo de precio actual (*ticker*) si Kraken cae; no fabrica velas `1m`.
- **Comisiones reales de Kraken:** revisa tu tarifa real en Kraken Pro (`config.yaml` trae `0.26 %` por lado; el tier base *taker* suele ser `0.40 %`).

---

## 6. Ejecutar todas las pruebas automáticas

```bash
python -m unittest discover -s tests -v
```
