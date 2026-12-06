from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
from abc import ABC, abstractmethod
from dominio.value_objects import FranjaHoraria, EstadoReserva


@dataclass(frozen=True)
class EventoCalendario:
    tipo: str
    recurso_id: str
    franja: FranjaHoraria
    ocurrido_en: datetime


@dataclass(frozen=True)
class EventoReservaFinalizada:
    reserva_id: str
    desenlace: EstadoReserva


class ObservadorCalendario(ABC):
    @abstractmethod
    def actualizar(self, evento: EventoCalendario) -> None:
        pass