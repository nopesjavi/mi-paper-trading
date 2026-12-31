"""Interfaz base común para todas las estrategias del simulador."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict

from datos.agregador import GestorSeriesPar
from simulador.modelos import ContadoresDiagnostico, Senal


class EstrategiaBase(ABC):
    """Clase base que implementan todas las estrategias (control, reglas e IA)."""

    def __init__(self, nombre: str, timeframe: str = "1m") -> None:
        self.nombre = nombre
        self.timeframe = timeframe
        self._diagnosticos: Dict[str, ContadoresDiagnostico] = {}

    @property
    def es_buy_and_hold(self) -> bool:
        return False

    def obtener_diagnostico(self, par: str) -> ContadoresDiagnostico:
        if par not in self._diagnosticos:
            self._diagnosticos[par] = ContadoresDiagnostico()
        return self._diagnosticos[par]

    def restaurar_diagnostico(self, par: str, diag: ContadoresDiagnostico) -> None:
        self._diagnosticos[par] = diag

    @abstractmethod
    def evaluar(
        self,
        par: str,
        series: GestorSeriesPar,
        tiene_posicion_abierta: bool,
    ) -> Senal:
        """Evalúa exclusivamente velas CERRADAS y devuelve una Senal."""
