# Nodo de detección

Lee las cámaras de una unidad, detecta personas, decide si hubo una caída y publica el evento al nodo maestro por MQTT. Si el maestro no responde, guarda los eventos en una cola local y los reenvía en orden al volver la conexión.

## Módulos

| Archivo | Qué hace |
| --- | --- |
| `config.py` | Carga y valida `config.yaml`; las claves de cámaras vienen de variables de entorno |
| `video.py` | Lee cámaras RTSP o USB (siempre el cuadro más reciente, con reconexión) o archivos de video |
| `detection.py` | Interfaz `PoseTracker` e implementación con YOLO26 (detección o pose, seguimiento opcional) |
| `zones.py` | Zonas de cama: quien está acostado en su cama no cuenta como caída |
| `criteria/geometric_v2.py` | Criterio por defecto: episodios horizontales tolerantes a cortes del detector, con transición |
| `criteria/geometric.py` | Criterio de la tesis (v1), como referencia |
| `publisher.py` | Envío por MQTT (QoS 1) con cola local en disco |
| `worker.py` | Un hilo por cámara que une todo lo anterior |
| `main.py` | Punto de entrada `vigia-node` y latidos periódicos |

## Probar con un video, sin MQTT

```powershell
pip install -e libs/vigia-common
pip install -e "services/node[detector]"
vigia-node --config services/node/config.yaml --console
```

Con `--console`, los eventos se imprimen en pantalla en vez de enviarse al broker. En `config.yaml`, deja solo una cámara cuya `source` sea la ruta a un video (por ejemplo, uno de los clips de UR Fall de la tesis).

## Probar en vivo con una webcam

Sirve una webcam USB o la del notebook, puesta **en alto y lejos (2 a 3 m)**, de modo que se vea el cuerpo entero y el suelo, como lo vería una cámara de sala. Un notebook sobre el escritorio solo ve medio cuerpo y no sirve.

1. Crea `services/node/config.yaml` (no se sube al repositorio):

   ```yaml
   hospital_id: casa
   unit_id: prueba
   node_id: nodo-01
   cameras:
     - id: webcam
       room_id: mi-pieza
       source: webcam:0
   ```

2. Dibuja tu cama con `python tools/zonas.py webcam:0` y pega el bloque `bed_zones` que imprime debajo de `source`.
3. Mira lo que ve el detector, con las mismas zonas y criterio que el nodo:
   `python tools/diagnostico_clip.py --config services/node/config.yaml --camara webcam --ver`
4. Ejecuta el nodo de verdad: `vigia-node --config services/node/config.yaml --console`

Sirve también un celular como cámara IP (por ejemplo, con la aplicación IP Webcam): `source: http://IP-DEL-CELULAR:8080/video`. Si la imagen llega de lado, agrega `rotate: 90` (o 180, 270) a esa cámara, y usa el mismo valor con `--rotar` en `tools/zonas.py`. Si el router aísla los equipos conectados por Wi-Fi, conecta el celular por USB y activa «Compartir internet vía USB»: su IP es la puerta de enlace del adaptador nuevo que muestra `ipconfig`.

Acostado en la cama no debe alertar. Acostado en el suelo, fuera de la zona, alerta a los 0,2 s si antes se te vio de pie (transición) o a los 2 s si no. Para probarlo, **acuéstate en el suelo con cuidado: no te tires.**

## Con MQTT

Levanta Mosquitto con `infra/dev/docker-compose.yml` y ejecuta sin `--console`. Para ver los mensajes:

```powershell
docker exec -it vigia-dev-mosquitto-1 mosquitto_sub -t "vigia/v1/#" -v
```
