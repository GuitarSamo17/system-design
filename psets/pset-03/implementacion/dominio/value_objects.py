from __future__ import annotations
from dataclasses import dataclass
from datetime import date, time, datetime, timedelta
from decimal import Decimal
from enum import Enum
from abc import ABC, abstractmethod


class DominioError(Exception):
    pass


class ConflictoReservaError(DominioError):
    pass


class ReglaNegocioError(DominioError):
    pass


class OfertaExpiradaError(DominioError):
    pass


class RolSolicitante(Enum):
    ESTUDIANTE = "ESTUDIANTE"
    CAPITAN = "CAPITAN"
    ADMIN = "ADMIN"


class TipoRecurso(Enum):
    CANCHA = "CANCHA"
    SALA_ESTUDIO = "SALA_ESTUDIO"
    EQUIPO = "EQUIPO"
    PROYECTOR = "PROYECTOR"


class EstadoReserva(Enum):
    CONFIRMADA = "CONFIRMADA"
    CANCELADA_A_TIEMPO = "CANCELADA_A_TIEMPO"
    CANCELADA_TARDIA = "CANCELADA_TARDIA"
    ANULADA = "ANULADA"
    NO_SHOW = "NO_SHOW"


class EstadoOferta(Enum):
    PENDIENTE = "PENDIENTE"
    ACEPTADA = "ACEPTADA"
    EXPIRADA = "EXPIRADA"
    CERRADA_POR_OCUPACION = "CERRADA_POR_OCUPACION"


class EstadoGarantia(Enum):
    RETENIDA_ACTIVA = "RETENIDA_ACTIVA"
    REEMBOLSADA = "REEMBOLSADA"
    COBRADA_POR_NO_SHOW = "COBRADA_POR_NO_SHOW"


@dataclass(frozen=True)
class Dinero:
    monto: Decimal
    moneda: str = "USD"

    def __post_init__(self):
        monto_dec = Decimal(str(self.monto))
        object.__setattr__(self, "monto", monto_dec)
        if monto_dec < Decimal("0"):
            raise ReglaNegocioError("El monto de Dinero no puede ser negativo.")
        if not self.moneda or len(self.moneda.strip()) != 3:
            raise ReglaNegocioError("La moneda debe ser un código ISO de 3 letras.")


@dataclass(frozen=True)
class FranjaHoraria:
    fecha: date
    inicio: time
    duracion_min: int

    def __post_init__(self):
        if self.duracion_min not in (30, 60, 90):
            raise ReglaNegocioError("La duración debe ser 30, 60 o 90 minutos.")
        if self.inicio.minute not in (0, 30) or self.inicio.second != 0:
            raise ReglaNegocioError("Las franjas solo inician en punto (:00) o a la media hora (:30).")

    @property
    def inicio_dt(self) -> datetime:
        return datetime.combine(self.fecha, self.inicio)

    @property
    def fin_dt(self) -> datetime:
        return self.inicio_dt + timedelta(minutes=self.duracion_min)

    def se_solapa_con(self, otra: FranjaHoraria) -> bool:
        if self.fecha != otra.fecha:
            return False
        return self.inicio_dt < otra.fin_dt and otra.inicio_dt < self.fin_dt


@dataclass(frozen=True)
class Suspension:
    no_shows_acumulados: int = 0
    activa_hasta: date | None = None

    def esta_suspendido(self, fecha_actual: date) -> bool:
        return self.activa_hasta is not None and fecha_actual <= self.activa_hasta

    def registrar_no_show(self, fecha_actual: date) -> Suspension:
        nuevo_conteo = self.no_shows_acumulados + 1
        if nuevo_conteo >= 3:
            return Suspension(nuevo_conteo, fecha_actual + timedelta(days=120))
        return Suspension(nuevo_conteo, self.activa_hasta)


class PoliticaCancelacion(ABC):
    @abstractmethod
    def evaluar_desenlace(self, franja: FranjaHoraria, ahora: datetime) -> EstadoReserva:
        pass


class PoliticaEstandarEstudiante(PoliticaCancelacion):
    def evaluar_desenlace(self, franja: FranjaHoraria, ahora: datetime) -> EstadoReserva:
        if ahora > franja.inicio_dt:
            return EstadoReserva.NO_SHOW
        if (franja.inicio_dt - ahora) >= timedelta(hours=2):
            return EstadoReserva.CANCELADA_A_TIEMPO
        return EstadoReserva.CANCELADA_TARDIA


class PoliticaAnulacionAdmin(PoliticaCancelacion):
    def evaluar_desenlace(self, franja: FranjaHoraria, ahora: datetime) -> EstadoReserva:
        return EstadoReserva.ANULADA


class PoliticaNoShow(PoliticaCancelacion):
    def evaluar_desenlace(self, franja: FranjaHoraria, ahora: datetime) -> EstadoReserva:
        return EstadoReserva.NO_SHOW