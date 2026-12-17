"""Dibuja las zonas de cama de una cámara y las imprime listas para config.yaml.

Uso:
    python tools/zonas.py webcam:0
    python tools/zonas.py ruta/al/video.mp4 --segundo 3
    python tools/zonas.py http://192.168.1.104:8080/video --rotar 90
    python tools/zonas.py "rtsp://usuario:${CLAVE}@192.168.1.20:554/Streaming/Channels/102"

En la ventana:
    clic izquierdo   agrega un vértice
    clic derecho     borra el último vértice (o la última zona, si no hay vértices)
    Enter o espacio  cierra la zona (mínimo 3 vértices) y empieza otra
    r                vuelve a tomar la imagen de la cámara
    q o Esc          termina e imprime las zonas

Dibuja cada zona ajustada al colchón, no al piso que lo rodea: quien cae de la cama debe
quedar fuera de la zona. La imagen solo se muestra en pantalla; no se guarda.
"""

import argparse
import sys

import cv2
import numpy as np

from vigia_node.config import CameraConfig, expand_env
from vigia_node.video import open_capture, rotate
from vigia_node.zones import zones_yaml

WINDOW = "Zonas de cama (q para terminar)"
BLUE, YELLOW, WHITE = (255, 140, 0), (0, 220, 255), (255, 255, 255)
HELP = "clic: vertice | clic der.: borrar | Enter: cerrar zona | r: nueva imagen | q: terminar"


def grab_frame(camera: CameraConfig, second: float) -> np.ndarray | None:
    capture = open_capture(camera.capture_target)
    try:
        if not capture.isOpened():
            return None
        if camera.is_stream:
            # Las primeras imágenes salen oscuras mientras la cámara ajusta la exposición.
            for _ in range(20):
                capture.read()
        elif second > 0:
            capture.set(cv2.CAP_PROP_POS_MSEC, second * 1000)
        ok, frame = capture.read()
        return rotate(frame, camera.rotate) if ok else None
    finally:
        capture.release()


def draw(frame: np.ndarray, zones: list[list[tuple[int, int]]], current: list) -> np.ndarray:
    canvas = frame.copy()
    overlay = frame.copy()
    for zone in zones:
        cv2.fillPoly(overlay, [np.array(zone, dtype=np.int32)], BLUE)
    canvas = cv2.addWeighted(overlay, 0.35, canvas, 0.65, 0)
    for i, zone in enumerate(zones, 1):
        pts = np.array(zone, dtype=np.int32)
        cv2.polylines(canvas, [pts], True, BLUE, 2, cv2.LINE_AA)
        cv2.putText(canvas, f"cama {i}", tuple(pts[0]), 0, 0.6, WHITE, 2, cv2.LINE_AA)
    if current:
        pts = np.array(current, dtype=np.int32)
        cv2.polylines(canvas, [pts], False, YELLOW, 2, cv2.LINE_AA)
        for point in current:
            cv2.circle(canvas, point, 4, YELLOW, -1, cv2.LINE_AA)
    cv2.rectangle(canvas, (0, 0), (canvas.shape[1], 26), (0, 0, 0), -1)
    cv2.putText(canvas, HELP, (8, 18), 0, 0.45, WHITE, 1, cv2.LINE_AA)
    return canvas


def main() -> int:
    parser = argparse.ArgumentParser(description="Dibuja las zonas de cama de una cámara")
    parser.add_argument("fuente", help="webcam:0, ruta a un video o URL RTSP (admite ${VARIABLE})")
    parser.add_argument("--segundo", type=float, default=0.0, help="En un video: qué segundo usar")
    parser.add_argument("--rotar", type=int, choices=[0, 90, 180, 270], default=0,
                        help="Grados en sentido horario (el mismo rotate de config.yaml)")
    args = parser.parse_args()

    try:
        camera = CameraConfig(id="zonas", room_id="zonas", source=expand_env(args.fuente),
                              rotate=args.rotar)
    except ValueError as exc:
        print(f"Fuente inválida: {exc}")
        return 2
    frame = grab_frame(camera, args.segundo)
    if frame is None:
        print(f"No se pudo leer una imagen de {camera.safe_source}")
        return 1

    zones: list[list[tuple[int, int]]] = []
    current: list[tuple[int, int]] = []

    def on_mouse(event: int, x: int, y: int, *_: object) -> None:
        if event == cv2.EVENT_LBUTTONDOWN:
            current.append((x, y))
        elif event == cv2.EVENT_RBUTTONDOWN:
            if current:
                current.pop()
            elif zones:
                zones.pop()

    cv2.namedWindow(WINDOW, cv2.WINDOW_NORMAL)
    cv2.setMouseCallback(WINDOW, on_mouse)
    while True:
        cv2.imshow(WINDOW, draw(frame, zones, current))
        key = cv2.waitKey(30) & 0xFF
        if key in (13, 32):  # Enter o espacio
            if len(current) >= 3:
                zones.append(current.copy())
            current.clear()
        elif key == ord("r"):
            frame = grab_frame(camera, args.segundo) if camera.is_stream else frame
            if frame is None:
                print("Se perdió la imagen de la cámara")
                break
        elif key in (ord("q"), 27):
            break
        if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
            break
    cv2.destroyAllWindows()

    if len(current) >= 3:
        zones.append(current)  # una zona sin cerrar también vale
    if not zones:
        print("No se dibujó ninguna zona.")
        return 0
    height, width = frame.shape[:2]
    normalized = [[(x / width, y / height) for x, y in zone] for zone in zones]
    print(f"\nPega esto dentro de la cámara, en config.yaml ({len(zones)} zona(s)):\n")
    print(zones_yaml(normalized))
    return 0


if __name__ == "__main__":
    sys.exit(main())
