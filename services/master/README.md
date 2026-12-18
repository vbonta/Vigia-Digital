# Nodo maestro

Uno por unidad. Recibe los eventos y latidos de los nodos de detección, abre las alertas, hace sonar el panel de la estación de enfermería y la baliza de pasillo, y registra quién toma y cierra cada alerta con su PIN. Funciona solo: sin internet y sin el servidor central.

## Qué hace

| Pieza | Archivo | Qué hace |
| --- | --- | --- |
| Alertas | `alerts.py` | Abre una alerta por cada caída o riesgo inminente; la toma la primera persona que presiona «Voy» con su PIN; se cierra con su resultado. Si la misma cámara repite, se suma a la alerta abierta en vez de abrir otra |
| Cobertura | `coverage.py` | Calcula qué salas están realmente vigiladas a partir de los latidos de los nodos. Nunca muestra una sala como vigilada si su nodo dejó de responder |
| Baliza | `beacon.py` | Enciende un relé IP mientras haya una caída sin tomar; avisa en el panel si el relé no responde |
| Personal y PIN | `staff.py`, `security.py` | PIN de 6 dígitos con hash scrypt y un secreto fuera de la base; bloqueo tras 5 intentos fallidos, cada vez más largo |
| Estaciones | `stations.py` | Registro de las pantallas de la unidad con un enlace de un solo uso y una cookie que JavaScript no puede leer |
| Auditoría | `audit.py` | Registro encadenado con hash: cada acción sobre una alerta, cada PIN fallido y cada cambio de administración |
| Mensajes | `ingest.py` | Cliente MQTT y validación de lo que publican los nodos (un nodo no puede publicar a nombre de otro) |
| Panel | `web.py`, `static/` | API, WebSocket y la pantalla de la estación |
| Administración | `cli.py` | Comando `vigia-master` |

### Decisiones de esta etapa

- **SQLite y no PostgreSQL en el maestro.** Es un equipo de borde que debe seguir funcionando aunque todo lo demás falle; una base embebida no es otro servicio que pueda caerse. Modo WAL con escritura sincrónica completa: una alerta confirmada sobrevive a un corte de luz. El servidor central (etapa 2) sí usa PostgreSQL.
- **Starlette, la base de FastAPI.** La API del maestro es pequeña y solo la usa la estación.
- **scrypt para los PIN.** Viene incluido en Python, es resistente a hardware especializado y OWASP lo acepta. Las contraseñas de las cuentas (etapa 2) las maneja Keycloak.
- **Panel sin dependencias ni compilación.** HTML, CSS y JavaScript que sirve el propio maestro: carga al instante, funciona sin internet y tiene poca superficie de ataque. El panel de jefatura y administración (etapa 2) será React.

## Instalar

Con el entorno virtual del proyecto activado, desde la raíz del repositorio:

```powershell
pip install -e libs/vigia-common
pip install -e "services/master[dev]"
```

Para el broker MQTT de desarrollo, en la máquina local:

```powershell
docker compose -f infra/dev/docker-compose.yml --env-file infra/dev/.env up -d mosquitto
```

Sin Docker, sirve el instalador de Mosquitto para Windows (mosquitto.org/download).

## Configurar

```powershell
copy services\master\config.example.yaml services\master\config.yaml
$env:VIGIA_MASTER_CONFIG = "services/master/config.yaml"
```

En `config.yaml` define la unidad y sus salas y camas. El `unit_id` debe ser el mismo que usan los nodos. Las cámaras no se configuran aquí: cada nodo informa las suyas en sus latidos.

`VIGIA_MASTER_CONFIG` evita escribir `--config` en cada comando (vale para esa terminal).

## Agregar al personal

Cada persona elige su PIN. El comando lo pide dos veces y no lo muestra. Rechaza los PIN fáciles de adivinar (123456, 111111, 121212…).

```powershell
vigia-master personal agregar --nombre "Ana Pérez"
vigia-master personal agregar --nombre "Luis Soto" --rol jefatura --usuario lsoto
vigia-master personal listar
```

`--usuario` es la cuenta de Keycloak de la persona: con ella toma y cierra alertas desde la app del celular, sin PIN (ya se identificó con clave y código). A alguien que ya existe se le vincula con `vigia-master personal usuario <id> <usuario>`.

## Iniciar el maestro

```powershell
vigia-master servir
```

El panel queda en la dirección de `web.public_url` (por defecto http://localhost:8000).

## Enlace con el servidor central (alertas en el celular)

Con el enlace, el maestro envía sus alertas al servidor central, que las reparte a la app de los celulares, y aplica las acciones que llegan desde la app. Siempre es el maestro el que llama, así que el servidor central no necesita entrar a la red de la unidad. Si el enlace se corta, la unidad sigue funcionando sola y la estación muestra «Sin conexión con el servidor central».

1. En el servidor central, crea el token de la unidad: `vigia-central --config services/central/config.yaml maestro enlazar`.
2. Agrega al final de `services/master/config.yaml`:

   ```yaml
   central:
     url: http://localhost:8100
     token: ${VIGIA_MAESTRO_TOKEN}
   ```

3. En la PowerShell del maestro, antes de `vigia-master servir`: `$env:VIGIA_MAESTRO_TOKEN = "vgm_…"` (el token del paso 1). El token nunca va escrito en el archivo.

## Registrar la estación de enfermería

```powershell
vigia-master estacion registrar --nombre "Estación enfermería"
```

El comando imprime un enlace. Ábrelo en el navegador de la estación antes de 15 minutos y presiona «Registrar este equipo». El enlace sirve una sola vez. Desde ahí la estación muestra las alertas sin que nadie inicie sesión.

Si se borran las cookies del navegador, usa `vigia-master estacion nuevo-enlace <id>`. Si se pierde o se reemplaza el equipo, usa `vigia-master estacion revocar <id>`: su pantalla se desconecta en segundos.

## Probar sin cámaras

El simulador publica por MQTT exactamente lo mismo que un nodo real. En una terminal, deja corriendo los latidos para que las salas aparezcan vigiladas:

```powershell
python tools/simular_evento.py latidos --salas sala-1 sala-2 sala-3
```

En otra, provoca una caída:

```powershell
python tools/simular_evento.py caida --sala sala-2 --cama cama-3
```

La estación suena, se enciende el marco rojo y la alerta aparece a pantalla completa. Presiona «Voy», elige tu nombre y escribe tu PIN: el sonido se apaga. Después, «Cerrar con resultado».

Si detienes los latidos con Ctrl+C, en unos 15 segundos el panel marca esas salas sin cobertura. Cuando termines de usar el simulador, `vigia-master nodo olvidar nodo-sim` quita su aviso y sus cámaras.

## Probar con el nodo real

En `services/node/config.yaml`, el `hospital_id` y el `unit_id` deben coincidir con los del maestro, y `mqtt.host` debe apuntar al broker. Inicia el nodo sin `--console`:

```powershell
vigia-node --config services/node/config.yaml
```

Las salas de sus cámaras aparecen vigiladas en el panel. Una caída frente a la cámara suena en la estación en menos de un segundo.

Para el laboratorio, con los equipos en red y sin internet, usa el broker con usuarios y permisos de `infra/lab`.

## La estación en modo quiosco

Para que la pantalla quede fija y suene sin que nadie la toque, abre Chrome o Edge en modo quiosco con permiso para reproducir sonido:

```powershell
& "C:\Program Files\Google\Chrome\Application\chrome.exe" --kiosk --autoplay-policy=no-user-gesture-required --noerrdialogs --disable-session-crashed-bubble http://IP-DEL-MAESTRO:8000/
```

Sin `--autoplay-policy=no-user-gesture-required`, el navegador bloquea el sonido hasta que alguien toque la pantalla. El panel lo avisa en rojo y se activa con el primer toque.

Si la estación pierde la conexión con el maestro, la pantalla completa lo dice, deja de mostrar datos que ya no son actuales y, tras 10 segundos, suena un tono técnico. Se reconecta sola.

## Comandos

| Comando | Para qué |
| --- | --- |
| `vigia-master servir` | Inicia el panel, la API y la conexión MQTT |
| `vigia-master personal agregar --nombre "…" [--rol personal\|jefatura\|coordinacion]` | Agrega a una persona y pide su PIN |
| `vigia-master personal listar [--todos]` | Lista el personal, con bloqueos |
| `vigia-master personal pin <id>` | Cambia un PIN |
| `vigia-master personal usuario <id> <usuario>` (o `--quitar`) | Vincula su cuenta de Keycloak, para actuar desde la app |
| `vigia-master personal desactivar\|reactivar\|desbloquear <id>` | Baja, reactivación o desbloqueo |
| `vigia-master estacion registrar --nombre "…"` | Crea una estación y su enlace de registro |
| `vigia-master estacion nuevo-enlace <id>` | Nuevo enlace para una estación existente |
| `vigia-master estacion listar` | Lista las estaciones |
| `vigia-master estacion revocar <id>` | Revoca una estación al instante |
| `vigia-master baliza probar [--segundos 5]` | Enciende la baliza unos segundos |
| `vigia-master auditoria verificar` | Comprueba que nadie alteró el registro |
| `vigia-master auditoria ver [-n 30]` | Muestra las últimas entradas |
| `vigia-master nodo listar` | Lista los nodos, si responden y sus cámaras |
| `vigia-master nodo olvidar <id>` | Quita un nodo retirado y sus cámaras (si vuelve a latir, reaparece) |
| `vigia-master camara olvidar <id>` | Quita una cámara retirada |

En los `<id>` bastan los primeros caracteres que muestran los listados.

## Seguridad en esta etapa

- **Estaciones:** solo las registradas ven el panel. La cookie es HttpOnly y SameSite=Strict (Secure con TLS), y el maestro guarda solo el hash del token.
- **Origen:** las acciones y la conexión en vivo exigen la cabecera Origin del propio maestro.
- **Navegador:** política de contenido estricta, sin scripts en línea; todo el texto se inserta como texto, nunca como HTML.
- **PIN:** se bloquea tras 5 intentos fallidos (5, 10, 20… minutos, hasta una hora), y una estación con 10 fallos en un minuto espera.
- **Auditoría:** solo admite agregar y cada entrada lleva el hash de la anterior. Nunca guarda PIN, tokens ni claves.
- **Nodos:** el maestro rechaza mensajes de otra unidad, mal formados o publicados a nombre de otro nodo. En el laboratorio, además, el broker exige usuario por equipo y permisos por tópico.

Pendiente para la etapa 2: TLS con la autoridad certificadora interna, TLS mutuo con los nodos, cuentas en Keycloak y copia de la auditoría en el servidor central.
