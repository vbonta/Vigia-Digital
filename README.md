# Vigía Digital

Sistema de detección y prevención de caídas para unidades de hospitalización, con visión computacional sobre las cámaras existentes. Todo corre dentro del hospital: el video, las alertas y los datos no salen de su red.

> Diseño completo del sistema: ver el documento "Vigía Digital 2.0 — Diseño del sistema".

## Estructura

```
vigia-digital/
├── libs/
│   └── vigia-common/        Contrato compartido: eventos, latidos y tópicos MQTT
├── services/
│   ├── node/                Nodo de detección: cámaras → detector → criterio → eventos
│   ├── master/              Nodo maestro: alertas, panel de la estación, PIN y baliza
│   └── central/             Servidor central: identidad (Keycloak), planilla y turnos, auditoría y panel de gestión
├── apps/
│   ├── panel/               (el panel de gestión lo sirve services/central)
│   └── android/             App Android en Kotlin: alarma de caída en el celular (etapa 3)
├── infra/
│   ├── dev/                 PostgreSQL y Keycloak de desarrollo (Docker Compose)
│   └── lab/                 Broker MQTT del laboratorio, con usuarios y permisos
├── tools/                   Evaluación del detector, zonas de cama y simulador de nodo
└── .github/workflows/       Integración continua
```

## Requisitos

- Python 3.12 o superior
- Docker Desktop (para PostgreSQL y Keycloak en desarrollo)
- Una cámara IP con RTSP, una webcam o un archivo de video (ver "Probar en vivo con una webcam" en `services/node/README.md`)

## Puesta en marcha (Windows, PowerShell)

```powershell
# 1. Entorno virtual
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Librería compartida, nodo de detección, nodo maestro y servidor central
pip install -e libs/vigia-common
pip install -e "services/node[detector,mqtt,dev]"
pip install -e "services/master[dev]"
pip install -e "services/central[dev]"

# 3. Servicios de desarrollo (Postgres, Mosquitto, Keycloak)
# Claves aleatorias en infra\dev\.env y arranque: ver infra/dev/README.md
docker compose -f infra/dev/docker-compose.yml --env-file infra/dev/.env up -d

# 4. Configurar el nodo
copy services\node\config.example.yaml services\node\config.yaml
# Edita config.yaml: cámaras (RTSP o archivo de video), unidad y salas

# 5. Ejecutar el nodo
vigia-node --config services/node/config.yaml
```

El nodo maestro y el panel de la estación se ponen en marcha según `services/master/README.md`; el servidor central y el panel de gestión, según `services/central/README.md`.

En Linux o macOS, cambia la activación por `source .venv/bin/activate` y `copy` por `cp`.

## Pruebas

```powershell
pip install -e "libs/vigia-common[dev]"
pytest
ruff check .
node --test "services/master/tests/js/*.test.mjs"    # lógica de la estación (requiere Node 22)
node --test "services/central/tests/js/*.test.mjs"   # panel de gestión
```

Las pruebas de la base del servidor central se saltan si no defines `VIGIA_TEST_DATABASE` (ver «Pruebas» en `services/central/README.md`).

## Herramientas

| Herramienta | Para qué sirve |
| --- | --- |
| `tools/diagnostico_clip.py` | Muestra qué ve el detector y qué decide el criterio, en un clip, una webcam o una cámara IP. Con `--config` usa la configuración del nodo (zonas incluidas); con `--ver`, abre una ventana con los recuadros |
| `tools/zonas.py` | Dibuja con el mouse las zonas de cama de una cámara e imprime el bloque para `config.yaml` |
| `tools/evaluar.py` | Mide los criterios sobre una carpeta de clips `*-fall-*` y `*-adl-*` y los compara con la línea base de la tesis (26 de 30 caídas, 7 de 40 falsas alarmas) |
| `tools/barrido.py` | Prueba cientos de combinaciones de parámetros de `geometric-v2` sobre la caché, con validación cruzada para no sobreajustar |
| `tools/simular_evento.py` | Simula un nodo por MQTT (latidos, caídas, riesgo inminente) para probar el maestro y la estación sin cámaras |
| `tools/crear_firma_android.py` | Crea la clave fija con que GitHub Actions firma la app Android (ver `apps/android/README.md`) |

```powershell
python tools/diagnostico_clip.py ruta/al/clip.mp4 --ver
python tools/diagnostico_clip.py webcam:0 --ver
python tools/zonas.py webcam:0
python tools/evaluar.py ruta/a/goldset --detalle --csv resultados/evaluacion.csv
python tools/evaluar.py ruta/a/goldset --criterio geometric-v2 --param max_gap_s=0.8
python tools/barrido.py ruta/a/goldset
```

La evaluación guarda las detecciones en `.cache/evaluacion`: el modelo corre una sola vez por clip y los criterios se pueden reevaluar en segundos.

## Licencia

AGPL-3.0. El proyecto usa Ultralytics YOLO, cuya licencia exige que todo el código del sistema sea abierto. Elige "GNU Affero General Public License v3.0" al crear el repositorio en GitHub para que se agregue el archivo `LICENSE`.

La tipografía Fira Sans (Mozilla y Telefónica) va incluida, en un subconjunto latino, en la estación, el panel y la app. Su licencia es la SIL Open Font License 1.1, que viaja junto a los archivos (`static/fonts/OFL.txt` y `assets/licencias/fira-sans-OFL.txt`).

Nunca subas al repositorio credenciales, archivos `config.yaml` reales, llaves, certificados ni imágenes de personas.
