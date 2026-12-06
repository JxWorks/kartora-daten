# Kartora – Kartendaten

Offline-Pakete für die Kartora-App, je Bundesland: **Karte**, **Straßennetz** (fürs Routing)
und **Suche**. Ein GitHub-Workflow baut sie jeden Monat neu aus OpenStreetMap und veröffentlicht
sie als Release. Die App lädt die Dateien von dort. Es wird kein eigener Server gebraucht.

Kartendaten: © [OpenStreetMap-Mitwirkende](https://www.openstreetmap.org/copyright), Open Database License (ODbL).

## Länder freischalten

In [`pipeline/config/regions.json`](pipeline/config/regions.json) steht jedes Land mit `"enabled": true` oder
`false`. Ein Land freischalten geht direkt auf GitHub: Datei öffnen, auf den Stift klicken, `true` setzen
und speichern. Beim nächsten Bau (monatlich oder von Hand gestartet) kommt das Land ins Release,
**und die App zeigt es ohne Update an**. Größere Länder lassen sich wie Deutschland in Regionen
aufteilen. Geofabrik bietet dafür fertige Unterregionen an.

## Ablauf

- **Automatisch:** jeden Monat am 3. (`.github/workflows/build.yml`).
- **Von Hand:** *Actions → „Kartendaten bauen“ → Run workflow*.
  - Feld leer: alle freigeschalteten Länder. Das wird die neue „neueste“ Version, die die App benutzt.
  - Kürzel, z. B. `hb` (Bremen) oder `at` (Österreich): Testlauf als Vorab-Version. Die App merkt davon nichts.
- Jedes Land baut parallel auf einem eigenen GitHub-Server. Am Ende wird `manifest.json` zusammengeführt.

Die App liest `manifest.json` aus dem neuesten Release:
`https://github.com/JxWorks/kartora-daten/releases/latest/download/manifest.json`.
Jede Datei darin steht mit ihrer festen Release-Adresse und einer SHA-256-Prüfsumme drin.

## Pipeline

Steht in `pipeline/`, siehe [pipeline/README.md](pipeline/README.md). Lokal geht es so:

```bash
cd pipeline
pip install shapely osmium            # plus osmium-tool und Java 21
COUNTRY=de REGIONS=hb ./scripts/build.sh   # Test mit Bremen
COUNTRY=de ./scripts/build.sh              # ganz Deutschland (~60 GB Platz, 16 GB RAM)
COUNTRY=at ./scripts/build.sh              # Österreich
python3 scripts/make_manifest.py merge --dist dist --version test
```
