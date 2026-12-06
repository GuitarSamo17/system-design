"""Ejercicio 1: la misma cobertura, en la base de la piramide. Empieza
vacio: se escribe en vivo.

Por cada prueba de punta a punta de test_suite_heredada.py que se pueda
bajar de nivel, una prueba unitaria del servicio (con RepositorioEnMemoria)
o una de integracion (con RepositorioSQLite o con la API), y una sola
prueba de punta a punta que recorra el camino completo.

    pytest test_rapidas_ejercicio1.py --durations=0
"""
import pytest
from dominio import puntos_por_cancelar, semana_de
from repositorio import RepositorioEnMemoria, RepositorioSQLite
from servicio import ServicioDeReservas
from api import ApiDeReservas
from entorno_e2e import NavegadorSimulado


@pytest.fixture
def servicio():
    return ServicioDeReservas(repositorio=RepositorioEnMemoria())


# --- Unitarias ---

def test_la_semana_va_de_lunes_a_domingo():
    assert semana_de("2026-11-16") == semana_de("2026-11-22")
    assert semana_de("2026-11-22") != semana_de("2026-11-23")


def test_los_tramos_de_puntos():
    assert puntos_por_cancelar(1440) == 0
    assert puntos_por_cancelar(120) == 1
    assert puntos_por_cancelar(119) == 2


def test_cuarta_reserva_se_rechaza(servicio):
    servicio.reservar('r1', 'pedro', '2026-11-26')
    servicio.reservar('r2', 'pedro', '2026-11-27')
    servicio.reservar('r3', 'pedro', '2026-11-28')

    with pytest.raises(ValueError, match='cupo semanal agotado'):
        servicio.reservar('r4', 'pedro', '2026-11-29')


def test_cuarta_reserva_diferente_semana_aceptada(servicio):
    servicio.reservar('r1', 'pedro', '2026-11-26')
    servicio.reservar('r2', 'pedro', '2026-11-27')
    servicio.reservar('r3', 'pedro', '2026-11-28')
    servicio.reservar('r4', 'pedro', '2026-11-30')
    assert servicio.repositorio.buscar('r4') == ('pedro', '2026-11-30')


def test_el_cupo_es_de_cada_estudiante(servicio):
    servicio.reservar('r1', 'ana', '2026-11-16')
    servicio.reservar('r2', 'ana', '2026-11-17')
    servicio.reservar('r3', 'ana', '2026-11-18')
    servicio.reservar('r4', 'beto', '2026-11-18')
    assert servicio.repositorio.buscar('r4') == ('beto', '2026-11-18')


def test_cancelar_tarde_y_con_tiempo_puntos(servicio):
    servicio.reservar('r1', 'ana', '2026-11-17')
    servicio.cancelar('r1', 30)
    assert servicio.repositorio.puntos_de('ana') == 2

    servicio.reservar('r2', 'beto', '2026-11-17')
    servicio.cancelar('r2', 3000)
    assert servicio.repositorio.puntos_de('beto') == 0


def test_tres_puntos_bloquean(servicio):
    servicio.reservar('r1', 'ana', '2026-11-17')
    servicio.cancelar('r1', 30)
    servicio.reservar('r2', 'ana', '2026-11-18')
    servicio.cancelar('r2', 600)

    with pytest.raises(ValueError, match='estudiante bloqueado'):
        servicio.reservar('r3', 'ana', '2026-11-19')


def test_cancelar_libera_el_cupo(servicio):
    servicio.reservar('r1', 'ana', '2026-11-16')
    servicio.reservar('r2', 'ana', '2026-11-17')
    servicio.reservar('r3', 'ana', '2026-11-18')
    servicio.cancelar('r3', 3000)
    servicio.reservar('r4', 'ana', '2026-11-19')
    assert servicio.repositorio.buscar('r4') == ('ana', '2026-11-19')


# --- Integración ---

def test_api_cancelar_desconocido_404():
    repo = RepositorioSQLite(':memory:')
    api = ApiDeReservas(servicio=ServicioDeReservas(repo))

    respuesta = api.manejar({
        'metodo': 'DELETE',
        'ruta': '/reservas/reserva-inexistente',
        'cuerpo': {
            'minutos_de_anticipacion': 90
        }
    })

    assert respuesta['estado'] == 404
    repo.cerrar()


# --- E2E ---

def test_reservar_cancelar_ver_puntos():
    navegador = NavegadorSimulado()
    navegador.iniciar_sesion('pedro')

    assert navegador.reservar('r1', '2026-11-26')['estado'] == 201