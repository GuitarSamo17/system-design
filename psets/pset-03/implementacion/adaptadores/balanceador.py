from __future__ import annotations
from adaptadores.api_rest import ServidorAPIStateless


class BalanceadorCarga:
    def __init__(self, servidores: list[ServidorAPIStateless]):
        self.servidores = servidores
        self._indice = 0

    def enviar_http(
        self,
        metodo: str,
        ruta: str,
        body: dict | None = None,
        headers: dict | None = None,
    ) -> tuple[int, dict]:
        total = len(self.servidores)
        for _ in range(total):
            servidor = self.servidores[self._indice % total]
            self._indice += 1
            if servidor.activa:
                try:
                    return servidor.manejar_request(metodo, ruta, body, headers)
                except ConnectionError:
                    continue
        return 503, {"error": "No hay servidores saludables disponibles."}