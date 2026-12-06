#!/usr/bin/env python3
"""Fest installierte Blitzer (highway=speed_camera) in die Straßennetz-Datenbank schreiben.
Die App zeigt sie nur auf der Karte an (Warnungen während der Fahrt sind in DE verboten)."""
import re
import sqlite3
import sys

import osmium


class Cams(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.rows = []

    def node(self, n):
        if n.tags.get("highway") == "speed_camera" and n.location.valid():
            m = re.match(r"^\s*(\d+)", n.tags.get("maxspeed", ""))
            self.rows.append((n.location.lat, n.location.lon, int(m.group(1)) if m else 0))


def main():
    pbf, db_path = sys.argv[1], sys.argv[2]
    h = Cams()
    h.apply_file(pbf)
    db = sqlite3.connect(db_path)
    db.execute("CREATE TABLE IF NOT EXISTS cameras (lat REAL NOT NULL, lon REAL NOT NULL, maxspeed INTEGER NOT NULL)")
    db.execute("DELETE FROM cameras")
    db.executemany("INSERT INTO cameras VALUES (?,?,?)", h.rows)
    db.commit()
    db.close()
    print(f"    {len(h.rows)} Blitzer -> {db_path}")


if __name__ == "__main__":
    main()
