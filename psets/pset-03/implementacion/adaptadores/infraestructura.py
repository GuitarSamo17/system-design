from __future__ import annotations
from datetime import datetime, timedelta
from collections import deque
from dominio.eventos import EventoCalendario
from dominio.value_objects import Dinero
from casos_de_uso.puertos import (
    RelojPort,
    NotificadorPort,
    PasarelaPagosPort,
    CacheDisponibilidadPort,
    ColaMensajesPort,
)


class RelojSimulado(RelojPort):
    def __init__(self, inicio: datetime):
        self._actual = inicio

    def ahora(self) -> datetime:
        return self._actual

    def avanzar_minutos(self, minutos: int) -> None:
        self._actual += timedelta(minutes=minutos)


class CacheDisponibilidadMemoria(CacheDisponibilidadPort):
    def __init__(self, reloj: RelojPort):
        self.reloj = reloj
        self._datos: dict[str, tuple[list[str], datetime]] = {}
        self.hits = 0
        self.misses = 0

    def obtener(self, clave: str) -> list[str] | None:
        entrada = self._datos.get(clave)
        if not entrada:
            self.misses += 1
            return None
        valor, expira = entrada
        if self.reloj.ahora() > expira:
            del self._datos[clave]
            self.misses += 1
            return None
        self.hits += 1
        return valor

    def guardar(self, clave: str, valor: list[str], ttl_segundos: int = 30) -> None:
        self._datos[clave] = (valor, self.reloj.ahora() + timedelta(seconds=ttl_segundos))

    def actualizar(self, evento: EventoCalendario) -> None:
        fecha_str = str(evento.franja.fecha)
        claves_borrar = [k for k in self._datos if fecha_str in k]
        for k in claves_borrar:
            del self._datos[k]


class NotificadorCampus(NotificadorPort):
    def __init__(self, sede: str):
        self.sede = sede
        self.disponible = True
        self.enviados: list[str] = []

    def enviar(self, destinatario: str, mensaje: str) -> None:
        if not self.disponible:
            raise ConnectionError(f"Proveedor de mensajes de {self.sede} caído.")
        registro = f"[{self.sede}] Para {destinatario}: {mensaje}"
        self.enviados.append(registro)
        print(f"    [Notificador] {registro}")


class ColaMensajesSimulada(ColaMensajesPort):
    def __init__(self):
        self._colas: dict[str, deque[dict]] = {"notificaciones": deque(), "pagos_resolucion": deque()}
        self.dlq: list[dict] = []

    def publicar(self, topico: str, payload: dict) -> None:
        self._colas.setdefault(topico, deque()).append({"payload": payload, "intentos": 0})

    def procesar_notificaciones(self, notificadores: dict[str, NotificadorPort]) -> None:
        cola = self._colas["notificaciones"]
        pendientes_ciclo = len(cola)
        for _ in range(pendientes_ciclo):
            item = cola.popleft()
            payload = item["payload"]
            notif = notificadores[payload["campus"]]
            try:
                notif.enviar(payload["destinatario"], payload["mensaje"])
            except Exception as err:
                item["intentos"] += 1
                if item["intentos"] >= 3:
                    self.dlq.append({"payload": payload, "error": str(err)})
                    print(f"    [DLQ] Mensaje movido a cola de mensajes muertos tras 3 intentos: {payload['mensaje']}")
                else:
                    cola.append(item)

    def procesar_pagos(self, procesador_garantia) -> None:
        cola = self._colas["pagos_resolucion"]
        while cola:
            item = cola.popleft()
            p = item["payload"]
            procesador_garantia.ejecutar(p["reserva_id"], p["desenlace"])


class PasarelaPagosSimulada(PasarelaPagosPort):
    def __init__(self):
        self.cargos_realizados: dict[str, dict] = {}
        self.reembolsos: list[str] = []
        self.fallos_red_pendientes = 0

    def cobrar(self, pagador_id: str, monto: Dinero, clave_idempotencia: str) -> str:
        if clave_idempotencia not in self.cargos_realizados:
            self.cargos_realizados[clave_idempotencia] = {
                "pagador": pagador_id,
                "monto": str(monto.monto),
            }
        if self.fallos_red_pendientes > 0:
            self.fallos_red_pendientes -= 1
            raise TimeoutError("Timeout de red: el cobro se ejecutó pero la respuesta se perdió.")
        return f"TX-{clave_idempotencia}"

    def reembolsar(self, referencia_pago: str, monto: Dinero) -> None:
        self.reembolsos.append(f"Reembolso {monto.monto} {monto.moneda} -> {referencia_pago}")


class AlmacenIdempotenciaCompartido:
    def __init__(self):
        self._store: dict[str, tuple[dict, tuple[int, dict]]] = {}

    def obtener(self, key: str) -> tuple[dict, tuple[int, dict]] | None:
        return self._store.get(key)

    def guardar(self, key: str, body: dict, respuesta: tuple[int, dict]) -> None:
        self._store[key] = (dict(body), respuesta)