# Kartora – Kartendaten

Offline-Pakete für die Kartora-App, je Bundesland: **Karte**, **Straßennetz** (fürs Routing)
und **Suche**. Ein GitHub-Workflow baut sie jeden Monat neu aus OpenStreetMap und veröffentlicht
sie als Release. Die App lädt die Dateien von dort. Es wird kein eigener Server gebraucht.

Kartendaten: © [OpenStreetMap-Mitwirkende](https://www.openstreetmap.org/copyright), Open Database License (ODbL).

## Ablauf

- **Automatisch:** jeden Monat am 3. (`.github/workflows/build.yml`).
- **Von Hand:** *Actions → „Kartendaten bauen“ → Run workflow*.
  - Feld leer: ganz Deutschland. Das wird die neue „neueste“ Version, die die App benutzt.
  - Ein Kürzel, z. B. `hb`: schneller Testlauf als Vorab-Version. Die App merkt davon nichts.

Die App liest `manifest.json` aus dem neuesten Release:
`https://github.com/JxWorks/kartora-daten/releases/latest/download/manifest.json`.
Jede Datei darin steht mit ihrer festen Release-Adresse und einer SHA-256-Prüfsumme drin.

## Pipeline

Steht in `pipeline/`, siehe [pipeline/README.md](pipeline/README.md). Lokal geht es so:

```bash
cd pipeline
pip install shapely osmium            # plus osmium-tool und Java 21
REGIONS=hb ./scripts/build.sh         # Test mit Bremen
./scripts/build.sh                    # ganz Deutschland (~60 GB Platz, 16 GB RAM)
```
