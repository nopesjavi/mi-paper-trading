"""Servidor web local ligero (librería estándar) para ver el panel en el navegador.

Sirve la carpeta exportaciones/ en http://127.0.0.1:<puerto> con cabeceras
sin caché para ver los últimos resultados y operaciones al instante.
"""

from __future__ import annotations

import logging
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Tuple

logger = logging.getLogger(__name__)


class _ManejadorSinCache(SimpleHTTPRequestHandler):
    """Sirve archivos estáticos de /exportaciones redirigiendo '/' al panel HTML."""

    def do_GET(self) -> None:
        if self.path in ("/", ""):
            self.send_response(302)
            self.send_header("Location", "/panel_resultados.html")
            self.end_headers()
            return
        super().do_GET()

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        super().end_headers()

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        # Evitar ensuciar la consola del simulador con cada petición GET.
        return


class _ServidorReutilizable(ThreadingHTTPServer):
    allow_reuse_address = True


def iniciar_servidor_web_en_hilo(
    carpeta_exportaciones: Path, host: str = "127.0.0.1", puerto: int = 8050
) -> Tuple[ThreadingHTTPServer, threading.Thread]:
    """Arranca el servidor web local en un hilo en segundo plano."""
    carpeta_exportaciones.mkdir(parents=True, exist_ok=True)
    handler = partial(_ManejadorSinCache, directory=str(carpeta_exportaciones))
    servidor = _ServidorReutilizable((host, puerto), handler)
    hilo = threading.Thread(target=servidor.serve_forever, daemon=True)
    hilo.start()
    logger.info("Panel web disponible en: http://%s:%d", host, puerto)
    return servidor, hilo


def ejecutar_servidor_web_bloqueante(
    carpeta_exportaciones: Path, host: str = "127.0.0.1", puerto: int = 8050
) -> None:
    """Arranca el servidor web local en primer plano hasta pulsar Ctrl+C."""
    carpeta_exportaciones.mkdir(parents=True, exist_ok=True)
    handler = partial(_ManejadorSinCache, directory=str(carpeta_exportaciones))
    servidor = _ServidorReutilizable((host, puerto), handler)
    print(f"\nPanel web activo en: http://{host}:{puerto}")
    print("Pulsa Ctrl+C para detener el servidor.\n")
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        servidor.server_close()
