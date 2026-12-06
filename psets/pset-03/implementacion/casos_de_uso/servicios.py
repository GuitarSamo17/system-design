from __future__ import annotations
from decimal import Decimal
from dominio.value_objects import (
    Dinero,
    FranjaHoraria,
    RolSolicitante,
    EstadoReserva,
    PoliticaEstandarEstudiante,
    PoliticaAnulacionAdmin,
    PoliticaNoShow,
)
from dominio.agregados import Reserva, Garantia, OfertaEspera
from casos_de_uso.puertos import (
    RepositorioReservasPort,
    RepositorioGarantiasPort,
    RelojPort,
    PasarelaPagosPort,
    CacheDisponibilidadPort,
    ColaMensajesPort,
)


class ConsultarDisponibilidad:
    def __init__(self, repo: RepositorioReservasPort, cache: CacheDisponibilidadPort):
        self.repo = repo
        self.cache = cache

    def ejecutar(self, nodo_id: str, franja: FranjaHoraria) -> tuple[list[str], bool]:
        clave = f"disp:{nodo_id}:{franja.fecha}:{franja.inicio}:{franja.duracion_min}"
        en_cache = self.cache.obtener(clave)
        if en_cache is not None:
            return en_cache, True

        nodo = self.repo.obtener_nodo(nodo_id)
        disponibles = nodo.consultar_disponibilidad(franja)
        self.cache.guardar(clave, disponibles, ttl_segundos=30)
        return disponibles, False


class CrearReserva:
    def __init__(
        self,
        repo: RepositorioReservasPort,
        repo_garantias: RepositorioGarantiasPort,
        pasarela: PasarelaPagosPort,
        cola: ColaMensajesPort,
        reloj: RelojPort,
    ):
        self.repo = repo
        self.repo_garantias = repo_garantias
        self.pasarela = pasarela
        self.cola = cola
        self.reloj = reloj

    def ejecutar(
        self,
        solicitante_id: str,
        recurso_id: str,
        franja: FranjaHoraria,
        idempotency_key: str,
        cancha_completa: bool = False,
    ) -> list[Reserva]:
        ahora = self.reloj.ahora()
        solicitante = self.repo.obtener_solicitante(solicitante_id)

        if cancha_completa:
            cancha = self.repo.obtener_cancha_divisible(recurso_id)
            res_a, res_b = cancha.reservar_completa(solicitante, franja, ahora)
            self.repo.guardar_calendario(cancha.mitad_a)
            self.repo.guardar_calendario(cancha.mitad_b)
            cancha.mitad_a.despachar_eventos_post_persistencia()
            cancha.mitad_b.despachar_eventos_post_persistencia()
            reservas = [res_a, res_b]
        else:
            calendario = self.repo.obtener_calendario(recurso_id)
            reserva = calendario.reservar(solicitante, franja, ahora)
            self.repo.guardar_calendario(calendario)
            calendario.despachar_eventos_post_persistencia()
            while calendario.avisos_desplazamiento:
                dest_id, msg = calendario.avisos_desplazamiento.pop(0)
                dest = self.repo.obtener_solicitante(dest_id)
                self.cola.publicar(
                    "notificaciones",
                    {"campus": dest.campus, "destinatario": dest.contacto, "mensaje": msg},
                )
            reservas = [reserva]

        for r in reservas:
            if r.requiere_garantia:
                monto = Dinero(Decimal("5.00"), "USD")
                self.pasarela.cobrar(solicitante.id, monto, f"gar-{idempotency_key}-{r.id}")
                garantia = Garantia(r.id, solicitante.id, monto, ahora)
                self.repo_garantias.guardar_garantia(garantia)

            self.cola.publicar(
                "notificaciones",
                {
                    "campus": solicitante.campus,
                    "destinatario": solicitante.contacto,
                    "mensaje": f"Reserva {r.id} confirmada en {r.recurso_id} ({franja.fecha} {franja.inicio}).",
                },
            )
        return reservas


class CancelarReserva:
    def __init__(self, repo: RepositorioReservasPort, cola: ColaMensajesPort, reloj: RelojPort):
        self.repo = repo
        self.cola = cola
        self.reloj = reloj

    def ejecutar(
        self, reserva_id: str, actor_id: str, marcar_no_show: bool = False
    ) -> tuple[Reserva, OfertaEspera | None]:
        ahora = self.reloj.ahora()
        actor = self.repo.obtener_solicitante(actor_id)
        calendario = self.repo.obtener_calendario_por_reserva(reserva_id)

        if marcar_no_show:
            politica = PoliticaNoShow()
        elif actor.rol == RolSolicitante.ADMIN:
            politica = PoliticaAnulacionAdmin()
        else:
            politica = PoliticaEstandarEstudiante()

        reserva_actual = next(r for r in calendario.obtener_todas_reservas() if r.id == reserva_id)
        dueno = self.repo.obtener_solicitante(reserva_actual.solicitante_id)

        calendario._obs_espera.ultima_oferta_creada = None
        reserva = calendario.cancelar(reserva_id, dueno, politica, ahora)
        self.repo.guardar_calendario(calendario)
        self.repo.guardar_solicitante(dueno)
        calendario.despachar_eventos_post_persistencia()
        oferta = calendario._obs_espera.ultima_oferta_creada

        self.cola.publicar(
            "pagos_resolucion",
            {"reserva_id": reserva.id, "desenlace": reserva.estado.value},
        )
        self.cola.publicar(
            "notificaciones",
            {
                "campus": dueno.campus,
                "destinatario": dueno.contacto,
                "mensaje": f"Reserva {reserva.id} pasó a estado {reserva.estado.value}.",
            },
        )
        if oferta:
            titular = self.repo.obtener_solicitante(oferta.solicitante_id)
            self.cola.publicar(
                "notificaciones",
                {
                    "campus": titular.campus,
                    "destinatario": titular.contacto,
                    "mensaje": f"Oferta {oferta.id} disponible por 15 min para {reserva.recurso_id}.",
                },
            )
        return reserva, oferta


class GestionarListaEspera:
    def __init__(
        self,
        repo: RepositorioReservasPort,
        repo_garantias: RepositorioGarantiasPort,
        pasarela: PasarelaPagosPort,
        cola: ColaMensajesPort,
        reloj: RelojPort,
    ):
        self.repo = repo
        self.repo_garantias = repo_garantias
        self.pasarela = pasarela
        self.cola = cola
        self.reloj = reloj

    def unirse(self, solicitante_id: str, recurso_id: str, franja: FranjaHoraria) -> int:
        solicitante = self.repo.obtener_solicitante(solicitante_id)
        calendario = self.repo.obtener_calendario(recurso_id)
        pos = calendario.unirse_lista_espera(solicitante, franja)
        self.repo.guardar_calendario(calendario)
        return pos

    def procesar_expiraciones(self, recurso_id: str) -> list[OfertaEspera]:
        ahora = self.reloj.ahora()
        calendario = self.repo.obtener_calendario(recurso_id)
        nuevas = calendario.verificar_expiraciones(ahora)
        self.repo.guardar_calendario(calendario)
        for of in nuevas:
            titular = self.repo.obtener_solicitante(of.solicitante_id)
            self.cola.publicar(
                "notificaciones",
                {
                    "campus": titular.campus,
                    "destinatario": titular.contacto,
                    "mensaje": f"Oferta {of.id} disponible por 15 min para {recurso_id}.",
                },
            )
        return nuevas

    def aceptar_oferta(
        self, recurso_id: str, oferta_id: str, solicitante_id: str, idempotency_key: str
    ) -> Reserva:
        ahora = self.reloj.ahora()
        solicitante = self.repo.obtener_solicitante(solicitante_id)
        calendario = self.repo.obtener_calendario(recurso_id)
        reserva = calendario.aceptar_oferta(oferta_id, solicitante, ahora)
        self.repo.guardar_calendario(calendario)
        calendario.despachar_eventos_post_persistencia()

        if reserva.requiere_garantia:
            monto = Dinero(Decimal("5.00"), "USD")
            self.pasarela.cobrar(solicitante.id, monto, f"gar-{idempotency_key}")
            self.repo_garantias.guardar_garantia(Garantia(reserva.id, solicitante.id, monto, ahora))

        self.cola.publicar(
            "notificaciones",
            {
                "campus": solicitante.campus,
                "destinatario": solicitante.contacto,
                "mensaje": f"Oferta aceptada: Reserva {reserva.id} confirmada en {recurso_id}.",
            },
        )
        return reserva


class ProcesarResolucionGarantia:
    def __init__(
        self,
        repo_garantias: RepositorioGarantiasPort,
        pasarela: PasarelaPagosPort,
        reloj: RelojPort,
    ):
        self.repo_garantias = repo_garantias
        self.pasarela = pasarela
        self.reloj = reloj

    def ejecutar(self, reserva_id: str, desenlace: str) -> Garantia | None:
        garantia = self.repo_garantias.obtener_por_reserva(reserva_id)
        if not garantia:
            return None
        ahora = self.reloj.ahora()
        if desenlace in (EstadoReserva.CANCELADA_A_TIEMPO.value, EstadoReserva.ANULADA.value):
            garantia.reembolsar(ahora)
            self.pasarela.reembolsar(garantia.id, garantia.monto)
        elif desenlace == EstadoReserva.NO_SHOW.value:
            garantia.retener_por_no_show(ahora)
        self.repo_garantias.guardar_garantia(garantia)
        return garantia