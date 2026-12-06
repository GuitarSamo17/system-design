from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from collections import deque
import uuid

from dominio.value_objects import (
    Dinero,
    FranjaHoraria,
    RolSolicitante,
    TipoRecurso,
    EstadoReserva,
    EstadoOferta,
    EstadoGarantia,
    Suspension,
    PoliticaCancelacion,
    ConflictoReservaError,
    ReglaNegocioError,
    OfertaExpiradaError,
)
from dominio.eventos import EventoCalendario, ObservadorCalendario


@dataclass
class Solicitante:
    id: str
    nombre: str
    rol: RolSolicitante
    contacto: str
    campus: str
    suspension: Suspension = field(default_factory=Suspension)


@dataclass
class Reserva:
    id: str
    recurso_id: str
    solicitante_id: str
    franja: FranjaHoraria
    estado: EstadoReserva = EstadoReserva.CONFIRMADA
    requiere_garantia: bool = False


@dataclass
class OfertaEspera:
    id: str
    recurso_id: str
    franja: FranjaHoraria
    solicitante_id: str
    expira_en: datetime
    estado: EstadoOferta = EstadoOferta.PENDIENTE


class ListaEspera:
    def __init__(self, franja: FranjaHoraria):
        self.franja = franja
        self._cola: deque[str] = deque()
        self.oferta_activa: OfertaEspera | None = None

    def encolar(self, solicitante_id: str) -> int:
        if solicitante_id in self._cola or (
            self.oferta_activa
            and self.oferta_activa.estado == EstadoOferta.PENDIENTE
            and self.oferta_activa.solicitante_id == solicitante_id
        ):
            raise ReglaNegocioError("El estudiante ya está en la lista de espera para esta franja.")
        self._cola.append(solicitante_id)
        return len(self._cola)

    def lanzar_siguiente_oferta(self, recurso_id: str, ahora: datetime) -> OfertaEspera | None:
        if not self._cola:
            self.oferta_activa = None
            return None
        siguiente_id = self._cola.popleft()
        self.oferta_activa = OfertaEspera(
            id=f"OFR-{uuid.uuid4().hex[:6]}",
            recurso_id=recurso_id,
            franja=self.franja,
            solicitante_id=siguiente_id,
            expira_en=ahora + timedelta(minutes=15),
            estado=EstadoOferta.PENDIENTE,
        )
        return self.oferta_activa


class ObservadorListaEspera(ObservadorCalendario):
    def __init__(self, calendario: CalendarioRecurso):
        self._calendario = calendario
        self.ultima_oferta_creada: OfertaEspera | None = None

    def actualizar(self, evento: EventoCalendario) -> None:
        if evento.tipo == "liberada":
            self.ultima_oferta_creada = self._calendario.activar_siguiente_oferta(
                evento.franja, evento.ocurrido_en
            )


class CalendarioRecurso:
    def __init__(self, recurso_id: str, tipo_recurso: TipoRecurso):
        self.recurso_id = recurso_id
        self.tipo_recurso = tipo_recurso
        self._reservas: dict[str, Reserva] = {}
        self._listas_espera: dict[FranjaHoraria, ListaEspera] = {}
        self._observadores: list[tuple[ObservadorCalendario, set[str]]] = []
        self._eventos_pendientes: list[EventoCalendario] = []
        self.avisos_desplazamiento: list[tuple[str, str]] = []
        self._obs_espera = ObservadorListaEspera(self)
        self.suscribir(self._obs_espera, {"liberada"})

    def suscribir(self, observador: ObservadorCalendario, tipos_evento: set[str]) -> None:
        self._observadores.append((observador, tipos_evento))

    def _registrar_evento(self, evento: EventoCalendario) -> None:
        self._eventos_pendientes.append(evento)

    def despachar_eventos_post_persistencia(self) -> None:
        while self._eventos_pendientes:
            evento = self._eventos_pendientes.pop(0)
            for obs, tipos in self._observadores:
                if evento.tipo in tipos:
                    obs.actualizar(evento)

    def obtener_reservas_activas(self) -> list[Reserva]:
        return [
            Reserva(r.id, r.recurso_id, r.solicitante_id, r.franja, r.estado, r.requiere_garantia)
            for r in self._reservas.values()
            if r.estado == EstadoReserva.CONFIRMADA
        ]

    def obtener_todas_reservas(self) -> list[Reserva]:
        return [
            Reserva(r.id, r.recurso_id, r.solicitante_id, r.franja, r.estado, r.requiere_garantia)
            for r in self._reservas.values()
        ]

    def esta_libre(self, franja: FranjaHoraria) -> bool:
        for r in self._reservas.values():
            if r.estado == EstadoReserva.CONFIRMADA and r.franja.se_solapa_con(franja):
                return False
        return True

    def _validar_granularidad(self, franja: FranjaHoraria) -> None:
        if self.tipo_recurso == TipoRecurso.CANCHA:
            if franja.duracion_min != 60 or franja.inicio.minute != 0:
                raise ReglaNegocioError("Las canchas solo se reservan por horas completas en punto.")

    def _validar_limite_diario(self, solicitante: Solicitante, franja: FranjaHoraria) -> None:
        if solicitante.suspension.esta_suspendido(franja.fecha):
            raise ReglaNegocioError("El solicitante tiene una suspensión activa.")
        activas_dia = sum(
            1
            for r in self._reservas.values()
            if r.estado == EstadoReserva.CONFIRMADA
            and r.solicitante_id == solicitante.id
            and r.franja.fecha == franja.fecha
        )
        if activas_dia >= 2:
            raise ReglaNegocioError(
                f"Límite alcanzado: {solicitante.id} ya tiene 2 reservas en {self.recurso_id} el {franja.fecha}."
            )

    def reservar(
        self,
        solicitante: Solicitante,
        franja: FranjaHoraria,
        ahora: datetime,
        reserva_id: str | None = None,
        notificar: bool = True,
    ) -> Reserva:
        self._validar_granularidad(franja)
        self._validar_limite_diario(solicitante, franja)
        if not self.esta_libre(franja):
            raise ConflictoReservaError(f"Franja ocupada en {self.recurso_id} ({franja.fecha} {franja.inicio}).")

        lista = self._listas_espera.get(franja)
        if lista and lista.oferta_activa and lista.oferta_activa.estado == EstadoOferta.PENDIENTE:
            desplazado = lista.oferta_activa.solicitante_id
            lista.oferta_activa.estado = EstadoOferta.CERRADA_POR_OCUPACION
            self.avisos_desplazamiento.append(
                (desplazado, f"La oferta para {self.recurso_id} ({franja.fecha} {franja.inicio}) ya no está disponible.")
            )
            lista.lanzar_siguiente_oferta(self.recurso_id, ahora)

        req_garantia = (
            self.tipo_recurso == TipoRecurso.CANCHA and solicitante.rol == RolSolicitante.ESTUDIANTE
        )
        nueva = Reserva(
            id=reserva_id or f"RES-{uuid.uuid4().hex[:6]}",
            recurso_id=self.recurso_id,
            solicitante_id=solicitante.id,
            franja=franja,
            estado=EstadoReserva.CONFIRMADA,
            requiere_garantia=req_garantia,
        )
        self._reservas[nueva.id] = nueva

        if notificar:
            self._registrar_evento(EventoCalendario("ocupada", self.recurso_id, franja, ahora))
        return nueva

    def eliminar_reserva_rollback(self, reserva_id: str) -> None:
        self._reservas.pop(reserva_id, None)

    def cancelar(
        self,
        reserva_id: str,
        solicitante: Solicitante,
        politica: PoliticaCancelacion,
        ahora: datetime,
    ) -> Reserva:
        reserva = self._reservas.get(reserva_id)
        if not reserva or reserva.estado != EstadoReserva.CONFIRMADA:
            raise ReglaNegocioError("La reserva no existe o no está activa para cancelarse.")

        desenlace = politica.evaluar_desenlace(reserva.franja, ahora)
        reserva.estado = desenlace
        if desenlace == EstadoReserva.NO_SHOW:
            solicitante.suspension = solicitante.suspension.registrar_no_show(reserva.franja.fecha)

        self._registrar_evento(EventoCalendario("liberada", self.recurso_id, reserva.franja, ahora))
        return reserva

    def unirse_lista_espera(self, solicitante: Solicitante, franja: FranjaHoraria) -> int:
        if self.esta_libre(franja):
            raise ReglaNegocioError("La franja está libre; puede reservarse directamente.")
        self._validar_limite_diario(solicitante, franja)
        lista = self._listas_espera.setdefault(franja, ListaEspera(franja))
        return lista.encolar(solicitante.id)

    def activar_siguiente_oferta(self, franja: FranjaHoraria, ahora: datetime) -> OfertaEspera | None:
        lista = self._listas_espera.get(franja)
        if not lista:
            return None
        return lista.lanzar_siguiente_oferta(self.recurso_id, ahora)

    def verificar_expiraciones(self, ahora: datetime) -> list[OfertaEspera]:
        nuevas_ofertas = []
        for franja, lista in self._listas_espera.items():
            oferta = lista.oferta_activa
            if oferta and oferta.estado == EstadoOferta.PENDIENTE and ahora > oferta.expira_en:
                oferta.estado = EstadoOferta.EXPIRADA
                siguiente = lista.lanzar_siguiente_oferta(self.recurso_id, ahora)
                if siguiente:
                    nuevas_ofertas.append(siguiente)
        return nuevas_ofertas

    def aceptar_oferta(
        self, oferta_id: str, solicitante: Solicitante, ahora: datetime
    ) -> Reserva:
        for franja, lista in self._listas_espera.items():
            oferta = lista.oferta_activa
            if oferta and oferta.id == oferta_id:
                if oferta.estado != EstadoOferta.PENDIENTE:
                    raise ReglaNegocioError(f"La oferta ya no está disponible (estado: {oferta.estado.value}).")
                if ahora > oferta.expira_en:
                    oferta.estado = EstadoOferta.EXPIRADA
                    lista.lanzar_siguiente_oferta(self.recurso_id, ahora)
                    raise OfertaExpiradaError("La oferta expiró tras 15 minutos y pasó al siguiente en cola.")
                if oferta.solicitante_id != solicitante.id:
                    raise ReglaNegocioError("La oferta pertenece a otro estudiante.")

                oferta.estado = EstadoOferta.ACEPTADA
                return self.reservar(solicitante, franja, ahora)
        raise ReglaNegocioError("Oferta no encontrada.")


@dataclass
class MovimientoContable:
    id: str
    tipo: str
    monto: Dinero
    fecha: datetime


class Garantia:
    def __init__(self, reserva_id: str, pagador_id: str, monto: Dinero, ahora: datetime):
        self.id = f"GAR-{uuid.uuid4().hex[:6]}"
        self.reserva_id = reserva_id
        self.pagador_id = pagador_id
        self.monto = monto
        self.estado = EstadoGarantia.RETENIDA_ACTIVA
        self.movimientos: list[MovimientoContable] = [
            MovimientoContable(f"MOV-{uuid.uuid4().hex[:6]}", "COBRO_GARANTIA", monto, ahora)
        ]

    def reembolsar(self, ahora: datetime) -> None:
        if self.estado != EstadoGarantia.RETENIDA_ACTIVA:
            return
        self.estado = EstadoGarantia.REEMBOLSADA
        self.movimientos.append(
            MovimientoContable(f"MOV-{uuid.uuid4().hex[:6]}", "REEMBOLSO", self.monto, ahora)
        )

    def retener_por_no_show(self, ahora: datetime) -> None:
        if self.estado != EstadoGarantia.RETENIDA_ACTIVA:
            return
        self.estado = EstadoGarantia.COBRADA_POR_NO_SHOW
        self.movimientos.append(
            MovimientoContable(f"MOV-{uuid.uuid4().hex[:6]}", "RETENCION_NO_SHOW", self.monto, ahora)
        )