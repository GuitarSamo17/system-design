from __future__ import annotations
from abc import ABC, abstractmethod
from datetime import datetime
from dominio.value_objects import FranjaHoraria, TipoRecurso, ConflictoReservaError
from dominio.agregados import CalendarioRecurso, Solicitante, Reserva


class NodoEspacio(ABC):
    def __init__(self, nodo_id: str, nombre: str):
        self.id = nodo_id
        self.nombre = nombre

    @abstractmethod
    def consultar_disponibilidad(self, franja: FranjaHoraria) -> list[str]:
        pass

    @abstractmethod
    def obtener_calendarios(self) -> list[CalendarioRecurso]:
        pass


class NodoCompuesto(NodoEspacio):
    def __init__(self, nodo_id: str, nombre: str):
        super().__init__(nodo_id, nombre)
        self._hijos: list[NodoEspacio] = []

    def agregar(self, nodo: NodoEspacio) -> NodoCompuesto:
        self._hijos.append(nodo)
        return self

    def consultar_disponibilidad(self, franja: FranjaHoraria) -> list[str]:
        disponibles: list[str] = []
        for hijo in self._hijos:
            disponibles.extend(hijo.consultar_disponibilidad(franja))
        return disponibles

    def obtener_calendarios(self) -> list[CalendarioRecurso]:
        cals: list[CalendarioRecurso] = []
        for hijo in self._hijos:
            cals.extend(hijo.obtener_calendarios())
        return cals


class RecursoHoja(NodoEspacio):
    def __init__(self, nodo_id: str, nombre: str, calendario: CalendarioRecurso):
        super().__init__(nodo_id, nombre)
        self.calendario = calendario

    def consultar_disponibilidad(self, franja: FranjaHoraria) -> list[str]:
        if self.calendario.esta_libre(franja):
            return [f"{self.id} ({self.nombre})"]
        return []

    def obtener_calendarios(self) -> list[CalendarioRecurso]:
        return [self.calendario]


class CanchaDivisible(NodoEspacio):
    def __init__(self, nodo_id: str, nombre: str):
        super().__init__(nodo_id, nombre)
        self.mitad_a = CalendarioRecurso(f"{nodo_id}-MITAD-A", TipoRecurso.CANCHA)
        self.mitad_b = CalendarioRecurso(f"{nodo_id}-MITAD-B", TipoRecurso.CANCHA)

    def consultar_disponibilidad(self, franja: FranjaHoraria) -> list[str]:
        libres = []
        libre_a = self.mitad_a.esta_libre(franja)
        libre_b = self.mitad_b.esta_libre(franja)
        if libre_a and libre_b:
            libres.append(f"{self.id} ({self.nombre} - Completa y Mitades A/B)")
        elif libre_a:
            libres.append(f"{self.id}-MITAD-A ({self.nombre} - Solo Mitad A)")
        elif libre_b:
            libres.append(f"{self.id}-MITAD-B ({self.nombre} - Solo Mitad B)")
        return libres

    def reservar_completa(
        self, solicitante: Solicitante, franja: FranjaHoraria, ahora: datetime
    ) -> tuple[Reserva, Reserva]:
        if not (self.mitad_a.esta_libre(franja) and self.mitad_b.esta_libre(franja)):
            raise ConflictoReservaError(
                "No se puede reservar la cancha completa: al menos una mitad está ocupada."
            )
        res_a = self.mitad_a.reservar(solicitante, franja, ahora, reserva_id="RES-COMP-A")
        try:
            res_b = self.mitad_b.reservar(solicitante, franja, ahora, reserva_id="RES-COMP-B")
        except Exception:
            self.mitad_a.eliminar_reserva_rollback(res_a.id)
            raise
        return res_a, res_b

    def obtener_calendarios(self) -> list[CalendarioRecurso]:
        return [self.mitad_a, self.mitad_b]