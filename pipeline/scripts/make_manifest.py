#!/usr/bin/env python3
"""Schreibt dist/manifest.json – die Liste, die die App lädt, um anzuzeigen,
welche Bundesländer es gibt, wie groß sie sind und ob ein Update vorliegt."""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from geo_common import load_geojson_geom, sha256_file  # noqa: E402

KINDS = (("map", "map.mbtiles"), ("graph", "graph.sqlite"), ("search", "search.sqlite"))


FILE_PREFIX = ""


def file_entry(dist: Path, name: str, kind: str):
    p = dist / name
    return {"kind": kind, "path": FILE_PREFIX + name, "bytes": p.stat().st_size, "sha256": sha256_file(p)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--dist", required=True)
    ap.add_argument("--regions-dir", required=True)
    ap.add_argument("--version", required=True, help="z. B. 2026-12-05")
    ap.add_argument("--osm-timestamp", default="")
    ap.add_argument("--file-prefix", default="",
                    help="Vor jeden Dateinamen gesetzt, z. B. die Download-Adresse des Releases")
    a = ap.parse_args()
    global FILE_PREFIX
    FILE_PREFIX = a.file_prefix

    cfg = json.loads(Path(a.config).read_text())
    dist = Path(a.dist)
    regions = []
    for r in cfg["regions"]:
        files = [file_entry(dist, f"{r['id']}.{suffix}", kind)
                 for kind, suffix in KINDS if (dist / f"{r['id']}.{suffix}").exists()]
        if not files:
            continue
        b = load_geojson_geom(Path(a.regions_dir) / f"{r['id']}.exact.geojson").bounds
        regions.append({
            "id": r["id"], "name": r["name"],
            "bounds": [round(v, 5) for v in b],
            "bytes": sum(f["bytes"] for f in files),
            "files": files,
        })
    manifest = {
        "schema": 1,
        "version": a.version,
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "osm_timestamp": a.osm_timestamp,
        "attribution": "© OpenStreetMap-Mitwirkende (ODbL)",
        "base": [file_entry(dist, "base.map.mbtiles", "map")] if (dist / "base.map.mbtiles").exists() else [],
        "regions": regions,
    }
    (dist / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(f"    manifest.json: {len(regions)} Regionen, Version {a.version}")


if __name__ == "__main__":
    main()
