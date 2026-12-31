"""Módulo opcional 'decisor_ia' con coste cero (Ollama local, Gemini o Groq gratuito).

Interfaz sencilla:
- Recibe un resumen compacto de datos recientes del mercado (velas cerradas e indicadores).
- Devuelve SIEMPRE un diccionario validado con el esquema estricto:
    {
        "accion": "comprar" | "vender" | "mantener",
        "porcentaje_cartera": float (0..100),
        "stop_loss_pct": float (>= 0),
        "motivo": str (opcional, solo informativo)
    }
- Ante cualquier fallo de red, timeout, JSON mal formado o valores raros/inválidos,
  devuelve de forma segura {"accion": "mantener", "porcentaje_cartera": 0.0, "stop_loss_pct": 0.0}.

IMPORTANTE: Las reglas de riesgo reales (tope %, stop-loss obligatorio, pérdida diaria,
whitelist de pares) se aplican SIEMPRE en código en GestorRiesgo, nunca solo en el prompt.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional

try:
    import requests
except ImportError:
    requests = None

logger = logging.getLogger(__name__)

ACCIONES_VALIDAS = {"comprar", "vender", "mantener"}

CONTRATO_SISTEMA_JSON = (
    "Eres un asistente de análisis técnico para un simulador educativo de paper trading "
    "(dinero 100 % ficticio, solo operaciones largas en spot). "
    "Responde ÚNICAMENTE con un objeto JSON válido, sin texto adicional ni bloques markdown, "
    "con exactamente estas claves:\n"
    '{"accion": "comprar|vender|mantener", "porcentaje_cartera": numero, '
    '"stop_loss_pct": numero, "motivo": "breve explicacion"}\n'
    "Si no ves una señal clara, responde accion='mantener'."
)


def cargar_dotenv_simple(ruta_env: Path) -> None:
    """Carga variables desde un archivo .env local sin requerir dependencias externas."""
    if not ruta_env.exists():
        return
    for linea in ruta_env.read_text(encoding="utf-8").splitlines():
        texto = linea.strip()
        if not texto or texto.startswith("#") or "=" not in texto:
            continue
        clave, valor = texto.split("=", 1)
        clave = clave.strip()
        valor = valor.strip().strip('"').strip("'")
        if clave and clave not in os.environ:
            os.environ[clave] = valor


def decision_segura_mantener(motivo: str = "fallback_seguro") -> Dict[str, Any]:
    """Decisión conservadora por defecto ante cualquier error o salida anómala."""
    return {
        "accion": "mantener",
        "porcentaje_cartera": 0.0,
        "stop_loss_pct": 0.0,
        "motivo": motivo,
    }


def extraer_y_validar_json_ia(texto_crudo: str) -> Dict[str, Any]:
    """Extrae y valida estrictamente el JSON devuelto por la IA.

    Si el texto no contiene un JSON válido o algún campo es raro/no numérico/NaN,
    devuelve la decisión segura 'mantener'.
    """
    if not isinstance(texto_crudo, str) or not texto_crudo.strip():
        return decision_segura_mantener("respuesta_ia_vacia")

    limpio = texto_crudo.strip()
    # Si el modelo incluyó bloques ```json ... ```, intentamos extraer el bloque JSON.
    if limpio.startswith("```"):
        limpio = re.sub(r"^```(?:json)?\s*", "", limpio, flags=re.IGNORECASE)
        limpio = re.sub(r"\s*```$", "", limpio)

    objeto: Optional[Dict[str, Any]] = None
    try:
        parsed = json.loads(limpio)
        if isinstance(parsed, dict):
            objeto = parsed
    except json.JSONDecodeError:
        # Intento secundario: buscar el primer objeto {...} dentro del texto.
        match = re.search(r"\{.*\}", limpio, flags=re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group(0))
                if isinstance(parsed, dict):
                    objeto = parsed
            except json.JSONDecodeError:
                objeto = None

    if objeto is None:
        logger.warning("JSON de IA inválido (no parseable). Fallback a 'mantener'.")
        return decision_segura_mantener("json_ia_invalido")

    accion_raw = objeto.get("accion")
    if not isinstance(accion_raw, str):
        return decision_segura_mantener("accion_ia_invalida")
    accion = accion_raw.strip().lower()
    if accion not in ACCIONES_VALIDAS:
        return decision_segura_mantener(f"accion_desconocida:{accion}")

    # Validar porcentaje_cartera y stop_loss_pct.
    try:
        pct_raw = objeto.get("porcentaje_cartera", 0.0)
        sl_raw = objeto.get("stop_loss_pct", 0.0)
        # Rechazar booleanos (en Python isinstance(True, int) es True).
        if isinstance(pct_raw, bool) or isinstance(sl_raw, bool):
            return decision_segura_mantener("tipo_booleano_invalido")
        pct = float(pct_raw)
        sl = float(sl_raw)
    except (TypeError, ValueError):
        return decision_segura_mantener("numeros_ia_invalidos")

    if not math.isfinite(pct) or not math.isfinite(sl):
        return decision_segura_mantener("numero_no_finito")

    if pct < 0.0 or pct > 100.0 or sl < 0.0 or sl > 50.0:
        return decision_segura_mantener("valores_fuera_de_rango")

    # Si pide comprar, debe indicar un porcentaje > 0 y stop_loss > 0;
    # si no, caemos a 'mantener' de forma segura.
    if accion == "comprar" and (pct <= 0.0 or sl <= 0.0):
        return decision_segura_mantener("compra_sin_tamano_o_sl")

    motivo = str(objeto.get("motivo", "decision_ia"))[:160]
    return {
        "accion": accion,
        "porcentaje_cartera": pct,
        "stop_loss_pct": sl,
        "motivo": motivo,
    }


def _http_post_json(
    url: str,
    payload: Dict[str, Any],
    headers: Optional[Dict[str, str]] = None,
    timeout_seg: int = 30,
) -> Dict[str, Any]:
    """Envía una petición POST JSON usando requests si está disponible o urllib."""
    cabeceras = {"Content-Type": "application/json"}
    if headers:
        cabeceras.update(headers)

    if requests is not None:
        resp = requests.post(url, json=payload, headers=cabeceras, timeout=timeout_seg)
        resp.raise_for_status()
        return resp.json()

    datos = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=datos, headers=cabeceras, method="POST")
    with urllib.request.urlopen(req, timeout=timeout_seg) as resp:
        return json.loads(resp.read().decode("utf-8"))


@dataclass
class ConfigDecisorIA:
    proveedor: str = "ollama"  # "ollama" | "gemini" | "groq"
    modelo: str = "llama3.2"
    prompt_estrategia: str = ""
    timeout_seg: int = 30
    temperatura: float = 0.1
    ollama_base_url: str = "http://localhost:11434"


class DecisorIA:
    """Interfaz desacoplada para consultar una IA gratuita y validar su respuesta JSON."""

    def __init__(
        self,
        config: ConfigDecisorIA,
        transporte_inyectado: Optional[Callable[[str, str], str]] = None,
    ) -> None:
        self.config = config
        self._transporte_inyectado = transporte_inyectado

    def _construir_prompt_usuario(self, datos_recientes: Dict[str, Any]) -> str:
        prompt_usuario = self.config.prompt_estrategia.strip()
        if not prompt_usuario:
            prompt_usuario = (
                "Analiza la tendencia reciente, VWAP y momentum. "
                "Solo compra en retrocesos alcistas claros; si hay duda, responde mantener."
            )
        resumen_json = json.dumps(datos_recientes, ensure_ascii=False, indent=2)
        return (
            f"ESTRATEGIA DEL USUARIO:\n{prompt_usuario}\n\n"
            f"DATOS RECIENTES DE MERCADO (VELAS CERRADAS):\n{resumen_json}\n\n"
            "Devuelve ÚNICAMENTE el JSON solicitado."
        )

    def decidir(self, datos_recientes: Dict[str, Any]) -> Dict[str, Any]:
        """Consulta al proveedor configurado y devuelve un JSON estrictamente validado."""
        prompt_usuario = self._construir_prompt_usuario(datos_recientes)

        try:
            if self._transporte_inyectado is not None:
                texto = self._transporte_inyectado(CONTRATO_SISTEMA_JSON, prompt_usuario)
                return extraer_y_validar_json_ia(texto)

            proveedor = self.config.proveedor.strip().lower()
            if proveedor == "ollama":
                texto = self._consultar_ollama(CONTRATO_SISTEMA_JSON, prompt_usuario)
            elif proveedor == "gemini":
                texto = self._consultar_gemini(CONTRATO_SISTEMA_JSON, prompt_usuario)
            elif proveedor == "groq":
                texto = self._consultar_groq(CONTRATO_SISTEMA_JSON, prompt_usuario)
            else:
                logger.warning("Proveedor IA desconocido '%s'. Fallback a mantener.", proveedor)
                return decision_segura_mantener("proveedor_ia_desconocido")

            return extraer_y_validar_json_ia(texto)
        except Exception as exc:
            logger.warning(
                "Error consultando decisor_ia (%s): %s. Fallback a 'mantener'.",
                self.config.proveedor,
                exc,
            )
            return decision_segura_mantener(f"error_ia:{type(exc).__name__}")

    def _consultar_ollama(self, sistema: str, usuario: str) -> str:
        base_url = os.environ.get("OLLAMA_BASE_URL", self.config.ollama_base_url).rstrip("/")
        url = f"{base_url}/api/chat"
        payload = {
            "model": self.config.modelo,
            "stream": False,
            "format": "json",
            "options": {"temperature": self.config.temperatura},
            "messages": [
                {"role": "system", "content": sistema},
                {"role": "user", "content": usuario},
            ],
        }
        resp = _http_post_json(url, payload, timeout_seg=self.config.timeout_seg)
        return str(resp.get("message", {}).get("content", ""))

    def _consultar_gemini(self, sistema: str, usuario: str) -> str:
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError(
                "Falta GEMINI_API_KEY en el entorno o archivo .env (clave gratuita de Google AI Studio)."
            )
        modelo = self.config.modelo or "gemini-2.0-flash"
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{modelo}:generateContent?key={api_key}"
        )
        payload = {
            "system_instruction": {"parts": [{"text": sistema}]},
            "contents": [{"role": "user", "parts": [{"text": usuario}]}],
            "generationConfig": {
                "temperature": self.config.temperatura,
                "responseMimeType": "application/json",
            },
        }
        resp = _http_post_json(url, payload, timeout_seg=self.config.timeout_seg)
        candidatos = resp.get("candidates", [])
        if not candidatos:
            return ""
        partes = candidatos[0].get("content", {}).get("parts", [])
        return "".join(str(p.get("text", "")) for p in partes)

    def _consultar_groq(self, sistema: str, usuario: str) -> str:
        api_key = os.environ.get("GROQ_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError(
                "Falta GROQ_API_KEY en el entorno o archivo .env (clave gratuita de Groq Console)."
            )
        modelo = self.config.modelo or "llama-3.1-8b-instant"
        url = "https://api.groq.com/openai/v1/chat/completions"
        payload = {
            "model": modelo,
            "temperature": self.config.temperatura,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": sistema},
                {"role": "user", "content": usuario},
            ],
        }
        headers = {"Authorization": f"Bearer {api_key}"}
        resp = _http_post_json(url, payload, headers=headers, timeout_seg=self.config.timeout_seg)
        elecciones = resp.get("choices", [])
        if not elecciones:
            return ""
        return str(elecciones[0].get("message", {}).get("content", ""))
