"""Neutral sample 3D models for the public planner's sandbox catalogue (PLANNER-3D-PUBLIC-S1).

Writes small GLB files built from plain boxes and cylinders into
``service_frontend/public/planner3d-samples/``. They stand in for approved product
models in development only (the dev sample catalogue, UAC AC-19); production
models come from the CRM catalogue. Same convention as an approved model
(contract 3.3): Y up, metres, origin at the centre of the base, front facing +Z,
bounding box equal to the product's size.

Run: ``python scripts/planner3d/make_sample_models.py`` (stdlib only).
"""
from __future__ import annotations

import json
import math
import struct
from pathlib import Path
from typing import Dict, List, Tuple

OUT = Path(__file__).resolve().parents[2] / "service_frontend" / "public" / "planner3d-samples"

# name -> (base colour RGBA, roughness, metalness)
MATERIALS: Dict[str, Tuple[Tuple[float, float, float, float], float, float]] = {
    "ceramic": ((0.95, 0.95, 0.94, 1.0), 0.25, 0.0),
    "panel": ((0.78, 0.76, 0.72, 1.0), 0.6, 0.0),
    "dark": ((0.30, 0.31, 0.33, 1.0), 0.5, 0.0),
    "metal": ((0.80, 0.81, 0.83, 1.0), 0.25, 0.9),
    "glass": ((0.75, 0.82, 0.85, 1.0), 0.05, 0.2),
}
MATERIAL_ORDER = list(MATERIALS)

Mesh = Tuple[List[float], List[float], List[int]]  # positions, normals, indices


def box(cx: float, cy: float, cz: float, sx: float, sy: float, sz: float) -> Mesh:
    """Axis-aligned box: centre x/z, BOTTOM y, sizes in metres."""
    x0, x1 = cx - sx / 2, cx + sx / 2
    y0, y1 = cy, cy + sy
    z0, z1 = cz - sz / 2, cz + sz / 2
    faces = [
        ((1, 0, 0), [(x1, y0, z1), (x1, y0, z0), (x1, y1, z0), (x1, y1, z1)]),
        ((-1, 0, 0), [(x0, y0, z0), (x0, y0, z1), (x0, y1, z1), (x0, y1, z0)]),
        ((0, 1, 0), [(x0, y1, z1), (x1, y1, z1), (x1, y1, z0), (x0, y1, z0)]),
        ((0, -1, 0), [(x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1)]),
        ((0, 0, 1), [(x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]),
        ((0, 0, -1), [(x1, y0, z0), (x0, y0, z0), (x0, y1, z0), (x1, y1, z0)]),
    ]
    pos: List[float] = []
    nor: List[float] = []
    idx: List[int] = []
    for normal, corners in faces:
        base = len(pos) // 3
        for corner in corners:
            pos.extend(corner)
            nor.extend(normal)
        idx.extend([base, base + 1, base + 2, base, base + 2, base + 3])
    return pos, nor, idx


def cylinder(cx: float, cy: float, cz: float, rx: float, rz: float, h: float, segments: int = 24) -> Mesh:
    """Upright elliptic cylinder (bottom at cy) with a top cap."""
    pos: List[float] = []
    nor: List[float] = []
    idx: List[int] = []
    for i in range(segments + 1):
        a = 2 * math.pi * i / segments
        x, z = math.cos(a), math.sin(a)
        for y in (cy, cy + h):
            pos.extend((cx + rx * x, y, cz + rz * z))
            nor.extend((x, 0.0, z))
    for i in range(segments):
        a, b = 2 * i, 2 * i + 2
        idx.extend([a, a + 1, b + 1, a, b + 1, b])
    centre = len(pos) // 3
    pos.extend((cx, cy + h, cz))
    nor.extend((0.0, 1.0, 0.0))
    ring = centre + 1
    for i in range(segments + 1):
        a = 2 * math.pi * i / segments
        pos.extend((cx + rx * math.cos(a), cy + h, cz + rz * math.sin(a)))
        nor.extend((0.0, 1.0, 0.0))
    for i in range(segments):
        idx.extend([centre, ring + i + 1, ring + i])
    return pos, nor, idx


def write_glb(path: Path, parts: List[Tuple[str, Mesh]]) -> None:
    binary = bytearray()
    buffer_views: List[dict] = []
    accessors: List[dict] = []
    primitives: List[dict] = []
    for material, (pos, nor, idx) in parts:
        def add_view(data: bytes, target: int) -> int:
            while len(binary) % 4:
                binary.append(0)
            buffer_views.append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(data), "target": target})
            binary.extend(data)
            return len(buffer_views) - 1

        xs, ys, zs = pos[0::3], pos[1::3], pos[2::3]
        p_view = add_view(struct.pack(f"<{len(pos)}f", *pos), 34962)
        accessors.append({
            "bufferView": p_view, "componentType": 5126, "count": len(pos) // 3, "type": "VEC3",
            "min": [min(xs), min(ys), min(zs)], "max": [max(xs), max(ys), max(zs)],
        })
        p_acc = len(accessors) - 1
        n_view = add_view(struct.pack(f"<{len(nor)}f", *nor), 34962)
        accessors.append({"bufferView": n_view, "componentType": 5126, "count": len(nor) // 3, "type": "VEC3"})
        n_acc = len(accessors) - 1
        i_view = add_view(struct.pack(f"<{len(idx)}H", *idx), 34963)
        accessors.append({"bufferView": i_view, "componentType": 5123, "count": len(idx), "type": "SCALAR"})
        primitives.append({
            "attributes": {"POSITION": p_acc, "NORMAL": n_acc},
            "indices": len(accessors) - 1,
            "material": MATERIAL_ORDER.index(material),
        })
    while len(binary) % 4:
        binary.append(0)
    gltf = {
        "asset": {"version": "2.0", "generator": "planner3d sample models"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": primitives}],
        "materials": [
            {"pbrMetallicRoughness": {"baseColorFactor": list(c), "roughnessFactor": r, "metallicFactor": m}}
            for c, r, m in (MATERIALS[name] for name in MATERIAL_ORDER)
        ],
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": buffer_views,
        "accessors": accessors,
    }
    json_bytes = json.dumps(gltf, separators=(",", ":")).encode()
    json_bytes += b" " * ((4 - len(json_bytes) % 4) % 4)
    total = 12 + 8 + len(json_bytes) + 8 + len(binary)
    out = struct.pack("<III", 0x46546C67, 2, total)
    out += struct.pack("<II", len(json_bytes), 0x4E4F534A) + json_bytes
    out += struct.pack("<II", len(binary), 0x004E4942) + bytes(binary)
    path.write_bytes(out)


def toilet() -> List[Tuple[str, Mesh]]:
    # 0.38 wide x 0.68 deep x 0.78 high; cistern at the back (-z), bowl in front.
    return [
        ("ceramic", box(0, 0, -0.26, 0.38, 0.78, 0.16)),
        ("ceramic", cylinder(0, 0, 0.08, 0.17, 0.26, 0.40)),
        ("panel", cylinder(0, 0.40, 0.08, 0.18, 0.26, 0.03)),
    ]


def vanity(width: float) -> List[Tuple[str, Mesh]]:
    return [
        ("panel", box(0, 0.10, 0, width, 0.70, 0.46)),
        ("dark", box(0, 0, -0.02, width - 0.04, 0.10, 0.40)),
        ("ceramic", box(0, 0.80, 0, width, 0.05, 0.46)),
        ("ceramic", cylinder(0, 0.78, 0.02, width * 0.28, 0.15, 0.07)),
        ("metal", box(0, 0.40, 0.235, width * 0.4, 0.02, 0.01)),
    ]


def mirror() -> List[Tuple[str, Mesh]]:
    return [
        ("panel", box(0, 0, 0, 0.60, 0.70, 0.13)),
        ("glass", box(0, 0.03, 0.065, 0.56, 0.64, 0.01)),
    ]


def shower_tray() -> List[Tuple[str, Mesh]]:
    return [
        ("ceramic", box(0, 0, 0, 0.90, 0.06, 0.90)),
        ("metal", cylinder(0, 0.06, 0, 0.05, 0.05, 0.002)),
    ]


def bathtub() -> List[Tuple[str, Mesh]]:
    return [
        ("ceramic", box(0, 0, 0, 1.70, 0.50, 0.75)),
        ("ceramic", box(0, 0.50, 0, 1.70, 0.08, 0.75)),
        ("glass", box(0, 0.40, 0, 1.50, 0.12, 0.55)),
        ("metal", box(0.70, 0.58, -0.30, 0.04, 0.0, 0.04)),
    ]


def tall_cabinet() -> List[Tuple[str, Mesh]]:
    return [
        ("panel", box(0, 0.08, 0, 0.40, 1.72, 0.35)),
        ("dark", box(0, 0, -0.02, 0.36, 0.08, 0.30)),
        ("metal", box(0.15, 0.90, 0.18, 0.015, 0.20, 0.01)),
    ]


MODELS = {
    "sample-toilet.glb": toilet,
    "sample-vanity-800.glb": lambda: vanity(0.80),
    "sample-vanity-600.glb": lambda: vanity(0.60),
    "sample-mirror.glb": mirror,
    "sample-shower-tray.glb": shower_tray,
    "sample-bathtub.glb": bathtub,
    "sample-tall-cabinet.glb": tall_cabinet,
}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, build in MODELS.items():
        parts = [(m, mesh) for m, mesh in build() if mesh[0]]
        write_glb(OUT / name, parts)
        print(f"wrote {OUT / name}")


if __name__ == "__main__":
    main()
