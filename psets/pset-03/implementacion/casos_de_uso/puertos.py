from __future__ import annotations
from abc import ABC, abstractmethod
from datetime import datetime
from dominio.agregados import CalendarioRecurso, Garantia, Solicitante
from dominio.composite import NodoEspacio, CanchaDivisible
from dominio.value_objects import Dinero
from dominio.eventos import ObservadorCalendario


class RepositorioReservasPort(ABC):
    @abstractmethod
    def guardar_calendario(self, calendario: CalendarioRecurso) -> None:
        pass

    @abstractmethod
    def obtener_calendario(self, recurso_id: str) -> CalendarioRecurso:
        pass

    @abstractmethod
    def obtener_calendario_por_reserva(self, reserva_id: str) -> CalendarioRecurso:
        pass

    @abstractmethod
    def obtener_nodo(self, nodo_id: str) -> NodoEspacio:
        pass

    @abstractmethod
    def obtener_cancha_divisible(self, cancha_id: str) -> CanchaDivisible:
        pass

    @abstractmethod
    def obtener_solicitante(self, solicitante_id: str) -> Solicitante:
        pass

    @abstractmethod
    def guardar_solicitante(self, solicitante: Solicitante) -> None:
        pass

    @abstractmethod
    def registrar_observadores_globales(self, observadores: list[tuple[ObservadorCalendario, set[str]]]) -> None:
        pass


class RepositorioGarantiasPort(ABC):
    @abstractmethod
    def guardar_garantia(self, garantia: Garantia) -> None:
        pass

    @abstractmethod
    def obtener_por_reserva(self, reserva_id: str) -> Garantia | None:
        pass


class RelojPort(ABC):
    @abstractmethod
    def ahora(self) -> datetime:
        pass


class NotificadorPort(ABC):
    @abstractmethod
    def enviar(self, destinatario: str, mensaje: str) -> None:
        pass


class PasarelaPagosPort(ABC):
    @abstractmethod
    def cobrar(self, pagador_id: str, monto: Dinero, clave_idempotencia: str) -> str:
        pass

    @abstractmethod
    def reembolsar(self, referencia_pago: str, monto: Dinero) -> None:
        pass


class CacheDisponibilidadPort(ObservadorCalendario, ABC):
    @abstractmethod
    def obtener(self, clave: str) -> list[str] | None:
        pass

    @abstractmethod
    def guardar(self, clave: str, valor: list[str], ttl_segundos: int = 30) -> None:
        pass


class ColaMensajesPort(ABC):
    @abstractmethod
    def publicar(self, topico: str, payload: dict) -> None:
        pass