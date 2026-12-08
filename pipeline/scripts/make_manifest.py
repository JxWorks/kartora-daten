#!/usr/bin/env python3
"""Manifest für die App.

  make_manifest.py part  --country country.json --dist dist --regions-dir work/x/regions [--file-prefix URL]
      -> dist/part-<land>.json  (ein Land: Übersichtskarte + Regionen)
  make_manifest.py merge --dist dist --version 2026-12-06 [--config config/regions.json]
      -> dist/manifest.json     (alle part-*.json zusammengeführt)

manifest.json (schema 2):
  {
    "schema": 2, "version": "...", "generated": "...", "attribution": "...",
    "countries": [{"id": "de", "name": "Deutschland", "base": [Datei...]}, ...],
    "regions":   [{"id": "nw", "country": "de", "name": "...", "bounds": [...], "bytes": 123, "files": [Datei...]}, ...],
    "base": [Datei...]   # alle Übersichtskarten (für ältere App-Versionen)
  }
  Datei = {"kind": "map|route|search", "path": "<URL oder Name>", "bytes": n (Download), "size": n (entpackt),
           "sha256": "..." (der geladenen Datei), "gz": true (gepackt, nach dem Laden entpacken)}
  Länder-"base": Übersichtskarte und Fernstraßennetz (fern-xx.route) des Landes.
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

KINDS = (("map", "map.mbtiles"), ("route", "route.gz"), ("search", "search.sqlite.gz"))


def file_entry(dist: Path, name: str, kind: str, prefix: str):
    """gz-Dateien: bytes = Download, size = entpackt (aus dem gzip-Trailer; Dateien < 4 GB)."""
    from geo_common import sha256_file
    p = dist / name
    e = {"kind": kind, "path": prefix + name, "bytes": p.stat().st_size, "sha256": sha256_file(p)}
    if name.endswith(".gz"):
        with open(p, "rb") as f:
            f.seek(-4, 2)
            e["size"] = int.from_bytes(f.read(4), "little")
        e["gz"] = True
    else:
        e["size"] = e["bytes"]
    return e


def part(a):
    from geo_common import load_geojson_geom  # braucht shapely – nur hier nötig, nicht beim Zusammenführen
    country = json.loads(Path(a.country).read_text())
    dist = Path(a.dist)
    regions = []
    for r in country["regions"]:
        files = [file_entry(dist, f"{r['id']}.{suffix}", kind, a.file_prefix)
                 for kind, suffix in KINDS if (dist / f"{r['id']}.{suffix}").exists()]
        if not files:
            continue
        b = load_geojson_geom(Path(a.regions_dir) / f"{r['id']}.exact.geojson").bounds
        regions.append({
            "id": r["id"], "country": country["id"], "name": r["name"],
            "bounds": [round(v, 5) for v in b],
            "bytes": sum(f["bytes"] for f in files),
            "files": files,
        })
    base = [file_entry(dist, name, kind, a.file_prefix)
            for kind, name in (("map", f"base-{country['id']}.map.mbtiles"), ("route", f"fern-{country['id']}.route.gz"))
            if (dist / name).exists()]
    out = {"country": {"id": country["id"], "name": country["name"], "base": base},
           "regions": regions, "osm_timestamp": a.osm_timestamp}
    (dist / f"part-{country['id']}.json").write_text(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"    part-{country['id']}.json: {len(regions)} Regionen")


def merge(a):
    dist = Path(a.dist)
    order = []
    if a.config and Path(a.config).exists():
        order = [c["id"] for c in json.loads(Path(a.config).read_text())["countries"]]
    parts = [json.loads(p.read_text()) for p in sorted(dist.glob("part-*.json"))]
    if not parts:
        sys.exit("Keine part-*.json gefunden")
    parts.sort(key=lambda p: order.index(p["country"]["id"]) if p["country"]["id"] in order else 999)
    manifest = {
        "schema": 2,
        "version": a.version,
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "osm_timestamp": max((p.get("osm_timestamp") or "") for p in parts),
        "attribution": "© OpenStreetMap-Mitwirkende (ODbL)",
        "countries": [p["country"] for p in parts],
        "regions": [r for p in parts for r in p["regions"]],
        "base": [f for p in parts for f in p["country"]["base"]],
    }
    (dist / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(f"    manifest.json: {len(manifest['countries'])} Länder, {len(manifest['regions'])} Regionen, Version {a.version}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("part")
    p.add_argument("--country", required=True)
    p.add_argument("--dist", required=True)
    p.add_argument("--regions-dir", required=True)
    p.add_argument("--osm-timestamp", default="")
    p.add_argument("--file-prefix", default="")
    m = sub.add_parser("merge")
    m.add_argument("--dist", required=True)
    m.add_argument("--version", required=True)
    m.add_argument("--config", default=str(Path(__file__).resolve().parent.parent / "config" / "regions.json"))
    a = ap.parse_args()
    part(a) if a.cmd == "part" else merge(a)


if __name__ == "__main__":
    main()
