from __future__ import annotations
from datetime import date, time
from decimal import Decimal
from dominio.value_objects import (
    FranjaHoraria,
    Dinero,
    ConflictoReservaError,
    ReglaNegocioError,
    OfertaExpiradaError,
)
from casos_de_uso.servicios import (
    ConsultarDisponibilidad,
    CrearReserva,
    CancelarReserva,
    GestionarListaEspera,
)
from casos_de_uso.puertos import RepositorioReservasPort, PasarelaPagosPort
from adaptadores.infraestructura import AlmacenIdempotenciaCompartido


class ServidorAPIStateless:
    def __init__(
        self,
        nombre_instancia: str,
        repo: RepositorioReservasPort,
        cu_disponibilidad: ConsultarDisponibilidad,
        cu_crear: CrearReserva,
        cu_cancelar: CancelarReserva,
        cu_espera: GestionarListaEspera,
        pasarela: PasarelaPagosPort,
        idemp_store: AlmacenIdempotenciaCompartido,
    ):
        self.nombre = nombre_instancia
        self.activa = True
        self.repo = repo
        self.cu_disponibilidad = cu_disponibilidad
        self.cu_crear = cu_crear
        self.cu_cancelar = cu_cancelar
        self.cu_espera = cu_espera
        self.pasarela = pasarela
        self.idemp_store = idemp_store

    def manejar_request(
        self,
        metodo: str,
        ruta: str,
        body: dict | None = None,
        headers: dict | None = None,
    ) -> tuple[int, dict]:
        if not self.activa:
            raise ConnectionError(f"Instancia {self.nombre} caída.")
        body = body or {}
        headers = headers or {}

        try:
            if metodo == "POST" and ruta in ("/v2/reservas", "/v2/pagos"):
                ikey = headers.get("Idempotency-Key")
                if ikey:
                    previo = self.idemp_store.obtener(ikey)
                    if previo is not None:
                        prev_body, prev_resp = previo
                        if prev_body != body:
                            return 422, {"error": "Idempotency-Key reutilizada con cuerpo diferente."}
                        return prev_resp

            if metodo == "POST" and ruta == "/v1/reservas":
                franja = FranjaHoraria(
                    date.fromisoformat(body["fecha"]), time(int(body["hora"]), 0), 60
                )
                reservas = self.cu_crear.ejecutar(
                    body["solicitante_id"], body["recurso_id"], franja, f"v1-{body['solicitante_id']}-{body['hora']}"
                )
                return 201, {"version": "v1", "reserva_id": reservas[0].id, "hora": reservas[0].franja.inicio.hour}

            if metodo == "GET" and ruta == "/v1/reservas":
                cal = self.repo.obtener_calendario(body["recurso_id"])
                items = [
                    {"id": r.id, "hora": r.franja.inicio.hour, "estado": r.estado.value}
                    for r in cal.obtener_reservas_activas()
                ]
                return 200, {"version": "v1", "reservas": items}

            if metodo == "GET" and ruta == "/v2/disponibilidad":
                h, m = map(int, body["inicio"].split(":"))
                franja = FranjaHoraria(date.fromisoformat(body["fecha"]), time(h, m), int(body["duracion_min"]))
                libres, hit = self.cu_disponibilidad.ejecutar(body["nodo_id"], franja)
                return 200, {"disponibles": libres, "cache_hit": hit}

            if metodo == "POST" and ruta == "/v2/reservas":
                h, m = map(int, body["inicio"].split(":"))
                franja = FranjaHoraria(date.fromisoformat(body["fecha"]), time(h, m), int(body["duracion_min"]))
                ikey = headers.get("Idempotency-Key", "sin-clave")
                reservas = self.cu_crear.ejecutar(
                    body["solicitante_id"],
                    body["recurso_id"],
                    franja,
                    ikey,
                    cancha_completa=body.get("cancha_completa", False),
                )
                resp = (
                    201,
                    {
                        "version": "v2",
                        "reservas": [
                            {
                                "id": r.id,
                                "inicio": r.franja.inicio.strftime("%H:%M"),
                                "duracion_min": r.franja.duracion_min,
                            }
                            for r in reservas
                        ],
                    },
                )
                if headers.get("Idempotency-Key"):
                    self.idemp_store.guardar(headers["Idempotency-Key"], body, resp)
                return resp

            if metodo == "GET" and ruta == "/v2/reservas":
                cal = self.repo.obtener_calendario(body["recurso_id"])
                items = [
                    {
                        "id": r.id,
                        "inicio": r.franja.inicio.strftime("%H:%M"),
                        "duracion_min": r.franja.duracion_min,
                        "estado": r.estado.value,
                    }
                    for r in cal.obtener_reservas_activas()
                ]
                return 200, {"version": "v2", "reservas": items}

            if metodo == "POST" and ruta == "/v2/pagos":
                ikey = headers["Idempotency-Key"]
                tx = self.pasarela.cobrar(body["pagador_id"], Dinero(Decimal(str(body["monto"])), "USD"), ikey)
                resp = (201, {"transaccion_id": tx, "monto": str(body["monto"])})
                self.idemp_store.guardar(ikey, body, resp)
                return resp

            if metodo == "DELETE" and ruta.startswith("/v2/reservas/"):
                res_id = ruta.split("/")[-1]
                reserva, oferta = self.cu_cancelar.ejecutar(
                    res_id, body["actor_id"], marcar_no_show=body.get("no_show", False)
                )
                return 200, {
                    "reserva_id": reserva.id,
                    "estado": reserva.estado.value,
                    "oferta_id": oferta.id if oferta else None,
                }

            if metodo == "POST" and ruta == "/v2/lista-espera":
                h, m = map(int, body["inicio"].split(":"))
                franja = FranjaHoraria(date.fromisoformat(body["fecha"]), time(h, m), int(body["duracion_min"]))
                pos = self.cu_espera.unirse(body["solicitante_id"], body["recurso_id"], franja)
                return 201, {"posicion": pos}

            if metodo == "POST" and ruta.startswith("/v2/ofertas/"):
                oferta_id = ruta.split("/")[-2]
                res = self.cu_espera.aceptar_oferta(
                    body["recurso_id"], oferta_id, body["solicitante_id"], headers.get("Idempotency-Key", "ofr")
                )
                return 201, {"reserva_id": res.id, "estado": res.estado.value}

            return 404, {"error": "Ruta no encontrada"}

        except OfertaExpiradaError as e:
            return 410, {"error": str(e)}
        except (ConflictoReservaError, ReglaNegocioError) as e:
            return 409, {"error": str(e)}