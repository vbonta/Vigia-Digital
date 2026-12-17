import pytest
import yaml
from pydantic import ValidationError

from vigia_node.config import CameraConfig
from vigia_node.detection import Person
from vigia_node.zones import BedZones, contains, overlap, zones_yaml

MATTRESS = [(0.5, 0.4), (0.9, 0.4), (0.9, 0.8), (0.5, 0.8)]
L_SHAPE = [(0.0, 0.0), (1.0, 0.0), (1.0, 0.5), (0.5, 0.5), (0.5, 1.0), (0.0, 1.0)]


def lying_at(x1: float, y1: float, x2: float, y2: float) -> Person:
    return Person(bbox=(x1, y1, x2, y2), score=0.8)


def test_contains_square_and_concave_polygon():
    assert contains(MATTRESS, 0.7, 0.6)
    assert not contains(MATTRESS, 0.3, 0.6)
    assert contains(L_SHAPE, 0.25, 0.75)
    assert not contains(L_SHAPE, 0.75, 0.75)  # el hueco de la L


def test_overlap_fraction():
    assert overlap((0.55, 0.45, 0.85, 0.75), MATTRESS) == pytest.approx(1.0)
    assert overlap((0.3, 0.5, 0.7, 0.7), MATTRESS) == pytest.approx(0.5)
    assert overlap((0.0, 0.0, 0.2, 0.2), MATTRESS) == 0.0


def test_lying_in_bed_is_ignored_but_lying_on_the_floor_is_not():
    beds = BedZones([MATTRESS], min_aspect_ratio=1.33, min_overlap=0.5)
    in_bed = lying_at(0.55, 0.5, 0.88, 0.7)
    on_floor_beside = lying_at(0.1, 0.8, 0.45, 0.95)
    assert beds.exclude_lying_in_bed([in_bed, on_floor_beside]) == [on_floor_beside]


def test_standing_person_over_the_bed_area_is_kept():
    # Alguien de pie delante de la cama sigue contando para reconocer transiciones.
    beds = BedZones([MATTRESS], min_aspect_ratio=1.33, min_overlap=0.5)
    standing = Person(bbox=(0.65, 0.3, 0.75, 0.75), score=0.9)
    assert beds.exclude_lying_in_bed([standing]) == [standing]


def test_without_zones_nothing_is_filtered():
    persons = [lying_at(0.55, 0.5, 0.88, 0.7)]
    assert BedZones([], 1.33, 0.5).exclude_lying_in_bed(persons) is persons


def test_zones_yaml_round_trip():
    block = "id: cam\nroom_id: sala\nsource: webcam:0\n" + zones_yaml([MATTRESS], indent=0)
    camera = CameraConfig.model_validate(yaml.safe_load(block))
    assert camera.bed_zones == [MATTRESS]


def test_webcam_source():
    camera = CameraConfig(id="cam", room_id="sala", source="webcam:1")
    assert camera.is_webcam and camera.is_stream
    assert camera.capture_target == 1
    assert CameraConfig(id="cam", room_id="sala", source="clip.mp4").capture_target == "clip.mp4"


@pytest.mark.parametrize("source", ["webcam", "webcam:", "webcam:x"])
def test_rejects_malformed_webcam(source):
    with pytest.raises(ValidationError):
        CameraConfig(id="cam", room_id="sala", source=source)


@pytest.mark.parametrize(
    "zone",
    [
        [(0.1, 0.1), (0.9, 0.1)],  # dos puntos no forman un polígono
        [(0.1, 0.1), (1.2, 0.1), (0.5, 0.9)],  # fuera de la imagen
    ],
)
def test_rejects_invalid_zones(zone):
    with pytest.raises(ValidationError):
        CameraConfig(id="cam", room_id="sala", source="clip.mp4", bed_zones=[zone])
