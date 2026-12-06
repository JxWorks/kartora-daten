#!/usr/bin/env python3
"""Liest die Geofabrik-.poly-Dateien, erzeugt pro Bundesland
   - <id>.exact.geojson   (exakte Landesgrenze, für die Suche)
   - <id>.buffer.geojson  (Grenze + Puffer, für Karte und Routing)
und eine osmium-extract-Konfiguration für die exakten Landes-Extrakte."""
import argparse
import json
import math
import sys
from pathlib import Path

from shapely.affinity import scale
from shapely.geometry import Polygon, MultiPolygon, mapping
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).parent))
from geo_common import load_geojson_geom  # noqa: E402

KM_PER_DEG = 111.32


def parse_poly(path: Path):
    """Osmosis-.poly-Format: Name, dann Abschnitte (mit '!' = Loch), je mit END."""
    lines = [l.strip() for l in path.read_text().splitlines() if l.strip()]
    outers, holes = [], []
    i = 1  # erste Zeile = Name
    while i < len(lines) and lines[i] != "END":
        is_hole = lines[i].startswith("!")
        i += 1
        ring = []
        while lines[i] != "END":
            lon, lat = map(float, lines[i].split()[:2])
            ring.append((lon, lat))
            i += 1
        i += 1
        (holes if is_hole else outers).append(Polygon(ring))
    geom = unary_union(outers)
    for h in holes:
        geom = geom.difference(h)
    return geom


def buffer_km(geom, km: float):
    """Puffer in km. Für Deutschland reicht eine lokale Projektion (x * cos(lat))."""
    if km <= 0:
        return geom
    lat0 = geom.centroid.y
    fx = math.cos(math.radians(lat0))
    projected = scale(geom, xfact=fx, yfact=1.0, origin=(0, 0))
    buffered = projected.buffer(km / KM_PER_DEG, resolution=8).simplify(0.002)
    return scale(buffered, xfact=1 / fx, yfact=1.0, origin=(0, 0))


def write_geojson(path: Path, geom, props):
    fc = {"type": "FeatureCollection",
          "features": [{"type": "Feature", "properties": props, "geometry": mapping(geom)}]}
    path.write_text(json.dumps(fc))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True, help="Land als JSON (von config_tool.py country)")
    ap.add_argument("--poly-dir", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--pbf-out-dir", required=True)
    ap.add_argument("--buffer-km", type=float, default=10)
    a = ap.parse_args()

    cfg = json.loads(Path(a.config).read_text())
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    extracts = []
    all_buffers = []
    for r in cfg["regions"]:
        poly = Path(a.poly_dir) / f"{r['id']}.poly"
        exact = parse_poly(poly) if poly.exists() else load_geojson_geom(Path(a.poly_dir) / f"{r['id']}.geojson")
        buf = buffer_km(exact, a.buffer_km)
        all_buffers.append(buf)
        write_geojson(out / f"{r['id']}.exact.geojson", exact, {"id": r["id"], "name": r["name"]})
        write_geojson(out / f"{r['id']}.buffer.geojson", buf, {"id": r["id"], "name": r["name"]})
        extracts.append({
            "output": f"{r['id']}.osm.pbf",
            "polygon": {"file_name": str((out / f"{r['id']}.exact.geojson").resolve()),
                        "file_type": "geojson"},
        })
        print(f"  {r['id']:>2}  {r['name']:<24} Puffer {a.buffer_km:g} km")

    country = unary_union(all_buffers)
    if isinstance(country, Polygon):
        country = MultiPolygon([country])
    write_geojson(out / "country.buffer.geojson", country, {"id": "base-" + cfg["id"]})

    (out / "osmium-extract.json").write_text(json.dumps(
        {"directory": str(Path(a.pbf_out_dir).resolve()), "extracts": extracts}, indent=2))
    # Gepufferte Extrakte für das Straßennetz (Routen über die Landesgrenze)
    buffered = [{
        "output": f"{r['id']}.buffer.osm.pbf",
        "polygon": {"file_name": str((out / f"{r['id']}.buffer.geojson").resolve()), "file_type": "geojson"},
    } for r in cfg["regions"]]
    (out / "osmium-extract-buffer.json").write_text(json.dumps(
        {"directory": str(Path(a.pbf_out_dir).resolve()), "extracts": buffered}, indent=2))


if __name__ == "__main__":
    main()
