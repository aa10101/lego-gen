from pathlib import Path

import pytest

from app.brick import BrickParams, build_brick
from app.reconstruct import ReconstructError, analyze, parse_name

DATA = Path(__file__).parent / "data"


def test_parse_name():
    assert parse_name("BRICK 1X4 W. 4 KNOBS") == {"studs_x": 4, "studs_y": 1, "kind": "brick", "side_hint": True}
    assert parse_name("Plate 2 x 8")["kind"] == "plate"


@pytest.mark.skipif(not (DATA / "30414.png").exists(),
                    reason="lego.com product photo is not in git (copyright); copy it to tests/data to run")
def test_30414_brick_with_studs_on_side_from_photo():
    """lego.com photo of 30414: 1x4 brick, 4 solid top studs, 4 hollow studs on the side."""
    a = analyze((DATA / "30414.png").read_bytes(), "BRICK 1X4 W. 4 KNOBS", "Brick, Modified 1 x 4 with Studs on Side")
    assert a.features["top_studs"] == 4 and not a.features["top_studs_hollow"]
    assert a.features["side_studs"] == 4 and a.features["side_studs_hollow"]
    p = a.params
    assert (p["studs_x"], p["studs_y"], p["plates_high"]) == (4, 1, 3)
    assert p["side_studs"] and p["side_stud_hole_diameter"] == 3.2
    # LDraw reference for 30414: side studs span z 3.2..8.0 mm -> center 5.6 mm above the bottom
    assert p["side_stud_z"] == 5.6
    assert a.edges_png[:4] == b"\x89PNG" and a.detect_png[:4] == b"\x89PNG"

    solid = build_brick(BrickParams(**p)).val()
    bb = solid.BoundingBox()
    assert solid.isValid()
    assert abs(bb.xlen - 31.8) < 0.01 and abs(bb.ylen - (7.8 + 1.7)) < 0.01


def test_blank_image_is_rejected():
    import cv2
    import numpy as np

    ok, png = cv2.imencode(".png", np.full((200, 200, 3), 255, np.uint8))
    with pytest.raises(ReconstructError):
        analyze(png.tobytes(), "Brick 1 x 2")
