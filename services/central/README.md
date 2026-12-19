# Servidor central

Uno por hospital. Verifica las identidades que entrega Keycloak, guarda la **planilla de turnos** en PostgreSQL, sabe en todo momento **quién está de turno** en cada unidad (sin que nadie marque nada), reparte las **alertas en vivo** de los nodos maestros a la app de los celulares y sirve el **panel de gestión** para jefaturas, coordinación, calidad e informática. Cada cambio queda en una auditoría encadenada.

Las unidades no dependen de él: si el servidor central se cae, los nodos, el maestro y la estación de enfermería siguen detectando y alertando.

## Cómo se protege

| Qué | Cómo |
| --- | --- |
| Inicio de sesión | Flujo de código de autorización con **PKCE S256** contra Keycloak: clave + código de 6 dígitos. El panel nunca ve la clave |
| Tokens | Solo en la memoria de la pestaña, nunca en `localStorage` ni en cookies. Duran 5 minutos y se renuevan solos mientras se usa el panel |
| Verificación en la API | Firma con las claves públicas del reino (solo algoritmos asimétricos: nunca `none` ni HS256), emisor, audiencia `vigia-api`, vigencia, tipo de token y aplicación que lo pidió |
| Respuesta de Keycloak | `state` y `nonce` aleatorios de un solo uso; si Keycloak informa el emisor (RFC 9207), debe ser el esperado |
| Rotación de claves | Si llega una clave desconocida, se vuelve a pedir el JWKS, como máximo una vez por minuto. Si Keycloak se cae, los tokens ya firmados se siguen aceptando hasta que venzan |
| Computadores compartidos | Tras 15 minutos sin teclado ni mouse, aviso y cierre de sesión **también en Keycloak** (no basta con recargar para volver a entrar) |
| Errores | 401 sin token o con uno inválido, 403 sin el rol o la unidad, 503 si Keycloak no responde. El motivo exacto va al registro, no al navegador |
| Cabeceras | Política de contenido estricta (scripts solo del propio servidor, conexiones solo a la API y a Keycloak), sin marcos y sin referer |

### Quién ve qué

| Rol | Unidades | Planilla y turno actual | Ausencias y reemplazos | Datos clínicos |
| --- | --- | --- | --- | --- |
| personal | las suyas | ve | no | sí, de sus unidades |
| jefatura | las suyas | ve | marca y quita | sí |
| coordinacion | las suyas | ve | marca y quita | sí |
| calidad | todo el hospital | ve, con el historial de cambios | no | sí, para analizar casos |
| informatica | todo el hospital | **no** | no | **no**: solo equipos, cámaras, nodos y estaciones |

Las unidades de una persona son sus grupos `/unidades/<id>` en Keycloak. Un rol de unidad sin unidad asignada no ve nada.

## Planilla y turnos automáticos

La planilla guarda **reglas**, no un calendario: los tipos de turno (Largo 08:00–20:00, Noche 20:00–08:00), el patrón de rotación (cuarto turno: Largo, Noche, libre, libre), los equipos con su desfase y el personal de cada equipo. Sobre eso, la jefatura marca **ausencias** y **reemplazos**. Quién está de turno se calcula al momento, así que cualquier cambio vale de inmediato.

| Regla | Cómo funciona |
| --- | --- |
| Hora | Los turnos se definen en la hora local del hospital (`timezone` en `config.yaml`). Una noche que cruza el cambio de hora de Chile dura 11 o 13 horas y termina igual a las 08:00 |
| Entrega de turno | Durante `traslape_min` minutos después del término, el turno saliente sigue recibiendo alertas junto con el entrante |
| Jefatura de turno | Quien tiene el rol `jefatura` en el turno en curso; en la entrega, primero la entrante y luego la saliente |
| Ausencias | Quitan a la persona de sus turnos en esas fechas. Solo se guarda el tipo (licencia, feriado legal, permiso, capacitación, otro) y las fechas: nunca diagnósticos |
| Reemplazos | Suman a una persona a un turno puntual, como personal o como jefatura |
| Avisos de cobertura | Para el turno en curso y los próximos 14 días: turnos sin jefatura, con menos personas que `minimo_por_turno` u horas sin ningún turno |
| Personal que sale | Queda inactivo, no se borra: su historia sigue en la auditoría |

Mientras el panel no tenga formularios para armar la planilla, la coordinación la escribe en un archivo YAML (ver `planilla-demo.yaml`) y la carga con la línea de comandos. Cargarla de nuevo deja la planilla igual al archivo, sin tocar las ausencias ni los reemplazos.

## Ponerlo en marcha (Windows, PowerShell)

Requisitos: PostgreSQL y Keycloak corriendo (ver `infra/dev/README.md`) y una cuenta del reino **vigia** con rol y unidad.

```powershell
cd C:\Users\Victor\Proyectos\Vigia-Digital
.\.venv\Scripts\Activate.ps1
pip install -e "services/central[dev]"
copy services\central\config.example.yaml services\central\config.yaml
```

### Base de datos

La clave de la base nunca va en `config.yaml`: se lee de la variable de entorno `CENTRAL_DB_PASSWORD`. En cada PowerShell nueva, cárgala desde `infra\dev\.env`:

```powershell
$env:CENTRAL_DB_PASSWORD = (Get-Content infra\dev\.env | Select-String CENTRAL_DB_PASSWORD) -replace ".*=", ""
```

La primera vez, y cada vez que una actualización traiga cambios en las tablas, crea o actualiza el esquema:

```powershell
vigia-central --config services/central/config.yaml base migrar
```

El servidor no arranca si falta una migración: así nunca corre contra tablas viejas.

### Planilla de demostración

```powershell
vigia-central --config services/central/config.yaml planilla cargar services/central/planilla-demo.yaml
vigia-central --config services/central/config.yaml planilla turno
vigia-central --config services/central/config.yaml planilla turno --en "2026-12-18 03:00"
vigia-central --config services/central/config.yaml planilla calendario --dias 7
```

### Servidor y panel

```powershell
vigia-central --config services/central/config.yaml comprobar
vigia-central --config services/central/config.yaml servir
```

Abre http://localhost:8100 y presiona **Iniciar sesión**. El panel tiene cinco pestañas:

| Pestaña | Qué muestra |
| --- | --- |
| Turno actual | Quién está de turno, la entrega de turno y el próximo cambio. **Se actualiza sola** justo después de cada cambio y al menos una vez por minuto. Permite ver otro momento (por ejemplo, la madrugada de una caída) |
| Calendario | Una semana de turnos con avisos. Al elegir un turno: marcar a alguien ausente ese día, agregar o quitar reemplazos y quitar ausencias |
| Ausencias | Ausencias desde hoy y el formulario para marcar una de varios días |
| Cambios | Quién cambió qué en la planilla (jefatura, coordinación y calidad) |
| Mi cuenta | Usuario, roles, unidades y sesión |

### Alertas en el celular

El dueño de cada alerta es el nodo maestro de su unidad: el servidor central solo guarda en memoria el último estado que mandó cada maestro, lo reparte a los celulares y lleva las órdenes de la app (tomar, cerrar) hasta el maestro.

1. **Token de la unidad.** Crea el token con que el maestro se identifica (se guarda solo su hash):

   ```powershell
   python -m vigia_central.cli --config services/central/config.yaml maestro enlazar
   ```

   Luego configura el maestro con ese token (ver «Enlace con el servidor central» en `services/master/README.md`).

2. **Cliente `vigia-app` en Keycloak.** El reino ya creado no lo tiene: en la consola de Keycloak (http://localhost:8080, reino **vigia**) ve a *Clients → Import client*, elige el archivo `infra/dev/keycloak/client-vigia-app.json` y presiona *Save*. Los reinos nuevos ya lo traen.

3. **La app en `config.yaml`.** En `oidc.clients` debe estar `vigia-app`: `clients: [vigia-panel, vigia-app]`. Una configuración copiada antes de esta etapa tiene solo `vigia-panel`; en ese caso el servidor avisa al arrancar y en `comprobar`, y rechaza a los celulares.

4. **La app.** Instalación y uso en `apps/android/README.md`.

Quién recibe y quién actúa: personal, jefatura y coordinación de la unidad reciben la alarma y pueden tomar y cerrar; calidad ve las alertas de todo el hospital, pero su celular no suena ni puede actuar; informática no las recibe. Cada acción desde la app queda en la auditoría del servidor central y en la del maestro (con origen «app»).

### Auditoría

```powershell
vigia-central --config services/central/config.yaml auditoria verificar
vigia-central --config services/central/config.yaml auditoria ver --limite 20
```

Cada cambio guarda quién lo hizo (`keycloak:<usuario>` desde el panel, `cli:<usuario de Windows>` desde aquí), cuándo y qué cambió, en la misma transacción que el cambio. La base rechaza modificar o borrar la auditoría, y la cadena de hashes delata cualquier edición hecha saltándose esa protección.

## API

| Método y ruta | Acceso | Respuesta |
| --- | --- | --- |
| `GET /api/configuracion` | público | Lo que el panel necesita para iniciar sesión (sin secretos) |
| `GET /api/salud` | público | `200` si Keycloak y la base responden, `503` si no |
| `GET /api/yo` | con sesión | Usuario, roles, unidades y qué puede ver o cambiar en cada una |
| `GET /api/unidades` | con sesión | Unidades que esta persona puede ver |
| `GET /api/unidades/{id}` | acceso a la unidad | La unidad |
| `GET /api/unidades/{id}/turno?en=` | ver planilla | Quién está de turno ahora (o en otro momento), la entrega y el próximo cambio |
| `GET /api/unidades/{id}/calendario?desde=&dias=` | ver planilla | Los turnos de esos días (máximo 42) con su gente, ausentes y avisos |
| `GET /api/unidades/{id}/cobertura?dias=` | ver planilla | Avisos de los próximos días |
| `GET /api/unidades/{id}/personal` | ver planilla | Personal activo de la unidad |
| `GET /api/unidades/{id}/ausencias?desde=&hasta=` | ver planilla | Ausencias en esas fechas |
| `POST /api/unidades/{id}/ausencias` | gestionar | `{persona, tipo, desde, hasta}` → `201`; `409` si se traslapa |
| `DELETE /api/unidades/{id}/ausencias/{aus}` | gestionar | Quita la ausencia |
| `POST /api/unidades/{id}/reemplazos` | gestionar | `{persona, dia, turno, rol}` → `201`; `409` si está ausente o ya está |
| `DELETE /api/unidades/{id}/reemplazos/{rem}` | gestionar | Quita el reemplazo |
| `GET /api/unidades/{id}/cambios` | jefatura, coordinación o calidad | Últimos 30 cambios de la planilla y acciones desde la app |
| `POST /api/maestro/estado` | token de la unidad | El maestro informa sus alertas (al cambiar y cada 15 s) |
| `GET /api/maestro/comandos?espera=25` | token de la unidad | Espera larga: devuelve las órdenes de la app apenas llegan |
| `POST /api/maestro/comandos/{id}/resultado` | token de la unidad | El maestro responde si pudo aplicar la orden |
| `WS /api/app/ws` | token de Keycloak de `vigia-app` | Estado en vivo de las alertas; tomar, cerrar y renovar el token. Cierra con 4401 si la sesión no vale y con 4403 si el rol no recibe alertas |

Las horas viajan en UTC (ISO 8601) y el panel las muestra en la hora del hospital, aunque el computador esté en otra zona. Una unidad que no existe responde igual que una sin permiso (`403`), para no revelar cuáles hay.

## Si algo falla

| Síntoma | Causa probable |
| --- | --- |
| `Falta la variable de entorno CENTRAL_DB_PASSWORD` | Abriste otra PowerShell: vuelve a cargar la clave (ver «Base de datos») |
| `No se pudo usar la base vigia_central` | PostgreSQL no está corriendo (`docker compose -f infra/dev/docker-compose.yml ps`) o la clave no es la de `infra\dev\.env` |
| `Faltan migraciones de la base` | Ejecuta `base migrar` |
| `comprobar` dice que no pudo leer el JWKS | Keycloak no está corriendo |
| Keycloak dice *Invalid parameter: redirect_uri* | `web.public_url` no está entre las direcciones del cliente `vigia-panel` (por defecto, `http://localhost:8100/*`) |
| «Tu sesión no es válida» apenas entras | El emisor no calza: abre Keycloak con la misma dirección que `oidc.issuer` (`localhost`, no `127.0.0.1`) |
| Solo aparece «Mi cuenta» | Tu rol no ve la planilla (informática) o tu cuenta no está en un grupo `/unidades/<id>` que exista en `units` |
| «Esta unidad aún no tiene planilla» | Carga una con `planilla cargar` |

## Pruebas

```powershell
pytest services/central/tests
node --test "services/central/tests/js/*.test.mjs"
```

Las pruebas de la base corren contra un PostgreSQL de verdad, cada una en un esquema propio que se borra al terminar. Sin la variable `VIGIA_TEST_DATABASE`, se saltan (aparecen como `skipped`). Para correrlas con la base de desarrollo:

```powershell
$env:VIGIA_TEST_DATABASE = "host=127.0.0.1 dbname=vigia_central user=vigia_central password=$env:CENTRAL_DB_PASSWORD"
pytest services/central/tests
```

La integración continua de GitHub las corre siempre, con su propio PostgreSQL 17.

Qué cubren: tokens alterados, vencidos, de otro reino, sin firma o con algoritmos cambiados; rotación de claves y Keycloak caído; el cuarto turno, la entrega, los cambios de hora de Chile, ausencias, reemplazos y avisos; la planilla en la base con sus restricciones (ausencias traslapadas, turnos con reemplazos, auditoría inmutable); y la API con cada rol.
