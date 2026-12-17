# Nodo de detección

Lee las cámaras de una unidad, detecta personas y su pose, decide si hubo una caída y publica el evento al nodo maestro por MQTT. Si el maestro no responde, guarda los eventos en una cola local y los reenvía en orden al volver la conexión.

## Módulos

| Archivo | Qué hace |
| --- | --- |
| `config.py` | Carga y valida `config.yaml`; las claves de cámaras vienen de variables de entorno |
| `video.py` | Lee RTSP (siempre el cuadro más reciente, con reconexión) o archivos de video |
| `detection.py` | Interfaz `PoseTracker` e implementación con YOLO26-pose + ByteTrack |
| `criteria/geometric.py` | Criterio geométrico con histéresis y enfriamiento por cámara |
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

## Con MQTT

Levanta Mosquitto con `infra/dev/docker-compose.yml` y ejecuta sin `--console`. Para ver los mensajes:

```powershell
docker exec -it vigia-dev-mosquitto-1 mosquitto_sub -t "vigia/v1/#" -v
```
