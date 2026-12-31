import os
import tempfile

from fastapi.testclient import TestClient

from app.brick import BrickParams, build_brick
from app.main import app


def test_2x4_dimensions():
    bb = build_brick(BrickParams()).val().BoundingBox()
    assert abs(bb.xlen - (2 * 8 - 0.2)) < 1e-6
    assert abs(bb.ylen - (4 * 8 - 0.2)) < 1e-6
    assert abs(bb.zlen - (9.6 + 1.7)) < 1e-6
    assert build_brick(BrickParams()).val().isValid()


def test_1x1_and_1xn_valid():
    for x, y in [(1, 1), (1, 4), (4, 1)]:
        assert build_brick(BrickParams(studs_x=x, studs_y=y)).val().isValid()


def test_api_stl():
    c = TestClient(app)
    r = c.post("/api/brick.stl", json={"studs_x": 2, "studs_y": 2})
    assert r.status_code == 200 and len(r.content) > 1000
    assert c.post("/api/brick.stl", json={"wall_thickness": 9}).status_code == 422

def test_round_and_tile_and_part_mapping():
    from app.parts import params_for_part

    assert build_brick(BrickParams(round=True, studs_x=2, studs_y=2, plates_high=1)).val().isValid()
    assert build_brick(BrickParams(round=True, studs_x=1, studs_y=1)).val().isValid()
    assert build_brick(BrickParams(studs=False, plates_high=1)).val().isValid()

    assert params_for_part("Plate 1 x 8") == {"studs_x": 1, "studs_y": 8, "plates_high": 1, "studs": True}
    assert params_for_part("Tile 2 x 3")["studs"] is False
    assert params_for_part("Brick 1 x 2 x 2")["plates_high"] == 6
    assert params_for_part("Brick, Round 1 x 1")["round"] is True
    assert params_for_part("Slope, Curved 4 x 2") is None
    assert params_for_part("Plate, Modified 2 x 4 with Pin Holes") is None
