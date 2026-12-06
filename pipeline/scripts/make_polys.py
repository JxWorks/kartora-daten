#!/usr/bin/env python3
"""Holt die Grenzen der Regionen direkt aus den OSM-Daten (Verwaltungsgrenzen),
damit die Pipeline keine .poly-Dateien von Geofabrik braucht.

  make_polys.py <grenzen.osm.pbf> <land.json> <ausgabeordner>

<grenzen.osm.pbf> sollte mit `osmium tags-filter quelle.pbf r/boundary=administrative` vorgefiltert sein.
Pro Region wird <ausgabeordner>/<id>.geojson geschrieben. Gesucht wird eine Grenze mit
  admin_level = region.admin_level (Standard: 4 für Bundesländer, 2 wenn Region = ganzes Land)
  und name oder name:de = region.osm_name (Standard: region.name).
"""
import json
import sys
from pathlib import Path

import osmium
from shapely import wkb
from shapely.geometry import mapping
from shapely.ops import unary_union


class Boundaries(osmium.SimpleHandler):
    def __init__(self, wanted):
        super().__init__()
        self.wanted = wanted          # {(admin_level, name): region_id}
        self.found = {}               # region_id -> [Geometrien]
        self.level4 = []              # Rückfall für ganze Länder: alle Provinzen/Länder vereinigen
        self.factory = osmium.geom.WKBFactory()

    def area(self, a):
        if a.from_way():
            return
        tags = a.tags
        if tags.get("boundary") != "administrative":
            return
        level = tags.get("admin_level")
        if level == "4":
            try:
                self.level4.append(wkb.loads(self.factory.create_multipolygon(a), hex=True))
            except Exception:
                pass
        for name in (tags.get("name:de"), tags.get("name")):
            rid = self.wanted.get((level, name)) if name else None
            if rid:
                try:
                    geom = wkb.loads(self.factory.create_multipolygon(a), hex=True)
                except Exception as e:  # unvollständige Grenze
                    print(f"    Warnung: Grenze {name} nicht lesbar ({e})")
                    return
                self.found.setdefault(rid, []).append(geom)
                return


def main():
    pbf, country_json, out_dir = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    country = json.loads(Path(country_json).read_text())
    out_dir.mkdir(parents=True, exist_ok=True)
    wanted = {}
    for r in country["regions"]:
        whole = r["path"] == country["path"]
        level = str(r.get("admin_level", 2 if whole else 4))
        wanted[(level, r.get("osm_name", r["name"]))] = r["id"]

    h = Boundaries(wanted)
    h.apply_file(pbf, locations=True, idx="flex_mem")

    missing = []
    for r in country["regions"]:
        geoms = h.found.get(r["id"])
        if not geoms and r["path"] == country["path"] and h.level4:
            # Landesgrenze nicht gefunden (z. B. NL: Königreich vs. europäischer Teil): Provinzen vereinigen
            print(f"    {r['name']}: Landesgrenze fehlt, nehme Vereinigung von {len(h.level4)} Provinzen")
            geoms = [unary_union([g.buffer(0) for g in h.level4]).buffer(0.001)]
        if not geoms:
            missing.append(r["name"])
            continue
        geom = unary_union(geoms).buffer(0)
        fc = {"type": "FeatureCollection",
              "features": [{"type": "Feature", "properties": {"id": r["id"], "name": r["name"]},
                            "geometry": mapping(geom)}]}
        (out_dir / f"{r['id']}.geojson").write_text(json.dumps(fc))
        b = geom.bounds
        print(f"    {r['id']:>3}  {r['name']:<24} {b[0]:.2f},{b[1]:.2f} – {b[2]:.2f},{b[3]:.2f}")
    if missing:
        sys.exit(f"Keine Grenze gefunden für: {', '.join(missing)} "
                 "(in regions.json ggf. osm_name oder admin_level ergänzen)")


if __name__ == "__main__":
    main()
