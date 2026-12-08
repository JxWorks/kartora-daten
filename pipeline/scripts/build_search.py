#!/usr/bin/env python3
"""Baut aus einem Landes-Extrakt (.osm.pbf) eine Offline-Suchdatenbank:
   places(id, kind, name, detail, category, lat, lon, rank)
   places_fts(text)  – FTS4-Index, docid = places.id
kind: place | street | poi | address"""
import argparse
import json
import math
import re
import sqlite3
import unicodedata
from pathlib import Path

import osmium

PLACE_RANK = {"city": 1, "town": 2, "borough": 3, "suburb": 3, "village": 3, "quarter": 4, "city_block": 6,
              "hamlet": 5, "neighbourhood": 5, "locality": 6, "isolated_dwelling": 7}
POI_KEYS = ("amenity", "shop", "tourism", "leisure", "historic", "office", "craft", "healthcare")
POI_EXTRA = {("railway", "station"), ("railway", "halt"), ("public_transport", "station"),
             ("highway", "bus_stop"), ("aeroway", "aerodrome"), ("natural", "peak")}
EXTRA_KEYS = {
    "hours": ("opening_hours",), "phone": ("phone", "contact:phone"),
    "web": ("website", "contact:website", "url"), "wheelchair": ("wheelchair",),
    "cuisine": ("cuisine",), "outdoor": ("outdoor_seating",), "veg": ("diet:vegetarian",),
    "brand": ("brand",), "operator": ("operator",), "capacity": ("capacity",), "fee": ("fee",),
}
# Steckertypen an Ladesäulen (socket:<typ>=Anzahl) -> Anzeige in der App
SOCKETS = {"type2": "Typ 2", "type2_combo": "CCS", "chademo": "CHAdeMO", "tesla_supercharger": "Tesla",
           "schuko": "Schuko", "type1_combo": "CCS1", "type2_cable": "Typ 2 (Kabel)"}
# Ladesäulen und Tankstellen haben oft keinen Namen -> Marke/Betreiber oder Gattung nehmen
UNNAMED = {"charging_station": "Ladesäule", "fuel": "Tankstelle"}
# Gewicht für die Zuordnung „nächster Ort“: Städte ziehen weiter als Dörfer
TOWN_WEIGHT = {"city": 4.0, "town": 2.0, "village": 1.0}
# Ortsteile und Dörfer: „Hauptstraße 5 Büderich“ soll auch finden, wenn in der Adresse nur „Werl“ steht
LOCALITY_TYPES = {"suburb", "borough", "quarter", "village", "hamlet", "neighbourhood", "town"}
LOCALITY_KM = 2.5
STREET_TYPES = {"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified",
                "residential", "living_street", "pedestrian", "service", "track",
                "footway", "cycleway", "path", "road"}


def normalize(text: str) -> str:
    """Für die Suche: klein, ß->ss, Akzente/Umlaute weg (ü->u), 'str.'->'strasse'.
    Die App normalisiert Suchbegriffe genauso (SearchRepository.normalize)."""
    t = text.lower().replace("ß", "ss")
    t = "".join(ch for ch in unicodedata.normalize("NFD", t) if unicodedata.category(ch) != "Mn")
    t = re.sub(r"str\.", "strasse ", t)
    t = re.sub(r"\bstr\b", "strasse", t)
    return t


class Collector(osmium.SimpleHandler):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.rows = []
        self.streets = {}  # (name, gerundete Position) -> (lat, lon)
        self.towns = []    # (lat, lon, name, gewicht) – für „Straße, Ort“
        self.localities = []  # (lat, lon, name) – Ortsteile/Dörfer, nur als zusätzliche Suchwörter
        self.n = 0

    def flush(self, force=False):
        if len(self.rows) >= 20000 or (force and self.rows):
            self.db.executemany(
                "INSERT INTO places(kind,name,detail,category,lat,lon,rank,extra) VALUES (?,?,?,?,?,?,?,?)",
                self.rows)
            self.n += len(self.rows)
            self.rows.clear()

    def handle(self, tags, lat, lon):
        name = tags.get("name")
        if not name and tags.get("amenity") in UNNAMED:
            name = tags.get("brand") or tags.get("operator") or UNNAMED[tags["amenity"]]
        place = tags.get("place")
        if name and place in TOWN_WEIGHT:
            self.towns.append((lat, lon, name, TOWN_WEIGHT[place]))
        if name and place in LOCALITY_TYPES:
            self.localities.append((lat, lon, name))
        if name and place in PLACE_RANK:
            detail = tags.get("is_in:city") or tags.get("addr:city") or ""
            self.rows.append(("place", name, detail, place, lat, lon, PLACE_RANK[place], None))
        elif name and (any(k in tags for k in POI_KEYS) or
                       any(tags.get(k) == v for k, v in POI_EXTRA)):
            cat = next((f"{k}={tags[k]}" for k in POI_KEYS if k in tags), None) or \
                next(f"{k}={v}" for k, v in POI_EXTRA if tags.get(k) == v)
            self.rows.append(("poi", name, self.address(tags), cat, lat, lon, 20, self.extra(tags)))
        if "addr:housenumber" in tags and ("addr:street" in tags or "addr:place" in tags):
            street = tags.get("addr:street") or tags.get("addr:place")
            self.rows.append(("address", f"{street} {tags['addr:housenumber']}",
                              " ".join(filter(None, (tags.get("addr:postcode"), tags.get("addr:city")))),
                              None, lat, lon, 30, None))
        self.flush()

    @staticmethod
    def extra(tags):
        """Zusatzinfos für die Ort-Ansicht (Öffnungszeiten, Telefon, Website, Merkmale) als JSON."""
        e = {}
        for key, names in EXTRA_KEYS.items():
            v = next((tags[n] for n in names if n in tags), None)
            if v:
                e[key] = v[:300]
        sockets = []
        for key, title in SOCKETS.items():
            count = tags.get(f"socket:{key}")
            if count and count != "no":
                power = tags.get(f"socket:{key}:output", "")
                label = f"{count}× {title}" if count.isdigit() else title
                sockets.append(f"{label} {power}".strip())
        if sockets:
            e["sockets"] = ", ".join(sockets)[:300]
        return json.dumps(e, ensure_ascii=False, separators=(",", ":")) if e else None

    @staticmethod
    def address(tags):
        street = tags.get("addr:street")
        hn = tags.get("addr:housenumber")
        city = tags.get("addr:city")
        parts = [f"{street} {hn}".strip() if street else None, city]
        return ", ".join(p for p in parts if p)

    def node(self, n):
        if n.tags:
            self.handle({t.k: t.v for t in n.tags}, n.location.lat, n.location.lon)

    def way(self, w):
        if not w.tags:
            return
        tags = {t.k: t.v for t in w.tags}
        pts = [(nd.lat, nd.lon) for nd in w.nodes if nd.location.valid()]
        if not pts:
            return
        if len(pts) > 1 and pts[0] == pts[-1]:
            pts = pts[:-1]
        lat = sum(p[0] for p in pts) / len(pts)
        lon = sum(p[1] for p in pts) / len(pts)
        if tags.get("highway") in STREET_TYPES and "name" in tags:
            mid = pts[len(pts) // 2]
            # Straßen bestehen aus vielen Abschnitten: pro Name und ~1-km-Raster nur einmal
            key = (tags["name"], round(mid[0], 2), round(mid[1], 2))
            if key not in self.streets:
                self.streets[key] = (mid[0], mid[1])
            return
        self.handle(tags, lat, lon)


class TownIndex:
    """Findet zu einer Position den passenden Ort (Stadt/Gemeinde/Dorf) – gewichtete Nähe."""
    CELL = 0.1

    def __init__(self, towns):
        self.grid = {}
        for t in towns:
            self.grid.setdefault((int(t[0] // self.CELL), int(t[1] // self.CELL)), []).append(t)

    def find(self, lat, lon):
        cx, cy = int(lat // self.CELL), int(lon // self.CELL)
        best, best_score = None, 1e9
        k = math.cos(math.radians(lat))
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                for t in self.grid.get((cx + dx, cy + dy), ()):
                    d = math.hypot(t[0] - lat, (t[1] - lon) * k) * 111.0  # km
                    score = d / t[3]
                    if d < 25 and score < best_score:
                        best, best_score = t[2], score
        return best or ""


class NearestIndex:
    """Nächster Ortsteil/Dorf im Umkreis LOCALITY_KM (für zusätzliche Suchwörter)."""
    CELL = 0.05

    def __init__(self, points):
        self.grid = {}
        for p in points:
            self.grid.setdefault((int(p[0] // self.CELL), int(p[1] // self.CELL)), []).append(p)

    def find(self, lat, lon):
        cx, cy = int(lat // self.CELL), int(lon // self.CELL)
        k = math.cos(math.radians(lat))
        best, best_d = None, LOCALITY_KM
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for p in self.grid.get((cx + dx, cy + dy), ()):
                    d = math.hypot(p[0] - lat, (p[1] - lon) * k) * 111.0
                    if d < best_d:
                        best, best_d = p[2], d
        return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pbf")
    ap.add_argument("output")
    ap.add_argument("--name", default="region")
    a = ap.parse_args()

    out = Path(a.output)
    out.unlink(missing_ok=True)
    db = sqlite3.connect(out)
    db.executescript("""
        PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;
        CREATE TABLE metadata (name TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE places (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL,
            detail TEXT, category TEXT, lat REAL NOT NULL, lon REAL NOT NULL, rank INTEGER NOT NULL,
            extra TEXT);
        -- ohne eigene Textkopie (content="") und ohne Ranking-Tabelle: spart rund ein Drittel
        CREATE VIRTUAL TABLE places_fts USING fts4(text, content="", matchinfo=fts3, tokenize=unicode61);
    """)
    c = Collector(db)
    c.apply_file(a.pbf, locations=True, idx="flex_mem")
    c.flush(force=True)
    towns = TownIndex(c.towns)
    db.executemany(
        "INSERT INTO places(kind,name,detail,category,lat,lon,rank) VALUES ('street',?,?,NULL,?,?,10)",
        [(k[0], towns.find(v[0], v[1]), v[0], v[1]) for k, v in c.streets.items()])
    # Orte ohne Stadt in der Adresse ergänzen (POIs, Adressen, Ortsteile)
    fix = []
    for i, kind, name, detail, lat, lon in db.execute(
            "SELECT id, kind, name, coalesce(detail,''), lat, lon FROM places WHERE kind IN ('poi','address','place')"):
        if kind == "place" and detail:
            continue
        town = towns.find(lat, lon)
        if not town or town == name or town in detail:
            continue
        fix.append((f"{detail}, {town}" if detail else town, i))
        if len(fix) >= 50000:
            db.executemany("UPDATE places SET detail=? WHERE id=?", fix)
            fix.clear()
    db.executemany("UPDATE places SET detail=? WHERE id=?", fix)
    # FTS4 (statt FTS5), weil die eingebaute SQLite von Android nur FTS3/FTS4 sicher kann
    loc = NearestIndex(c.localities)

    def fts_rows():
        cur = db.cursor()
        for i, kind, text, lat, lon in cur.execute(
                "SELECT id, kind, name || ' ' || coalesce(detail,''), lat, lon FROM places"):
            if kind in ("address", "street", "poi"):
                extra = loc.find(lat, lon)
                if extra and extra not in text:
                    text = f"{text} {extra}"
            yield i, normalize(text)
    rows = list(fts_rows())
    db.executemany("INSERT INTO places_fts(docid, text) VALUES (?,?)", rows)
    del rows
    # Nur für die Kategorie-Suche („Bahnhöfe in der Nähe“): kleiner Teilindex über die POIs
    db.execute("CREATE INDEX poi_cat ON places(category, lat) WHERE kind = 'poi'")
    db.executemany("INSERT INTO metadata VALUES (?,?)", [("name", a.name), ("schema", "4")])
    db.commit()
    db.execute("INSERT INTO places_fts(places_fts) VALUES('optimize')")
    db.commit()
    db.execute("VACUUM")
    total = db.execute("SELECT count(*) FROM places").fetchone()[0]
    db.close()
    print(f"    {total} Einträge -> {out}")


if __name__ == "__main__":
    main()
