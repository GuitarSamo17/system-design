from datetime import datetime
from dominio.value_objects import TipoRecurso, RolSolicitante
from dominio.agregados import CalendarioRecurso, Solicitante
from dominio.composite import NodoCompuesto, RecursoHoja, CanchaDivisible
from casos_de_uso.servicios import (
    ConsultarDisponibilidad,
    CrearReserva,
    CancelarReserva,
    GestionarListaEspera,
    ProcesarResolucionGarantia,
)
from adaptadores.repositorios import RepositorioMemoria, RepositorioSQLite
from adaptadores.infraestructura import (
    RelojSimulado,
    CacheDisponibilidadMemoria,
    NotificadorCampus,
    ColaMensajesSimulada,
    PasarelaPagosSimulada,
    AlmacenIdempotenciaCompartido,
)
from adaptadores.api_rest import ServidorAPIStateless
from adaptadores.balanceador import BalanceadorCarga


def construir_sistema(repo):
    reloj = RelojSimulado(datetime(2026, 12, 8, 10, 0))
    cache = CacheDisponibilidadMemoria(reloj)
    cola = ColaMensajesSimulada()
    pasarela = PasarelaPagosSimulada()
    idemp_store = AlmacenIdempotenciaCompartido()

    repo.registrar_observadores_globales([(cache, {"ocupada", "liberada"})])

    campus_norte = NodoCompuesto("CAMPUS-NORTE", "Campus Norte")
    biblioteca = NodoCompuesto("BIB-NORTE", "Biblioteca Central")
    piso_2 = NodoCompuesto("PISO-2", "Piso 2 Biblioteca")
    sala_201 = RecursoHoja("SALA-201", "Sala Estudio 201", CalendarioRecurso("SALA-201", TipoRecurso.SALA_ESTUDIO))
    proyector_1 = RecursoHoja("PROY-01", "Proyector Epson 01", CalendarioRecurso("PROY-01", TipoRecurso.PROYECTOR))
    piso_2.agregar(sala_201).agregar(proyector_1)
    biblioteca.agregar(piso_2)

    complejo = NodoCompuesto("COMPLEJO-DEP", "Complejo Deportivo")
    cancha_principal = CanchaDivisible("CANCHA-PRIN", "Cancha Principal")
    cancha_2 = RecursoHoja("CANCHA-02", "Cancha Auxiliar 2", CalendarioRecurso("CANCHA-02", TipoRecurso.CANCHA))
    balon_1 = RecursoHoja("BALON-01", "Balón Oficial #1", CalendarioRecurso("BALON-01", TipoRecurso.EQUIPO))
    complejo.agregar(cancha_principal).agregar(cancha_2).agregar(balon_1)

    campus_norte.agregar(biblioteca).agregar(complejo)
    for nodo in [campus_norte, biblioteca, piso_2, sala_201, proyector_1, complejo, cancha_principal, cancha_2, balon_1]:
        repo.registrar_nodo(nodo)

    repo.guardar_solicitante(Solicitante("EST-1", "Adrian", RolSolicitante.ESTUDIANTE, "adrian@usfq.edu.ec", "Norte"))
    repo.guardar_solicitante(Solicitante("EST-2", "Camila", RolSolicitante.ESTUDIANTE, "camila@usfq.edu.ec", "Sur"))
    repo.guardar_solicitante(Solicitante("EST-3", "Mateo", RolSolicitante.ESTUDIANTE, "mateo@usfq.edu.ec", "Norte"))
    repo.guardar_solicitante(Solicitante("ADM-1", "Admin", RolSolicitante.ADMIN, "admin@usfq.edu.ec", "Norte"))

    cu_disp = ConsultarDisponibilidad(repo, cache)
    cu_crear = CrearReserva(repo, repo, pasarela, cola, reloj)
    cu_cancelar = CancelarReserva(repo, cola, reloj)
    cu_espera = GestionarListaEspera(repo, repo, pasarela, cola, reloj)
    cu_pagos = ProcesarResolucionGarantia(repo, pasarela, reloj)

    servidores = [
        ServidorAPIStateless(f"API-{i}", repo, cu_disp, cu_crear, cu_cancelar, cu_espera, pasarela, idemp_store)
        for i in (1, 2, 3)
    ]
    lb = BalanceadorCarga(servidores)

    notificadores = {
        "Norte": NotificadorCampus("Norte"),
        "Sur": NotificadorCampus("Sur"),
    }
    return lb, servidores, reloj, cache, cola, pasarela, notificadores, cu_espera, cu_pagos, repo


def ejecutar_escenario_3(lb, fecha):
    for i, hora in enumerate(["08:00", "09:00", "10:00"], start=1):
        code, resp = lb.enviar_http(
            "POST",
            "/v2/reservas",
            {"solicitante_id": "EST-1", "recurso_id": "CANCHA-02", "fecha": fecha, "inicio": hora, "duracion_min": 60},
            {"Idempotency-Key": f"lim-{i}"},
        )
        print(f"  Intento reserva #{i} ({hora}) -> HTTP {code}: {resp}")


def main():
    lb, servidores, reloj, cache, cola, pasarela, notificadores, cu_espera, cu_pagos, repo = construir_sistema(
        RepositorioMemoria()
    )
    fecha = "2026-12-09"

    print("=== ESCENARIO 1: Búsqueda Composite jerárquica (18:00 a 19:00) ===")
    for nivel in ["CAMPUS-NORTE", "BIB-NORTE", "PISO-2", "SALA-201"]:
        code, resp = lb.enviar_http(
            "GET", "/v2/disponibilidad", {"nodo_id": nivel, "fecha": fecha, "inicio": "18:00", "duracion_min": 60}
        )
        print(f"  Nivel {nivel}: {resp['disponibles']}")

    print("\n=== ESCENARIO 2: Cancha divisible (Mitad A ocupada -> Completa rechazada) ===")
    c1, r1 = lb.enviar_http(
        "POST",
        "/v2/reservas",
        {"solicitante_id": "EST-1", "recurso_id": "CANCHA-PRIN-MITAD-A", "fecha": fecha, "inicio": "14:00", "duracion_min": 60},
        {"Idempotency-Key": "mitad-a-1"},
    )
    print(f"  Reserva Mitad A -> HTTP {c1}: {r1}")
    c2, r2 = lb.enviar_http(
        "POST",
        "/v2/reservas",
        {"solicitante_id": "EST-2", "recurso_id": "CANCHA-PRIN", "fecha": fecha, "inicio": "14:00", "duracion_min": 60, "cancha_completa": True},
        {"Idempotency-Key": "comp-1"},
    )
    print(f"  Intento Cancha Completa -> HTTP {c2}: {r2}")

    print("\n=== ESCENARIO 3: Límite máximo de 2 reservas por día en mismo recurso ===")
    ejecutar_escenario_3(lb, fecha)

    print("\n=== ESCENARIO 4: Lista de espera con plazo de 15 min ===")
    _, r_sala = lb.enviar_http(
        "POST",
        "/v2/reservas",
        {"solicitante_id": "EST-1", "recurso_id": "SALA-201", "fecha": fecha, "inicio": "15:00", "duracion_min": 60},
        {"Idempotency-Key": "sala-15"},
    )
    res_sala_id = r_sala["reservas"][0]["id"]
    lb.enviar_http("POST", "/v2/lista-espera", {"solicitante_id": "EST-2", "recurso_id": "SALA-201", "fecha": fecha, "inicio": "15:00", "duracion_min": 60})
    lb.enviar_http("POST", "/v2/lista-espera", {"solicitante_id": "EST-3", "recurso_id": "SALA-201", "fecha": fecha, "inicio": "15:00", "duracion_min": 60})

    _, cancel_resp = lb.enviar_http("DELETE", f"/v2/reservas/{res_sala_id}", {"actor_id": "EST-1"})
    print(f"  Reserva cancelada -> Oferta lanzada a EST-2: {cancel_resp['oferta_id']}")

    reloj.avanzar_minutos(16)
    nuevas_ofertas = cu_espera.procesar_expiraciones("SALA-201")
    oferta_est3 = nuevas_ofertas[0].id
    print(f"  Tras 16 min, oferta de EST-2 expiró -> Nueva oferta para EST-3: {oferta_est3}")

    c_acep, r_acep = lb.enviar_http(
        "POST", f"/v2/ofertas/{oferta_est3}/aceptar", {"recurso_id": "SALA-201", "solicitante_id": "EST-3"}, {"Idempotency-Key": "acep-3"}
    )
    print(f"  EST-3 acepta a tiempo -> HTTP {c_acep}: {r_acep} (sin aviso de no disponible)")

    print("\n=== ESCENARIO 5: Caché (50 consultas + invalidación por evento) ===")
    cache.hits, cache.misses = 0, 0
    for _ in range(50):
        lb.enviar_http("GET", "/v2/disponibilidad", {"nodo_id": "SALA-201", "fecha": fecha, "inicio": "17:00", "duracion_min": 60})
    print(f"  50 consultas -> Llegaron al repositorio (misses): {cache.misses}, desde caché (hits): {cache.hits}")
    lb.enviar_http(
        "POST",
        "/v2/reservas",
        {"solicitante_id": "EST-2", "recurso_id": "SALA-201", "fecha": fecha, "inicio": "17:00", "duracion_min": 60},
        {"Idempotency-Key": "inv-cache"},
    )
    _, post_inv = lb.enviar_http("GET", "/v2/disponibilidad", {"nodo_id": "SALA-201", "fecha": fecha, "inicio": "17:00", "duracion_min": 60})
    print(f"  Consulta tras reserva (caché invalidada): disponibles={post_inv['disponibles']}, cache_hit={post_inv['cache_hit']}")

    print("\n=== ESCENARIO 6: Cola de mensajes con proveedor Sur caído + DLQ ===")
    cola._colas["notificaciones"].clear()
    notificadores["Sur"].disponible = False
    lb.enviar_http(
        "POST",
        "/v2/reservas",
        {"solicitante_id": "EST-2", "recurso_id": "PROY-01", "fecha": fecha, "inicio": "11:00", "duracion_min": 30},
        {"Idempotency-Key": "sur-1"},
    )
    cola.procesar_notificaciones(notificadores)
    print(f"  Con Sur caído, reserva confirmada y mensaje sigue en cola: {len(cola._colas['notificaciones'])} pendiente(s)")
    notificadores["Sur"].disponible = True
    cola.procesar_notificaciones(notificadores)

    notificadores["Sur"].disponible = False
    cola.publicar("notificaciones", {"campus": "Sur", "destinatario": "camila@usfq.edu.ec", "mensaje": "Aviso crítico"})
    for _ in range(3):
        cola.procesar_notificaciones(notificadores)
    print(f"  Mensajes en DLQ tras 3 fallos: {len(cola.dlq)}")

    print("\n=== ESCENARIO 7: Idempotencia en pasarela de pagos + 422 ===")
    pasarela.fallos_red_pendientes = 2
    for intento in range(1, 4):
        try:
            c_p, r_p = lb.enviar_http("POST", "/v2/pagos", {"pagador_id": "EST-1", "monto": 5}, {"Idempotency-Key": "pay-77"})
            print(f"  Reintento #{intento} exitoso -> HTTP {c_p}: {r_p}")
        except TimeoutError as e:
            print(f"  Reintento #{intento} perdió respuesta en red: {e}")
    print(f"  Total de cargos reales en pasarela para 'pay-77': {sum(1 for k in pasarela.cargos_realizados if k == 'pay-77')}")
    c_422, r_422 = lb.enviar_http("POST", "/v2/pagos", {"pagador_id": "EST-1", "monto": 10}, {"Idempotency-Key": "pay-77"})
    print(f"  Misma clave con otro monto -> HTTP {c_422}: {r_422}")

    print("\n=== ESCENARIO 8: Garantía con reembolso a tiempo y retención por no-show ===")
    _, r_gar1 = lb.enviar_http(
        "POST",
        "/v2/reservas",
        {"solicitante_id": "EST-2", "recurso_id": "CANCHA-02", "fecha": "2026-12-10", "inicio": "10:00", "duracion_min": 60},
        {"Idempotency-Key": "gar-reemb"},
    )
    id_g1 = r_gar1["reservas"][0]["id"]
    lb.enviar_http("DELETE", f"/v2/reservas/{id_g1}", {"actor_id": "EST-2"})
    cola.procesar_pagos(cu_pagos)
    print(f"  Garantía {id_g1} tras cancelación a tiempo: {repo.obtener_por_reserva(id_g1).estado.value}")

    _, r_gar2 = lb.enviar_http(
        "POST",
        "/v2/reservas",
        {"solicitante_id": "EST-2", "recurso_id": "CANCHA-02", "fecha": "2026-12-10", "inicio": "12:00", "duracion_min": 60},
        {"Idempotency-Key": "gar-noshow"},
    )
    id_g2 = r_gar2["reservas"][0]["id"]
    lb.enviar_http("DELETE", f"/v2/reservas/{id_g2}", {"actor_id": "ADM-1", "no_show": True})
    cola.procesar_pagos(cu_pagos)
    print(f"  Garantía {id_g2} tras no-show: {repo.obtener_por_reserva(id_g2).estado.value}")

    print("\n=== ESCENARIO 9: Interoperabilidad API /v1/ y /v2/ ===")
    lb.enviar_http("POST", "/v1/reservas", {"solicitante_id": "EST-3", "recurso_id": "SALA-201", "fecha": "2026-12-11", "hora": 18})
    lb.enviar_http(
        "POST",
        "/v2/reservas",
        {"solicitante_id": "EST-1", "recurso_id": "SALA-201", "fecha": "2026-12-11", "inicio": "19:30", "duracion_min": 90},
        {"Idempotency-Key": "v2-90m"},
    )
    _, vista_v1 = lb.enviar_http("GET", "/v1/reservas", {"recurso_id": "SALA-201"})
    _, vista_v2 = lb.enviar_http("GET", "/v2/reservas", {"recurso_id": "SALA-201"})
    print(f"  Lectura desde /v1/: {vista_v1['reservas']}")
    print(f"  Lectura desde /v2/: {vista_v2['reservas']}")

    print("\n=== ESCENARIO 10: Caída de instancia API-1 durante reintento ===")
    lb.enviar_http("POST", "/v2/pagos", {"pagador_id": "EST-3", "monto": 5}, {"Idempotency-Key": "failover-pay"})
    servidores[0].activa = False
    c_fo, r_fo = lb.enviar_http("POST", "/v2/pagos", {"pagador_id": "EST-3", "monto": 5}, {"Idempotency-Key": "failover-pay"})
    print(f"  API-1 caída -> Reintento atendido por otra instancia sin doble cobro -> HTTP {c_fo}: {r_fo}")

    print("\n=== ESCENARIO 11: Mismo escenario 3 en Memoria vs SQLite ===")
    print("  [Ejecución con RepositorioSQLite]:")
    lb_sql, *_ = construir_sistema(RepositorioSQLite())
    ejecutar_escenario_3(lb_sql, fecha)


if __name__ == "__main__":
    main()