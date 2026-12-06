# PSet 3: ReservaU a Escala - Decisiones de Arquitectura, Escalabilidad y Diseño

Este documento detalla la evolución de ReservaU hacia una arquitectura distribuida, separada por Bounded Contexts (Reservas, Pagos y Notificaciones) y organizada bajo Arquitectura Hexagonal.

## 1. ¿Qué pasó con la Facade del PSet 2?

En el PSet 2, la clase `FachadaReservas` centralizaba todas las operaciones (crear reserva, cancelar, consultar disponibilidad, validar reglas de negocio y coordinar notificadores) en un único punto de entrada.

Al migrar a Arquitectura Hexagonal y separar el sistema en Bounded Contexts en el PSet 3, la Facade desapareció y sus responsabilidades se repartieron en tres capas sin estado:

1. Adaptadores de entrada (`adaptadores/api_rest.py`): Los controladores REST `/v1/` y `/v2/` reciben las solicitudes HTTP, revisan la cabecera `Idempotency-Key` en el almacén compartido y traducen los datos de entrada hacia los casos de uso.
2. Casos de uso (`casos_de_uso/servicios.py`): Cada operación pasó a ser un caso de uso independiente (`CrearReserva`, `CancelarReserva`, `ConsultarDisponibilidad`, `GestionarListaEspera`, `ProcesarResolucionGarantia`) que coordina los puertos sin conocer detalles de infraestructura.
3. Agregados de dominio (`dominio/agregados.py` y `dominio/composite.py`): Las reglas de negocio (no solapamiento, límite de 2 reservas por día, cancha divisible todo o nada y ventana de 15 minutos de lista de espera) pasaron de la fachada al interior de `CalendarioRecurso` y `CanchaDivisible`.

## 2. Estimación de Tráfico y Capacidad de Servidores

Datos del enunciado:
- Usuarios activos en la hora pico de inscripciones (7:00 a 8:00): 12,000 estudiantes.
- Consultas de disponibilidad por estudiante: 20 consultas.
- Reservas promedio por estudiante: 1.5 reservas.
- Concentración en el minuto pico: 10% del tráfico total de la hora.
- Capacidad máxima por servidor de aplicación: 500 req/s.

Cálculo:

1. Total de solicitudes en la hora pico (7:00 - 8:00):
   $$\text{Solicitudes por estudiante} = 20 + 1.5 = 21.5\text{ solicitudes}$$
   $$\text{Total en la hora} = 12{,}000 \times 21.5 = 258{,}000\text{ solicitudes}$$

2. Solicitudes por segundo (RPS) en el minuto pico:
   $$\text{Solicitudes en el minuto pico} = 258{,}000 \times 0.10 = 25{,}800\text{ solicitudes/min}$$
   $$\text{RPS pico} = \frac{25{,}800}{60\text{ s}} = 430\text{ req/s}$$

3. Número de servidores necesarios tolerando la caída de 1 nodo (N + 1):
   - Con 1 solo servidor (500 req/s), si ese nodo se cae (como pasó a las 7:12), el servicio queda completamente fuera.
   - Con 2 servidores, si uno cae, el otro quedaría trabajando al 86% de su capacidad (430 / 500), con muy poco margen frente a picos repentinos o pausas de garbage collection.
   - Decisión: Levantar 3 servidores de aplicación activos detrás del balanceador de carga. Si 1 servidor falla, los 2 restantes suman 1,000 req/s de capacidad (43% de uso frente a los 430 req/s pico), absorbiendo el tráfico sin caerse.

## 3. Estrategia de Balanceo de Carga

- Algoritmo elegido: Round-Robin con health checks activos cada 5 segundos. Todos los servidores de aplicación son sin estado (stateless) y tienen las mismas capacidades, por lo que Round-Robin reparte las peticiones de manera pareja sin añadir complejidad extra al balanceador.
- ¿Qué pasa si se cae el balanceador y cómo evitar que sea un punto único de falla?
  Si hay un solo balanceador y se cae, los estudiantes no pueden llegar a ninguno de los 3 servidores aunque estén sanos. Para evitarlo se usa una configuración Activo-Pasivo con una IP flotante (VRRP / Keepalived) y monitoreo mutuo (heartbeat): si el balanceador principal deja de responder, el secundario toma la IP virtual automáticamente.

## 4. Particionamiento (Sharding) de la Base de Datos

- Clave de partición elegida: `recurso_id` (identificador de la cancha, sala de estudio, proyector o equipo).
- Justificación por distribución de carga:
  Todas las validaciones críticas de escritura (no solapamiento, máximo 2 reservas al día en ese recurso y gestión de la lista de espera) ocurren sobre un mismo `CalendarioRecurso`. Particionar por `recurso_id` asegura que cada reserva se resuelva dentro de un único shard sin necesitar transacciones distribuidas entre nodos. Usando consistent hashing sobre `recurso_id`, los recursos de las distintas instalaciones se reparten de forma equilibrada entre los shards.
- Comportamiento de las 3 consultas frecuentes:
  1. Disponibilidad de un recurso en una fecha: Va a 1 solo shard (directo al shard dueño de `recurso_id` cuando hay cache miss).
  2. "Mis reservas" de un estudiante: Scatter-gather (consulta en paralelo a los shards filtrando por `solicitante_id`). Como tiene mucho menos tráfico que la consulta de disponibilidad, este costo es manejable.
  3. Reporte semanal de ocupación por sede: Scatter-gather sobre los shards, ejecutado contra una réplica de lectura para no afectar el rendimiento de las inscripciones.
- ¿Qué pasa cuando se suman las dos sedes nuevas el próximo año?
  Con consistent hashing sobre `recurso_id`, los recursos de las dos sedes nuevas se distribuyen automáticamente entre los shards actuales o los nuevos shards que se agreguen al anillo, moviendo solo una fracción mínima de llaves sin detener el servicio ni cambiar el código.

## 5. Réplicas de Lectura y Consistencia (Read-Your-Writes)

| Operación / Consulta | Fuente de Lectura | Justificación |
| :--- | :--- | :--- |
| Verificación previa a confirmar reserva | BD Primaria | Obligatorio por RNF-07: nunca se decide una reserva usando caché ni réplicas asíncronas, porque el retraso de replicación (replication lag) permitiría dobles reservas o superar el límite de 2 por día. |
| Disponibilidad de un recurso en fecha | Caché -> Réplica de lectura | Tolera un desfase corto (TTL 30s) con invalidación por evento y libera a la primaria de la mayor parte de las lecturas. |
| "Mis reservas" de un estudiante | Réplica (con Read-Your-Writes) | Consulta de historial personal de 5 años que no necesita bloquear la base primaria. |
| Reporte semanal de ocupación por sede | Réplica de lectura | Consulta pesada de agregación semanal; aislarla en una réplica evita ralentizar las reservas en hora pico. |

- ¿Cómo garantizar que un estudiante vea su propia reserva justo después de hacerla?
  Primero, la respuesta `201 Created` del `POST /v2/reservas` devuelve los datos completos de la reserva creada para que la app la muestre de inmediato. Segundo, si el cliente hace un `GET` justo después de reservar, se redirige durante una ventana de 5 segundos (usando un token de sesión/versión de escritura) hacia la BD Primaria, y pasado ese tiempo vuelve a leer de las réplicas.

## 6. Estrategia de Caché y CDN

- ¿Qué se cachea, con qué estrategia y TTL?
  Se cachean las respuestas de disponibilidad (`disp:{nodo_id}:{fecha}:{inicio}:{duracion}`) aplicando Cache-Aside con un TTL de 30 segundos.
- ¿Por qué invalidar por evento además de usar TTL?
  El TTL de 30 segundos sirve como respaldo en caso de que falle alguna notificación. Pero en la hora pico, mostrar una franja como libre durante 30 segundos después de haberse ocupado provocaría muchos rechazos (409 Conflict). Al suscribir la caché como Observer de `CalendarioRecurso` para los eventos `ocupada` y `liberada`, la entrada se borra al instante tras cada cambio real.
- ¿Qué sirve el CDN y por qué no la caché de aplicación?
  El CDN sirve las fotos de los espacios y los mapas de los edificios. Son archivos estáticos pesados que no cambian por usuario; entregarlos desde el CDN evita gastar memoria RAM de Redis y ancho de banda de los servidores de aplicación.

## 7. Distribución de Eventos: ¿Observer en Proceso o Cola de Mensajes?

| Evento | Mecanismo | Justificación |
| :--- | :--- | :--- |
| FranjaOcupada / FranjaLiberada -> Invalidación de caché | Observer (en proceso) | Se ejecuta inmediatamente después de guardar el agregado para reducir al mínimo los datos viejos. Si falla puntualmentente, el TTL de 30s limpia la entrada. |
| FranjaLiberada -> Oferta a lista de espera | Observer (en proceso / transaccional) | Ocurre dentro del mismo agregado `CalendarioRecurso` y mismo shard, manteniendo atómica la asignación del turno de 15 minutos al siguiente estudiante. |
| ReservaFinalizada -> Reembolso/Retención en Pagos | Cola de mensajes | Cruza entre Bounded Contexts (Reservas hacia Pagos). Si Pagos o la pasarela externa están caídos o lentos, el mensaje queda guardado en la cola y se procesa luego sin bloquear la cancelación. |
| NotificacionEstudiante -> SMS / Email | Cola de mensajes + DLQ | Los proveedores de SMS/Email son inestables (como pasó en Campus Sur). La cola desacopla la reserva del envío externo y reintenta 3 veces antes de mandar el mensaje a la Dead-Letter Queue (DLQ). |

## 8. Contrato REST (/v1/ y /v2/)

¿Qué cambio entre versiones obligó a crear `/v2/`?
La versión vieja de la app (`/v1/`) enviaba solo una hora entera (`"hora": 18`) asumiendo bloques fijos de 60 minutos. Al agregar salas de estudio y proyectores con bloques de 30, 60 o 90 minutos que pueden empezar en punto (`:00`) o a la media hora (`:30`), el formato cambió a `"inicio": "18:30"` y `"duracion_min": 90`, además de añadir la cabecera `Idempotency-Key`. Mantener `/v1/` permite que los estudiantes que no actualicen la app sigan reservando hasta fin de semestre.

| Método | Ruta | Cuerpo / Parámetros | Respuestas Posibles (Código) | Idempotente |
| :--- | :--- | :--- | :--- | :--- |
| POST | `/v1/reservas` | `{solicitante_id, recurso_id, fecha, hora}` | 201 Created, 409 Conflict | No |
| GET | `/v1/reservas` | `?recurso_id=...` | 200 OK, 404 Not Found | Sí |
| GET | `/v2/disponibilidad` | `?nodo_id=...&fecha=...&inicio=...&duracion_min=...` | 200 OK, 404 Not Found | Sí |
| POST | `/v2/reservas` | Header `Idempotency-Key`; Body `{solicitante_id, recurso_id, fecha, inicio, duracion_min, cancha_completa?}` | 201 Created, 402 Payment Required, 409 Conflict, 422 Unprocessable Entity | Sí (con Idempotency-Key) |
| GET | `/v2/reservas` | `?recurso_id=...` | 200 OK, 404 Not Found | Sí |
| DELETE | `/v2/reservas/{id}` | `{actor_id, no_show?}` | 200 OK, 409 Conflict | Sí |
| POST | `/v2/lista-espera` | `{solicitante_id, recurso_id, fecha, inicio, duracion_min}` | 201 Created, 409 Conflict | No |
| POST | `/v2/ofertas/{id}/aceptar` | Header `Idempotency-Key`; Body `{recurso_id, solicitante_id}` | 201 Created, 409 Conflict, 410 Gone, 422 Unprocessable Entity | Sí (con Idempotency-Key) |
| POST | `/v2/pagos` | Header `Idempotency-Key`; Body `{pagador_id, monto}` | 201 Created, 422 Unprocessable Entity | Sí (con Idempotency-Key) |

## 9. Tabla de Decisiones de Arquitectura y Diseño

| Decisión | Requerimiento que la justifica | Alternativa que descartaste | Qué se rompe sin ella | Clases y métodos |
| :--- | :--- | :--- | :--- | :--- |
| Arquitectura Hexagonal | RNF-08, RF-12 (migrar de memoria a BD y cambiar proveedor SMS sin tocar negocio) | Arquitectura en capas acoplada directamente a SQLite o librerías externas | Cambiar la base de datos o la pasarela obligaría a reescribir reglas de negocio | `dominio/*`, `casos_de_uso/puertos.py`, `adaptadores/repositorios.py` (`RepositorioMemoria`, `RepositorioSQLite`) |
| Agregado `CalendarioRecurso` | RF-18, RF-19, RF-20, RNF-01, RNF-03 (máx. 2 reservas/día, no solapamiento, espera 15m) | Validar conteos y disponibilidad en el caso de uso o controlador | Condiciones de carrera permitirían que un estudiante saque 3 reservas simultáneas desde dos teléfonos | `CalendarioRecurso.reservar()`, `cancelar()`, `aceptar_oferta()`, `unirse_lista_espera()` |
| Agregado `Garantia` (Pagos) | RF-21 (contabilidad separada de Finanzas, garantía de $5 USD) | Guardar el estado del pago dentro de la clase `Reserva` | Reservas quedaría acoplado a Finanzas y podría alterar registros contables | `Garantia.reembolsar()`, `retener_por_no_show()`, `ProcesarResolucionGarantia.ejecutar()` |
| Patrón Composite | RF-16 (búsqueda unificada en campus, edificio, piso, ala, sala y cancha divisible) | Consultas con `isinstance` o consultas rígidas por nivel fijo | Agregar alas en la biblioteca obligaría a reescribir la lógica de búsqueda | `NodoEspacio.consultar_disponibilidad()`, `NodoCompuesto`, `RecursoHoja`, `CanchaDivisible.reservar_completa()` |
| Patrón Observer | RF-20, RNF-06 (invalidar caché y activar lista de espera tras cambios) | Llamar manualmente a la caché y a la lista de espera desde cada operación | La caché mostraría datos viejos hasta vencer el TTL y el dominio dependería de infraestructura | `CalendarioRecurso.suscribir()`, `despachar_eventos_post_persistencia()`, `CacheDisponibilidadMemoria.actualizar()`, `ObservadorListaEspera.actualizar()` |
| Caché (Cache-Aside + TTL) | RNF-04, RNF-06 (soportar 20 consultas por estudiante en hora pico) | Consultar siempre la base de datos primaria en cada búsqueda | La base primaria se saturaría con las 240,000 consultas de disponibilidad de la hora pico | `ConsultarDisponibilidad.ejecutar()`, `CacheDisponibilidadMemoria.obtener()`, `guardar()` |
| Cola de mensajes + DLQ | RNF-05, RF-21 (desacoplar SMS caído y enviar resultados de cancelación a Pagos) | Llamadas síncronas al proveedor SMS y a Pagos durante la reserva | Una caída del proveedor SMS de Campus Sur haría fallar las reservas y perdería avisos | `ColaMensajesSimulada.publicar()`, `procesar_notificaciones()`, `procesar_pagos()` |
| Idempotencia compartida | RNF-02 (evitar triple cobro por reintentos de red) | Guardar claves en memoria local de cada instancia o no validar reintentos | Reintentos de red o entre instancias cobrarían varias veces la misma garantía | `AlmacenIdempotenciaCompartido`, `ServidorAPIStateless.manejar_request()`, `PasarelaPagosSimulada.cobrar()` |
| Versionado API (`/v1/` y `/v2/`) | RF-22 (convivencia de app vieja `"hora": 18` y app nueva `"inicio"` + `"duracion_min"`) | Modificar `/v1/` obligando a todos a actualizar de inmediato | La mitad de los estudiantes no podría usar la app durante el semestre | `ServidorAPIStateless.manejar_request()` (`/v1/reservas`, `/v2/reservas`) |
| Balanceo + Servidores Stateless | RNF-04 (atender 430 req/s pico y tolerar caída de un servidor) | Servidor único guardando estado en memoria local (`self`) | Si cae un servidor se cae todo el sistema y se pierden claves en curso | `BalanceadorCarga.enviar_http()`, `ServidorAPIStateless` |
| Clave de partición (`recurso_id`) | Crecimiento a 4 sedes e historial de 5 años | Particionar por `fecha` (cuellos de botella en días de inscripción) o `estudiante_id` | Validar solapamientos en un mismo recurso requeriría transacciones distribuidas | Justificado en sección 4 (Sharding por `recurso_id`) |
| Réplicas de lectura + Read-Your-Writes | RNF-07 (reportes semanales e historial sin frenar confirmaciones) | Leer todo de la primaria o validar reservas contra réplicas | O se satura la primaria con reportes o se generan dobles reservas por lag de replicación | Justificado en sección 5 |