"""Parametric Lego brick generator built on CadQuery."""
from __future__ import annotations

import cadquery as cq
from pydantic import BaseModel, Field


class BrickParams(BaseModel):
    # Brick size
    studs_x: int = Field(2, ge=1, le=16, description="Studs along X")
    studs_y: int = Field(4, ge=1, le=16, description="Studs along Y")
    plates_high: int = Field(3, ge=1, le=12, description="Height in plates (3 = brick, 1 = plate)")
    hollow: bool = Field(True, description="Hollow underside with tubes/posts")
    studs: bool = Field(True, description="Add top studs")
    round: bool = Field(False, description="Round brick/plate/tile; studs_x is the diameter in studs")

    # Standard Lego dimensions (mm)
    pitch: float = Field(8.0, gt=0)
    plate_height: float = Field(3.2, gt=0)
    stud_diameter: float = Field(4.8, gt=0)
    stud_height: float = Field(1.7, gt=0)
    wall_thickness: float = Field(1.2, gt=0)
    top_thickness: float = Field(1.0, gt=0)
    tube_outer_diameter: float = Field(6.51, gt=0)
    post_diameter: float = Field(3.2, gt=0, description="Center post for 1-wide bricks")

    # 3D printing tolerances (defaults tuned for Bambu Lab X2D, 0.4 mm nozzle)
    clearance: float = Field(0.1, ge=0, le=0.5, description="Outer shrink per side, mm")
    stud_clearance: float = Field(0.05, ge=0, le=0.5, description="Stud radius shrink, mm")
    tube_clearance: float = Field(0.1, ge=0, le=0.5, description="Tube radius shrink, mm")
    wall_clearance: float = Field(0.0, ge=0, le=0.5, description="Extra wall thickness compensation, mm")
    stud_hole_diameter: float = Field(0.0, ge=0, description="Hole through studs (0 = solid)")

    # Studs on the front long face (-Y), one per stud along X (e.g. 30414 "Brick 1 x 4 with Studs on Side")
    side_studs: bool = Field(False, description="Studs on the front side face")
    side_stud_z: float = Field(4.8, gt=0, description="Side stud center height above the bottom, mm")
    side_stud_hole_diameter: float = Field(0.0, ge=0, description="Hole in side studs (0 = solid)")


def _add_side_studs(body: cq.Workplane, p: BrickParams, width: float, height: float, x0: float) -> cq.Workplane:
    r = p.stud_diameter / 2 - p.stud_clearance
    if p.side_stud_z - r < 0 or p.side_stud_z + r > height:
        raise ValueError("side_stud_z puts the side studs outside the brick face")
    face_y = -width / 2
    for i in range(p.studs_x):
        base = cq.Vector(x0 + i * p.pitch, face_y, p.side_stud_z)
        stud = cq.Solid.makeCylinder(r, p.stud_height, base, cq.Vector(0, -1, 0))
        if p.side_stud_hole_diameter > 0:
            if p.side_stud_hole_diameter >= 2 * r:
                raise ValueError("side_stud_hole_diameter must be smaller than the stud")
            stud = stud.cut(cq.Solid.makeCylinder(p.side_stud_hole_diameter / 2, p.stud_height, base, cq.Vector(0, -1, 0)))
        body = body.union(cq.Workplane("XY").add(stud))
    return body


def build_brick(p: BrickParams) -> cq.Workplane:
    length = p.studs_x * p.pitch - 2 * p.clearance
    width = p.studs_y * p.pitch - 2 * p.clearance
    height = p.plates_high * p.plate_height
    wall = p.wall_thickness + p.wall_clearance

    if p.round:
        return _build_round(p, height, wall)

    if wall * 2 >= min(length, width):
        raise ValueError("wall_thickness too large for this brick size")
    if p.top_thickness >= height:
        raise ValueError("top_thickness must be smaller than brick height")

    # Origin at the bottom-center of the brick.
    body = cq.Workplane("XY").box(length, width, height, centered=(True, True, False))

    x0 = -(p.studs_x - 1) * p.pitch / 2
    y0 = -(p.studs_y - 1) * p.pitch / 2

    if p.hollow:
        cavity = (
            cq.Workplane("XY")
            .box(length - 2 * wall, width - 2 * wall, height - p.top_thickness, centered=(True, True, False))
        )
        body = body.cut(cavity)

        inner_h = height - p.top_thickness
        tube_r = p.tube_outer_diameter / 2 - p.tube_clearance
        tube_ir = p.stud_diameter / 2  # tube bore accepts the stud
        if p.studs_x >= 2 and p.studs_y >= 2:
            pts = [
                (x0 + (i + 0.5) * p.pitch, y0 + (j + 0.5) * p.pitch)
                for i in range(p.studs_x - 1)
                for j in range(p.studs_y - 1)
            ]
            tubes = cq.Workplane("XY").pushPoints(pts).circle(tube_r).circle(tube_ir).extrude(inner_h)
            body = body.union(tubes)
        elif p.studs_x * p.studs_y > 1:
            n = max(p.studs_x, p.studs_y)
            along_x = p.studs_x > 1
            pts = [
                ((x0 + (i + 0.5) * p.pitch, 0.0) if along_x else (0.0, y0 + (i + 0.5) * p.pitch))
                for i in range(n - 1)
            ]
            posts = cq.Workplane("XY").pushPoints(pts).circle(p.post_diameter / 2).extrude(inner_h)
            body = body.union(posts)

    if p.studs:
        pts = [(x0 + i * p.pitch, y0 + j * p.pitch) for i in range(p.studs_x) for j in range(p.studs_y)]
        studs = (
            cq.Workplane("XY")
            .workplane(offset=height)
            .pushPoints(pts)
            .circle(p.stud_diameter / 2 - p.stud_clearance)
            .extrude(p.stud_height)
        )
        if p.stud_hole_diameter > 0:
            hole = (
                cq.Workplane("XY")
                .workplane(offset=height)
                .pushPoints(pts)
                .circle(p.stud_hole_diameter / 2)
                .extrude(p.stud_height)
            )
            studs = studs.cut(hole)
        body = body.union(studs)

    if p.side_studs:
        body = _add_side_studs(body, p, width, height, x0)

    return body


def _build_round(p: BrickParams, height: float, wall: float) -> cq.Workplane:
    d = p.studs_x * p.pitch - 2 * p.clearance
    if wall * 2 >= d:
        raise ValueError("wall_thickness too large for this brick size")
    body = cq.Workplane("XY").circle(d / 2).extrude(height)
    if p.hollow:
        inner_h = height - p.top_thickness
        body = body.cut(cq.Workplane("XY").circle(d / 2 - wall).extrude(inner_h))
        if p.studs_x >= 2:  # 2x2 and larger round parts have a center tube
            tube = (
                cq.Workplane("XY")
                .circle(p.tube_outer_diameter / 2 - p.tube_clearance)
                .circle(p.stud_diameter / 2)
                .extrude(inner_h)
            )
            body = body.union(tube)
    if p.studs:
        stud = (
            cq.Workplane("XY")
            .workplane(offset=height)
            .circle(p.stud_diameter / 2 - p.stud_clearance)
            .extrude(p.stud_height)
        )
        if p.stud_hole_diameter > 0:
            stud = stud.cut(
                cq.Workplane("XY").workplane(offset=height).circle(p.stud_hole_diameter / 2).extrude(p.stud_height)
            )
        body = body.union(stud)
    return body


def brick_to_stl(p: BrickParams, path: str, tolerance: float = 0.01, angular_tolerance: float = 0.1) -> None:
    cq.exporters.export(
        build_brick(p), path, exportType="STL", tolerance=tolerance, angularTolerance=angular_tolerance
    )

