# Laboratorio

Broker MQTT para la demo de la etapa 1, con los nodos en otros equipos de la red local y
sin internet. Exige usuario y clave por equipo, y cada nodo solo puede publicar en sus
propios tópicos.

## Crear los usuarios

Un usuario para el maestro y uno por nodo (su usuario es su `node_id`). Las claves no se
escriben en ningún archivo del repositorio: `passwd` está en `.gitignore` y guarda solo
sus hash.

```powershell
cd infra\lab\mosquitto
docker run --rm -it -v "${PWD}:/m" eclipse-mosquitto:2 mosquitto_passwd -c /m/passwd maestro
docker run --rm -it -v "${PWD}:/m" eclipse-mosquitto:2 mosquitto_passwd /m/passwd nodo-01
docker run --rm -it -v "${PWD}:/m" eclipse-mosquitto:2 mosquitto_passwd /m/passwd nodo-sim
cd ..\..\..
docker compose -f infra/lab/docker-compose.yml up -d
```

`-c` crea el archivo: úsalo solo con el primer usuario.

## Configurar cada equipo

- **Maestro** (`services/master/config.yaml`): `mqtt.username: maestro` y
  `mqtt.password: ${VIGIA_MQTT_PASSWORD}`.
- **Nodo** (`services/node/config.yaml`): `mqtt.host` con la IP del broker,
  `mqtt.username: nodo-01` y `mqtt.password: ${VIGIA_MQTT_PASSWORD}`.

Antes de iniciar cada programa, deja la clave en la variable de entorno de esa terminal:

```powershell
$env:VIGIA_MQTT_PASSWORD = Read-Host "Clave MQTT" -MaskInput
```

## Sin Docker

Mosquitto tiene instalador para Windows (mosquitto.org/download). Usa el mismo
`mosquitto.conf`, cambiando las rutas de `password_file`, `acl_file` y
`persistence_location` por carpetas locales.

## Si Mosquitto no arranca

`docker compose -f infra/lab/docker-compose.yml logs mosquitto` muestra el motivo. Las
versiones nuevas de Mosquitto avisan (o se niegan) si el archivo `passwd` es legible por
todos, algo común en carpetas de Windows montadas en Docker. En ese caso usa el
instalador nativo de Windows.
