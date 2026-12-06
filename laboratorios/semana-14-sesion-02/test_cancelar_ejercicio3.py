"""Ejercicio 3: las pruebas de cancelar. Sin pruebas de partida: las
escribes tu, decidiendo de que tipo es cada una.

    pytest test_cancelar_ejercicio3.py --durations=0
"""
import pytest
from dominio import puntos_por_cancelar
from repositorio import RepositorioEnMemoria, RepositorioSQLite
from servicio import ServicioDeReservas
from api import ApiDeReservas


@pytest.fixture
def servicio():
    return ServicioDeReservas(RepositorioEnMemoria())


# --- Unitarias (reglas de negocio y dominio) ---

@pytest.mark.parametrize("minutos,esperados", [
    (1440, 0),
    (2000, 0),
    (1439, 1),
    (120, 1),
    (119, 2),
    (0, 2),
])
def test_calculo_puntos_por_cancelar(minutos, esperados):
    assert puntos_por_cancelar(minutos) == esperados


def test_cancelar_elimina_reserva_y_suma_puntos(servicio):
    servicio.reservar("r1", "ana", "2026-11-17")
    servicio.cancelar("r1", 60)

    assert servicio.repositorio.buscar("r1") is None
    assert servicio.repositorio.puntos_de("ana") == 2


def test_cancelar_no_borra_otras_reservas_del_mismo_estudiante(servicio):
    servicio.reservar("r1", "ana", "2026-11-16")
    servicio.reservar("r2", "ana", "2026-11-17")
    servicio.cancelar("r1", 3000)

    assert servicio.repositorio.buscar("r1") is None
    assert servicio.repositorio.buscar("r2") == ("ana", "2026-11-17")


def test_cancelar_reserva_inexistente_lanza_error(servicio):
    with pytest.raises(ValueError, match="reserva desconocida"):
        servicio.cancelar("no-existe", 100)


# --- Integración (API + Servicio + SQLite) ---

def test_api_cancelar_exitoso_devuelve_200():
    repo = RepositorioSQLite(":memory:")
    api = ApiDeReservas(ServicioDeReservas(repo))

    api.manejar({
        "metodo": "POST",
        "ruta": "/reservas",
        "cuerpo": {"id": "r1", "estudiante": "ana", "fecha": "2026-11-17"}
    })

    respuesta = api.manejar({
        "metodo": "DELETE",
        "ruta": "/reservas/r1",
        "cuerpo": {"minutos_de_anticipacion": 120}
    })

    assert respuesta == {"estado": 200, "cuerpo": {}}
    assert repo.puntos_de("ana") == 1
    repo.cerrar()


def test_api_cancelar_inexistente_devuelve_404():
    repo = RepositorioSQLite(":memory:")
    api = ApiDeReservas(ServicioDeReservas(repo))

    respuesta = api.manejar({
        "metodo": "DELETE",
        "ruta": "/reservas/fantasma",
        "cuerpo": {"minutos_de_anticipacion": 120}
    })

    assert respuesta == {"estado": 404, "cuerpo": {"error": "reserva desconocida"}}
    repo.cerrar()