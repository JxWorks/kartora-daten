#!/usr/bin/env python3
"""Baut aus einem (gepufferten) Landes-Extrakt das Straßennetz für den Kartora-Router.

Ausgabe: SQLite mit
  meta(key, value)
  names(id INTEGER PRIMARY KEY, name TEXT)
  nodes(id INTEGER PRIMARY KEY  -- OSM-Knoten-ID, lat REAL, lon REAL)
  edges(id INTEGER PRIMARY KEY, way INTEGER, a INTEGER, b INTEGER, flags INTEGER,
        dist REAL  -- Meter, speed INTEGER  -- km/h Auto (für Fahrzeit), cls INTEGER, name INTEGER,
        maxspeed INTEGER  -- erlaubtes Tempo laut OSM (0 = unbekannt/keins, 7 = Schrittgeschw.),
        lanes_fwd TEXT, lanes_bwd TEXT  -- Fahrspuren (OSM turn:lanes) je Richtung, z. B. "left|through|right",
        geom BLOB  -- int32-Paare (lat*1e6, lon*1e6) little-endian, inkl. a und b)

  restrictions(from_way, via, to_way, only)  -- Abbiegeverbote/-gebote fürs Auto (OSM type=restriction)

Knoten sind nur Kreuzungen und Wegenden; Zwischenpunkte stecken in geom.
Weil die Knoten-IDs echte OSM-IDs sind, kann die App die Netze mehrerer
Bundesländer einfach zusammenführen: Am Rand überlappen sie (Puffer) und
teilen sich dieselben Knoten.

flags: 1 Auto vorwärts, 2 Auto rückwärts, 4 Rad vorwärts, 8 Rad rückwärts,
       16 zu Fuß, 32 Kreisverkehr, 64 Autobahn/Kraftfahrstraße,
       128 Asphalt, 256 anderer befestigter Belag, 512 Schotter/Kies,
       1024 sonst unbefestigt, 2048 baulich getrennter Radweg an der Straße
"""
import argparse
import math
import re
import sqlite3
import struct
from array import array
from collections import Counter
from pathlib import Path

import osmium

CAR_FWD, CAR_BWD, BIKE_FWD, BIKE_BWD, FOOT, ROUNDABOUT, MOTORWAY = 1, 2, 4, 8, 16, 32, 64
ASPHALT, PAVED, GRAVEL, UNPAVED, SEPARATED_BIKE_LANE = 128, 256, 512, 1024, 2048
SURFACES = {
    ASPHALT: {"asphalt"},
    PAVED: {"paved", "concrete", "concrete:lanes", "concrete:plates", "paving_stones",
            "sett", "cobblestone", "unhewn_cobblestone", "metal", "wood", "rubber"},
    GRAVEL: {"gravel", "fine_gravel", "pebblestone"},
    UNPAVED: {"unpaved", "compacted", "ground", "earth", "dirt", "grass", "grass_paver",
              "sand", "mud", "rock", "shells", "woodchips", "clay"},
}
SURFACE_BITS = {surface: bit for bit, values in SURFACES.items() for surface in values}

# Straßenklasse -> (Klassen-Nr., Standardtempo Auto km/h)
CAR_CLASSES = {
    "motorway": (1, 120), "motorway_link": (1, 60),
    "trunk": (2, 90), "trunk_link": (2, 50),
    "primary": (3, 70), "primary_link": (3, 45),
    "secondary": (4, 60), "secondary_link": (4, 40),
    "tertiary": (5, 50), "tertiary_link": (5, 35),
    "unclassified": (6, 45), "residential": (7, 30), "living_street": (8, 10),
    "service": (9, 20), "road": (7, 30),
}
OTHER_CLASSES = {"track": 10, "cycleway": 11, "path": 12, "footway": 13, "pedestrian": 13,
                 "steps": 14, "bridleway": 12}
NO = {"no", "private", "agricultural", "forestry", "delivery", "destination_only_no"}


def speed_limit(tags, hw):
    """Erlaubtes Tempo für die Anzeige (km/h). 0 = nicht bekannt oder unbegrenzt."""
    v = (tags.get("maxspeed") or "").strip()
    m = re.match(r"^(\d+)(\s*mph)?$", v)
    if m:
        n = int(m.group(1))
        return round(n * 1.609) if m.group(2) else n
    if v in ("DE:urban", "AT:urban", "CH:urban", "urban"):
        return 50
    if v in ("DE:rural", "AT:rural", "rural"):
        return 100
    if v in ("walk", "DE:walk", "DE:living_street") or (not v and hw == "living_street"):
        return 7
    if v in ("DE:zone30", "DE:zone:30"):
        return 30
    return 0


def classify(tags):
    hw = tags.get("highway")
    if hw is None or tags.get("area") == "yes":
        return None
    if hw in CAR_CLASSES:
        cls, speed = CAR_CLASSES[hw]
    elif hw in OTHER_CLASSES:
        cls, speed = OTHER_CLASSES[hw], 0
    else:
        return None

    access = tags.get("access")
    vehicle = tags.get("vehicle", access)
    motor = tags.get("motor_vehicle", tags.get("motorcar", vehicle))
    bicycle = tags.get("bicycle", vehicle)
    foot = tags.get("foot", access)

    oneway = tags.get("oneway")
    roundabout = tags.get("junction") in ("roundabout", "circular")
    implied_oneway = roundabout or hw in ("motorway", "motorway_link")
    fwd_only = oneway in ("yes", "1", "true") or (implied_oneway and oneway != "no")
    bwd_only = oneway == "-1"

    flags = 0
    # Auto
    if hw in CAR_CLASSES and motor not in NO:
        if not bwd_only:
            flags |= CAR_FWD
        if not fwd_only:
            flags |= CAR_BWD
    # Fahrrad
    bike_ok = hw not in ("motorway", "motorway_link", "trunk", "trunk_link", "steps") \
        and tags.get("motorroad") != "yes" and bicycle not in NO
    if hw in ("footway", "pedestrian", "bridleway"):
        bike_ok = bicycle in ("yes", "designated", "permissive")
    if bike_ok:
        contra = tags.get("oneway:bicycle") == "no" or str(tags.get("cycleway", "")).startswith("opposite")
        if not bwd_only or contra:
            flags |= BIKE_FWD
        if not fwd_only or contra:
            flags |= BIKE_BWD
    # zu Fuß
    if hw not in ("motorway", "motorway_link", "trunk", "trunk_link") and tags.get("motorroad") != "yes" \
            and foot not in NO and tags.get("sidewalk") != "none_motorroad":
        flags |= FOOT

    if flags == 0:
        return None
    if flags & (BIKE_FWD | BIKE_BWD):
        flags |= SURFACE_BITS.get((tags.get("surface") or "").strip().lower(), 0)
        if any(tags.get(key) in ("track", "opposite_track")
               for key in ("cycleway", "cycleway:both", "cycleway:left", "cycleway:right")):
            flags |= SEPARATED_BIKE_LANE
    if roundabout:
        flags |= ROUNDABOUT
    if hw in ("motorway", "motorway_link") or tags.get("motorroad") == "yes":
        flags |= MOTORWAY

    if flags & (CAR_FWD | CAR_BWD):
        m = re.match(r"^\s*(\d+)", tags.get("maxspeed", ""))
        if m:
            speed = int(m.group(1))
        elif tags.get("maxspeed") in ("DE:urban", "urban"):
            speed = 50
        elif tags.get("maxspeed") in ("DE:rural", "rural"):
            speed = 100
        elif tags.get("maxspeed") in ("walk", "DE:walk"):
            speed = 7
        if hw not in ("motorway", "motorway_link", "trunk"):
            speed = round(speed * 0.85)  # Kreuzungen, Ampeln, Verkehr
        speed = max(5, min(speed, 130))
    else:
        speed = 0
    return flags, speed, cls, speed_limit(tags, hw) if flags & (CAR_FWD | CAR_BWD) else 0


def lanes_for(tags, oneway_fwd, oneway_bwd):
    """Fahrspuren je Richtung (Wegrichtung = vorwärts)."""
    fwd = tags.get("turn:lanes:forward") or (tags.get("turn:lanes") if not oneway_bwd else None)
    bwd = tags.get("turn:lanes:backward") or (tags.get("turn:lanes") if oneway_bwd else None)
    return (fwd or "").strip(), (bwd or "").strip()


class Ways(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.ways = []          # (way_id, flags, speed, cls, maxspeed, name, refs, lats, lons, lanes_fwd, lanes_bwd, dest)
        self.use = Counter()
        self.restrictions = []  # (from_way, via_node, to_way, only)

    def relation(self, r):
        tags = {t.k: t.v for t in r.tags}
        if tags.get("type") != "restriction":
            return
        kind = tags.get("restriction:motorcar") or tags.get("restriction")
        if not kind or not (kind.startswith("no_") or kind.startswith("only_")):
            return
        if "motorcar" in (tags.get("except") or "") or "motor_vehicle" in (tags.get("except") or ""):
            return
        frm = [m.ref for m in r.members if m.role == "from" and m.type == "w"]
        to = [m.ref for m in r.members if m.role == "to" and m.type == "w"]
        via = [m.ref for m in r.members if m.role == "via" and m.type == "n"]
        if len(frm) == 1 and len(to) == 1 and len(via) == 1:   # Via-Wege (selten) werden ignoriert
            self.restrictions.append((frm[0], via[0], to[0], 1 if kind.startswith("only_") else 0))

    def way(self, w):
        tags = {t.k: t.v for t in w.tags}
        c = classify(tags)
        if c is None:
            return
        refs, lats, lons = array("q"), array("i"), array("i")
        for n in w.nodes:
            if not n.location.valid():
                continue
            refs.append(n.ref)
            lats.append(round(n.location.lat * 1e6))
            lons.append(round(n.location.lon * 1e6))
        if len(refs) < 2:
            return
        name = tags.get("name") or tags.get("ref") or ""
        if tags.get("ref") and tags.get("name") and c[2] <= 3:  # c[2] = Klasse
            name = f"{tags['ref']} {tags['name']}"
        oneway = tags.get("oneway")
        lf, lb = lanes_for(tags, oneway in ("yes", "1", "true"), oneway == "-1")
        # Wegweiser (Autobahn-Ausfahrten, Zubringer): "A1|Hamburg;Bremen"
        dref = tags.get("destination:ref") or tags.get("destination:ref:forward") or ""
        dname = tags.get("destination") or tags.get("destination:forward") or ""
        dest = f"{dref}|{dname}"[:200] if (dref or dname) else None
        self.ways.append((w.id, *c, name, refs, lats, lons, lf, lb, dest))
        for r in refs:
            self.use[r] += 1
        self.use[refs[0]] += 1   # Enden sind immer Knoten
        self.use[refs[-1]] += 1


def haversine(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(a))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pbf")
    ap.add_argument("output")
    ap.add_argument("--name", default="region")
    a = ap.parse_args()

    h = Ways()
    h.apply_file(a.pbf, locations=True, idx="flex_mem")

    out = Path(a.output)
    out.unlink(missing_ok=True)
    db = sqlite3.connect(out)
    db.executescript("""
        PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE names (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE nodes (id INTEGER PRIMARY KEY, lat REAL NOT NULL, lon REAL NOT NULL);
        CREATE TABLE edges (id INTEGER PRIMARY KEY, way INTEGER NOT NULL, a INTEGER NOT NULL, b INTEGER NOT NULL,
            flags INTEGER NOT NULL, dist REAL NOT NULL, speed INTEGER NOT NULL, cls INTEGER NOT NULL,
            name INTEGER NOT NULL, maxspeed INTEGER NOT NULL DEFAULT 0, lanes_fwd TEXT, lanes_bwd TEXT, dest TEXT, geom BLOB NOT NULL);
        CREATE TABLE restrictions (from_way INTEGER NOT NULL, via INTEGER NOT NULL, to_way INTEGER NOT NULL, only INTEGER NOT NULL);
    """)
    names = {"": 0}
    nodes = {}
    edge_rows = []
    for way_id, flags, speed, cls, maxspeed, name, refs, lats, lons, lanes_fwd, lanes_bwd, dest in h.ways:
        if name not in names:
            names[name] = len(names)
        nid = names[name]
        start = 0
        for i in range(1, len(refs)):
            if i == len(refs) - 1 or h.use[refs[i]] > 1:
                if refs[start] == refs[i]:      # Schleife ohne Kreuzung: überspringen
                    start = i
                    continue
                dist = 0.0
                pts = []
                for j in range(start, i + 1):
                    pts.extend((lats[j], lons[j]))
                    if j > start:
                        dist += haversine(lats[j - 1] / 1e6, lons[j - 1] / 1e6, lats[j] / 1e6, lons[j] / 1e6)
                for j in (start, i):
                    nodes[refs[j]] = (lats[j] / 1e6, lons[j] / 1e6)
                # Spuren nur am Kantenende (vor der Kreuzung) sinnvoll; hier je Kante mitgeben
                edge_rows.append((way_id, refs[start], refs[i], flags, round(dist, 1), speed, cls, nid, maxspeed,
                                  lanes_fwd or None, lanes_bwd or None, dest, struct.pack(f"<{len(pts)}i", *pts)))
                start = i
        if len(edge_rows) > 50000:
            db.executemany("INSERT INTO edges(way,a,b,flags,dist,speed,cls,name,maxspeed,lanes_fwd,lanes_bwd,dest,geom) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", edge_rows)
            edge_rows.clear()
    db.executemany("INSERT INTO edges(way,a,b,flags,dist,speed,cls,name,maxspeed,lanes_fwd,lanes_bwd,dest,geom) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", edge_rows)
    db.executemany("INSERT INTO nodes VALUES (?,?,?)", ((k, v[0], v[1]) for k, v in nodes.items()))
    db.executemany("INSERT INTO names VALUES (?,?)", ((v, k) for k, v in names.items()))
    db.executemany("INSERT INTO restrictions VALUES (?,?,?,?)",
                   (r for r in h.restrictions if r[1] in nodes))
    n_edges = db.execute("SELECT count(*) FROM edges").fetchone()[0]
    db.executemany("INSERT INTO meta VALUES (?,?)", [
        ("name", a.name), ("schema", "4"), ("nodes", str(len(nodes))), ("edges", str(n_edges))])
    n_restr = db.execute("SELECT count(*) FROM restrictions").fetchone()[0]
    db.commit()
    db.execute("VACUUM")
    db.close()
    print(f"    {len(nodes)} Knoten, {n_edges} Kanten, {n_restr} Abbiegeregeln -> {out}")


if __name__ == "__main__":
    main()
