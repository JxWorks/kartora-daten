# Kartora – Datenpipeline

Macht aus den OpenStreetMap-Daten für Deutschland Offline-Pakete **pro Bundesland**:
Karte, Straßennetz und Suche. Alles läuft mit Open-Source-Werkzeugen auf deinem
eigenen Rechner oder als GitHub-Workflow. Die fertigen Dateien landen als Release in diesem Repo.

## Ergebnis (`dist/`)

| Datei | Inhalt | Format |
|---|---|---|
| `manifest.json` | Liste aller Bundesländer mit Größe, Version, SHA-256 | JSON |
| `base.map.mbtiles` | Übersichtskarte Deutschland, Zoom 0–7 (wird mit der App ausgeliefert) | MBTiles |
| `<id>.map.mbtiles` | Vektorkarte des Landes, Zoom 8–14, plus 10 km Rand | MBTiles (OpenMapTiles-Schema) |
| `<id>.graph.sqlite` | Straßennetz des Landes plus Rand, für den Kartora-Router (Auto, Rad, Fuß) | SQLite `nodes`, `edges`, `names` |
| `<id>.search.sqlite` | Orte, Straßen, Adressen, POIs mit Volltextindex (FTS4, läuft mit der SQLite jedes Android-Geräts) | SQLite + FTS4 |

`<id>` ist das Kürzel aus `config/regions.json` (`nw`, `be`, `by` …).

## Voraussetzungen

- **Java 25+** (für Planetiler, die Datei lädt das Skript selbst)
- **osmium-tool** (`brew install osmium-tool`)
- **Python 3** mit `pip install shapely osmium`
- ca. **60 GB** freier Speicher und **16 GB RAM** für ganz Deutschland

## Starten

```bash
./scripts/build.sh                          # alles
./scripts/build.sh --skip-download          # vorhandene Daten neu verarbeiten
./scripts/build.sh --only map               # nur Karte (map, routing, search)
BUFFER_KM=15 JAVA_MEM=12g ./scripts/build.sh
```

Ablauf:
1. Lädt die OSM-Daten des Landes (Geofabrik, sonst Spiegel openstreetmap.fr) und liest die Grenzen der Regionen direkt aus den OSM-Verwaltungsgrenzen (`make_polys.py`).
2. Legt um jede Landesgrenze einen Puffer (Standard 10 km).
3. **Karte:** Planetiler rendert *einmal* ganz Deutschland, danach wird pro Land zugeschnitten.
4. **Straßennetz:** osmium schneidet gepufferte Landes-Extrakte, `build_graph.py` macht daraus das Netz. Die Knoten sind OSM-IDs, deshalb verbinden sich die Netze benachbarter Länder in der App von selbst.
5. **Suche:** osmium schneidet exakte Landes-Extrakte, daraus entstehen die Suchdatenbanken.
6. Schreibt `manifest.json`.

**Warum einmal bauen und dann schneiden?** So sind Kacheln, die in zwei
Bundesländern vorkommen (z. B. am Rand von NRW und Niedersachsen), *byte-identisch*.
Die App kann alle geladenen Länder in **einen** gemeinsamen Speicher
zusammenführen, ohne doppelte Beschriftungen und ohne Lücken an der Grenze.
Durch den Puffer funktionieren auch Routen, die kurz über die Landesgrenze gehen.

Das Monatsupdate übernimmt der Workflow `.github/workflows/build.yml`.

## So laden und löschen die Apps Bundesländer

Die App hält *einen* gemeinsamen Datenbestand und merkt sich, welche Kachel zu
welchem Land gehört. Eine Kachel wird erst gelöscht, wenn kein geladenes Land sie
mehr braucht.

```sql
-- Lokale Datenbank der App: store.sqlite
CREATE TABLE regions (id TEXT PRIMARY KEY, version TEXT, bytes INTEGER, installed_at TEXT);

-- Karte (MapLibre liest diese Tabelle als lokale MBTiles-Quelle)
CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB,
                    PRIMARY KEY (zoom_level, tile_column, tile_row));
CREATE TABLE tile_owner (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, region TEXT,
                         PRIMARY KEY (zoom_level, tile_column, tile_row, region));

```

**Installieren** (nach Download und SHA-256-Prüfung):

```sql
ATTACH 'nw.map.mbtiles' AS pkg;
BEGIN;
INSERT OR IGNORE INTO tiles SELECT zoom_level, tile_column, tile_row, tile_data FROM pkg.tiles;
INSERT OR IGNORE INTO tile_owner SELECT zoom_level, tile_column, tile_row, 'nw' FROM pkg.tiles;
COMMIT;
DETACH pkg;
```
Straßennetz: `nw.graph.sqlite` als eigene Datei behalten. Die App lädt alle Netze und führt sie
über die OSM-Knoten-IDs zusammen.
Suche: `nw.search.sqlite` einfach als eigene Datei behalten. Die App fragt alle
geladenen Suchdatenbanken ab und mischt die Treffer.
Danach eine Zeile in `regions`, die Paketdateien löschen.

**Löschen:**

```sql
BEGIN;
DELETE FROM tile_owner WHERE region = 'nw';
DELETE FROM tiles WHERE NOT EXISTS (
  SELECT 1 FROM tile_owner o WHERE o.zoom_level = tiles.zoom_level
    AND o.tile_column = tiles.tile_column AND o.tile_row = tiles.tile_row);
DELETE FROM regions WHERE id = 'nw';
COMMIT;
VACUUM;   -- gibt den Speicher an das System zurück
```
Straßennetz: `nw.graph.sqlite` löschen.
Suche: `nw.search.sqlite` löschen.

**Update:** In `manifest.json` ist `version` neuer als in `regions.version` → in
der App „Update verfügbar“ anzeigen. Ein Update heißt: neues Paket laden, altes
Land löschen, neues installieren. Das geht in einer Transaktion, damit die Karte nie leer ist.

**Suchen** (Eingabe genauso normalisieren wie `build_search.py`: klein, ß→ss, Umlaute/Akzente weg, „str.“→„strasse“):

```sql
SELECT p.kind, p.name, p.detail, p.lat, p.lon
FROM places_fts f JOIN places p ON p.id = f.docid
WHERE places_fts MATCH 'haupt* strasse*'
ORDER BY p.rank LIMIT 30;
```

## Lizenz der Daten

OpenStreetMap-Daten stehen unter der **ODbL**. Die App muss sichtbar
„© OpenStreetMap-Mitwirkende“ anzeigen (steht auch in `manifest.json` → `attribution`).
Planetiler und osmium sind Open Source (Apache 2.0 / Boost).

## Dateien

```
config/regions.json         16 Bundesländer (Kürzel, Geofabrik-Name, Anzeigename)
scripts/build.sh            Steuert den ganzen Ablauf
scripts/regions_prepare.py  .poly -> GeoJSON (exakt + Puffer), osmium-Konfiguration
scripts/cut_mbtiles.py      Kartenkacheln pro Land ausschneiden
scripts/build_graph.py      Straßennetz pro Land (gepufferter Extrakt)
scripts/build_search.py     Suchdatenbank aus Landes-Extrakt
scripts/make_manifest.py    manifest.json mit Größen und Prüfsummen
```
