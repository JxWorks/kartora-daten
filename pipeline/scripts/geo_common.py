"""Gemeinsame Helfer für die Zuschnitt-Skripte."""
import hashlib
import json
from pathlib import Path

from shapely.geometry import shape
from shapely.ops import unary_union


def load_geojson_geom(path):
    fc = json.loads(Path(path).read_text())
    feats = fc["features"] if fc.get("type") == "FeatureCollection" else [fc]
    return unary_union([shape(f["geometry"]) for f in feats])


def sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


class Classifier:
    """Klassifiziert Kacheln gegen ein Polygon: 'in', 'out' oder 'edge'.
    Liegt die Elternkachel komplett innen/außen, erben alle Kinder das Ergebnis,
    so muss nur entlang der Grenze wirklich gerechnet werden."""

    def __init__(self, geom, bounds_fn, parent_fn):
        from shapely.prepared import prep
        self.geom = geom
        self.prepared = prep(geom)
        self.bounds_fn = bounds_fn
        self.parent_fn = parent_fn
        self.cache = {}

    def classify(self, key):
        c = self.cache.get(key)
        if c is not None:
            return c
        parent = self.parent_fn(key)
        if parent is not None:
            pc = self.classify(parent)
            if pc != "edge":
                self.cache[key] = pc
                return pc
        from shapely.geometry import box
        b = box(*self.bounds_fn(key))
        if self.prepared.contains(b):
            c = "in"
        elif self.prepared.intersects(b):
            c = "edge"
        else:
            c = "out"
        self.cache[key] = c
        return c
