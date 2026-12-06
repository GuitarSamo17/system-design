from __future__ import annotations
import sqlite3
import threading
from datetime import date, time, datetime
from decimal import Decimal

from dominio.agregados import CalendarioRecurso, Garantia, Solicitante, Reserva
from dominio.composite import NodoEspacio, CanchaDivisible
from dominio.value_objects import (
    RolSolicitante,
    EstadoReserva,
    EstadoGarantia,
    FranjaHoraria,
    Dinero,
    Suspension,
)
from dominio.eventos import ObservadorCalendario
from casos_de_uso.puertos import RepositorioReservasPort, RepositorioGarantiasPort


class RepositorioMemoria(RepositorioReservasPort, RepositorioGarantiasPort):
    def __init__(self):
        self._lock = threading.RLock()
        self._calendarios: dict[str, CalendarioRecurso] = {}
        self._nodos: dict[str, NodoEspacio] = {}
        self._canchas_divisibles: dict[str, CanchaDivisible] = {}
        self._solicitantes: dict[str, Solicitante] = {}
        self._garantias: dict[str, Garantia] = {}
        self._obs_globales: list[tuple[ObservadorCalendario, set[str]]] = []

    def registrar_observadores_globales(self, observadores: list[tuple[ObservadorCalendario, set[str]]]) -> None:
        self._obs_globales = observadores
        for cal in self._calendarios.values():
            for obs, evs in observadores:
                cal.suscribir(obs, evs)

    def registrar_nodo(self, nodo: NodoEspacio) -> None:
        self._nodos[nodo.id] = nodo
        if isinstance(nodo, CanchaDivisible):
            self._canchas_divisibles[nodo.id] = nodo
        for cal in nodo.obtener_calendarios():
            self._calendarios[cal.recurso_id] = cal
            for obs, evs in self._obs_globales:
                cal.suscribir(obs, evs)

    def guardar_calendario(self, calendario: CalendarioRecurso) -> None:
        with self._lock:
            self._calendarios[calendario.recurso_id] = calendario

    def obtener_calendario(self, recurso_id: str) -> CalendarioRecurso:
        return self._calendarios[recurso_id]

    def obtener_calendario_por_reserva(self, reserva_id: str) -> CalendarioRecurso:
        for cal in self._calendarios.values():
            if any(r.id == reserva_id for r in cal.obtener_todas_reservas()):
                return cal
        raise KeyError(f"Reserva {reserva_id} no encontrada.")

    def obtener_nodo(self, nodo_id: str) -> NodoEspacio:
        return self._nodos[nodo_id]

    def obtener_cancha_divisible(self, cancha_id: str) -> CanchaDivisible:
        return self._canchas_divisibles[cancha_id]

    def obtener_solicitante(self, solicitante_id: str) -> Solicitante:
        return self._solicitantes[solicitante_id]

    def guardar_solicitante(self, solicitante: Solicitante) -> None:
        with self._lock:
            self._solicitantes[solicitante.id] = solicitante

    def guardar_garantia(self, garantia: Garantia) -> None:
        with self._lock:
            self._garantias[garantia.reserva_id] = garantia

    def obtener_por_reserva(self, reserva_id: str) -> Garantia | None:
        return self._garantias.get(reserva_id)


class RepositorioSQLite(RepositorioReservasPort, RepositorioGarantiasPort):
    def __init__(self, db_path: str = ":memory:"):
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self._nodos: dict[str, NodoEspacio] = {}
        self._canchas_divisibles: dict[str, CanchaDivisible] = {}
        self._calendarios_cache: dict[str, CalendarioRecurso] = {}
        self._obs_globales: list[tuple[ObservadorCalendario, set[str]]] = []
        self._crear_tablas()

    def _crear_tablas(self) -> None:
        with self.conn:
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS solicitantes (
                    id TEXT PRIMARY KEY, nombre TEXT, rol TEXT, contacto TEXT, campus TEXT,
                    no_shows INTEGER, activa_hasta TEXT
                )"""
            )
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS reservas (
                    id TEXT PRIMARY KEY, recurso_id TEXT, solicitante_id TEXT,
                    fecha TEXT, inicio TEXT, duracion_min INTEGER,
                    estado TEXT, requiere_garantia INTEGER
                )"""
            )
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS garantias (
                    id TEXT PRIMARY KEY, reserva_id TEXT UNIQUE, pagador_id TEXT,
                    monto TEXT, moneda TEXT, estado TEXT
                )"""
            )

    def registrar_observadores_globales(self, observadores: list[tuple[ObservadorCalendario, set[str]]]) -> None:
        self._obs_globales = observadores
        for cal in self._calendarios_cache.values():
            for obs, evs in observadores:
                cal.suscribir(obs, evs)

    def registrar_nodo(self, nodo: NodoEspacio) -> None:
        self._nodos[nodo.id] = nodo
        if isinstance(nodo, CanchaDivisible):
            self._canchas_divisibles[nodo.id] = nodo
        for cal in nodo.obtener_calendarios():
            self._calendarios_cache[cal.recurso_id] = cal
            for obs, evs in self._obs_globales:
                cal.suscribir(obs, evs)

    def guardar_calendario(self, calendario: CalendarioRecurso) -> None:
        with self._lock, self.conn:
            self.conn.execute("DELETE FROM reservas WHERE recurso_id = ?", (calendario.recurso_id,))
            for r in calendario.obtener_todas_reservas():
                self.conn.execute(
                    "INSERT INTO reservas VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        r.id,
                        r.recurso_id,
                        r.solicitante_id,
                        r.franja.fecha.isoformat(),
                        r.franja.inicio.strftime("%H:%M"),
                        r.franja.duracion_min,
                        r.estado.value,
                        int(r.requiere_garantia),
                    ),
                )

    def obtener_calendario(self, recurso_id: str) -> CalendarioRecurso:
        with self._lock:
            cal_base = self._calendarios_cache[recurso_id]
            cur = self.conn.execute("SELECT * FROM reservas WHERE recurso_id = ?", (recurso_id,))
            cal_base._reservas.clear()
            for row in cur.fetchall():
                h, m = map(int, row[4].split(":"))
                franja = FranjaHoraria(date.fromisoformat(row[3]), time(h, m), row[5])
                res = Reserva(
                    row[0], row[1], row[2], franja, EstadoReserva(row[6]), bool(row[7])
                )
                cal_base._reservas[res.id] = res
            return cal_base

    def obtener_calendario_por_reserva(self, reserva_id: str) -> CalendarioRecurso:
        cur = self.conn.execute("SELECT recurso_id FROM reservas WHERE id = ?", (reserva_id,))
        row = cur.fetchone()
        if not row:
            raise KeyError(f"Reserva {reserva_id} no encontrada en SQLite.")
        return self.obtener_calendario(row[0])

    def obtener_nodo(self, nodo_id: str) -> NodoEspacio:
        return self._nodos[nodo_id]

    def obtener_cancha_divisible(self, cancha_id: str) -> CanchaDivisible:
        return self._canchas_divisibles[cancha_id]

    def guardar_solicitante(self, s: Solicitante) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO solicitantes VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    s.id,
                    s.nombre,
                    s.rol.value,
                    s.contacto,
                    s.campus,
                    s.suspension.no_shows_acumulados,
                    s.suspension.activa_hasta.isoformat() if s.suspension.activa_hasta else None,
                ),
            )

    def obtener_solicitante(self, solicitante_id: str) -> Solicitante:
        cur = self.conn.execute("SELECT * FROM solicitantes WHERE id = ?", (solicitante_id,))
        row = cur.fetchone()
        susp = Suspension(row[5], date.fromisoformat(row[6]) if row[6] else None)
        return Solicitante(row[0], row[1], RolSolicitante(row[2]), row[3], row[4], susp)

    def guardar_garantia(self, g: Garantia) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO garantias VALUES (?, ?, ?, ?, ?, ?)",
                (g.id, g.reserva_id, g.pagador_id, str(g.monto.monto), g.monto.moneda, g.estado.value),
            )

    def obtener_por_reserva(self, reserva_id: str) -> Garantia | None:
        cur = self.conn.execute("SELECT * FROM garantias WHERE reserva_id = ?", (reserva_id,))
        row = cur.fetchone()
        if not row:
            return None
        g = Garantia(row[1], row[2], Dinero(Decimal(row[3]), row[4]), datetime.now())
        g.id = row[0]
        g.estado = EstadoGarantia(row[5])
        return g