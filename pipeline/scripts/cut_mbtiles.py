#!/usr/bin/env python3
"""Schneidet aus einer großen MBTiles-Datei (z. B. ganz Deutschland) alle Kacheln
heraus, die ein Polygon berühren. Weil alle Pakete aus derselben Quelldatei
stammen, sind Kacheln am Rand zweier Bundesländer byte-identisch – die App kann
sie gefahrlos zusammenführen."""
import argparse
import json
import math
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from geo_common import Classifier, load_geojson_geom  # noqa: E402


def tile_bounds(key):
    z, x, y = key  # XYZ-Schema
    n = 2 ** z

    def lat(yy):
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * yy / n))))
    return (x / n * 360 - 180, lat(y + 1), (x + 1) / n * 360 - 180, lat(y))


def tile_parent(key):
    z, x, y = key
    return None if z == 0 else (z - 1, x // 2, y // 2)


def lonlat_to_tile(lon, lat, z):
    n = 2 ** z
    lat = max(min(lat, 85.0511), -85.0511)
    x = int((lon + 180) / 360 * n)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return min(max(x, 0), n - 1), min(max(y, 0), n - 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("polygon", help="GeoJSON-Polygon")
    ap.add_argument("output")
    ap.add_argument("--minzoom", type=int, default=0)
    ap.add_argument("--maxzoom", type=int, default=14)
    ap.add_argument("--name", default="region")
    a = ap.parse_args()

    geom = load_geojson_geom(a.polygon)
    cls = Classifier(geom, tile_bounds, tile_parent)
    minlon, minlat, maxlon, maxlat = geom.bounds

    out = Path(a.output)
    out.unlink(missing_ok=True)
    src = sqlite3.connect(f"file:{a.source}?mode=ro", uri=True)
    dst = sqlite3.connect(out)
    dst.executescript("""
        PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;
        CREATE TABLE metadata (name TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB);
    """)

    total = 0
    for z in range(a.minzoom, a.maxzoom + 1):
        x0, y0 = lonlat_to_tile(minlon, maxlat, z)
        x1, y1 = lonlat_to_tile(maxlon, minlat, z)
        n = 2 ** z
        # MBTiles speichert TMS-Zeilen: tile_row = 2^z - 1 - y
        rows = src.execute(
            "SELECT tile_column, tile_row, tile_data FROM tiles "
            "WHERE zoom_level=? AND tile_column BETWEEN ? AND ? AND tile_row BETWEEN ? AND ?",
            (z, x0, x1, n - 1 - y1, n - 1 - y0))
        batch = []
        for col, trow, data in rows:
            if cls.classify((z, col, n - 1 - trow)) != "out":
                batch.append((z, col, trow, data))
        dst.executemany("INSERT INTO tiles VALUES (?,?,?,?)", batch)
        total += len(batch)
        print(f"    z{z:<2} {len(batch):>8} Kacheln", flush=True)

    meta = dict(src.execute("SELECT name, value FROM metadata").fetchall())
    meta.update({
        "name": a.name,
        "minzoom": str(a.minzoom),
        "maxzoom": str(a.maxzoom),
        "bounds": ",".join(f"{v:.5f}" for v in (minlon, minlat, maxlon, maxlat)),
    })
    dst.executemany("INSERT INTO metadata VALUES (?,?)", meta.items())
    dst.execute("CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row)")
    dst.commit()
    dst.execute("VACUUM")
    dst.close()
    print(f"    = {total} Kacheln -> {out}")


if __name__ == "__main__":
    main()
