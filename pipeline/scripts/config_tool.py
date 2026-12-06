#!/usr/bin/env python3
"""Hilfsprogramm für build.sh und den Workflow: liest config/regions.json.

  config_tool.py matrix [auswahl]        -> JSON-Liste der zu bauenden Länder (für GitHub-Matrix)
  config_tool.py country <id> [auswahl]  -> Land als JSON, Regionen ggf. auf die Auswahl gefiltert
  config_tool.py check                   -> prüft, dass alle Regions-IDs eindeutig sind

auswahl: leer = alle aktivierten Länder; sonst Länder- oder Regions-IDs, kommagetrennt
         (z. B. "hb" = nur Bremen, "at" = Österreich, auch wenn dort enabled=false steht).
"""
import json
import sys
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "config" / "regions.json"


def load():
    return json.loads(CONFIG.read_text())


def select(cfg, selection):
    want = [s.strip() for s in (selection or "").split(",") if s.strip()]
    out = []
    for c in cfg["countries"]:
        if not want:
            if c.get("enabled"):
                out.append(c)
            continue
        if c["id"] in want:
            out.append(c)
            continue
        regions = [r for r in c["regions"] if r["id"] in want]
        if regions:
            out.append({**c, "regions": regions})
    return out


def main():
    cmd = sys.argv[1]
    cfg = load()
    if cmd == "check":
        ids = [r["id"] for c in cfg["countries"] for r in c["regions"]]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            sys.exit(f"Doppelte Regions-IDs: {sorted(dupes)}")
        print(f"ok: {len(cfg['countries'])} Länder, {len(ids)} Regionen")
    elif cmd == "matrix":
        sel = select(cfg, sys.argv[2] if len(sys.argv) > 2 else "")
        if not sel:
            sys.exit("Auswahl passt zu keinem Land / keiner Region")
        print(json.dumps([c["id"] for c in sel]))
    elif cmd == "country":
        cid = sys.argv[2]
        sel = [c for c in select(cfg, sys.argv[3] if len(sys.argv) > 3 else "") if c["id"] == cid]
        if not sel:  # Land ausdrücklich angefordert, auch wenn nicht aktiviert
            sel = [c for c in cfg["countries"] if c["id"] == cid]
        if not sel:
            sys.exit(f"Unbekanntes Land: {cid}")
        print(json.dumps({**sel[0], "geofabrik": cfg["geofabrik"],
                          "mirror_extracts": cfg["mirror_extracts"], "mirror_polygons": cfg["mirror_polygons"]},
                         ensure_ascii=False))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
