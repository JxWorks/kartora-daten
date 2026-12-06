#!/usr/bin/env bash
# Kartora-Datenpipeline: OSM Deutschland -> Pakete pro Bundesland
#
#   ./scripts/build.sh                      # alles bauen (ganz Deutschland)
#   REGIONS=hb ./scripts/build.sh           # nur Bremen (Test)
#   ./scripts/build.sh --skip-download --only map,search
#
# Benötigt: curl, python3 (shapely, osmium), osmium-tool, Java 21+
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONFIG="${CONFIG:-$ROOT/config/regions.json}"
WORK="${WORK:-$ROOT/work}"
DIST="${DIST:-$ROOT/dist}"
BUFFER_KM="${BUFFER_KM:-10}"          # Rand der Nachbarländer in Karte + Straßennetz
BASE_MAXZOOM="${BASE_MAXZOOM:-7}"     # Übersichtskarte (immer in der App)
MAXZOOM="${MAXZOOM:-14}"
JAVA_MEM="${JAVA_MEM:-8g}"
VERSION="${VERSION:-$(date +%Y-%m-%d)}"
PARALLEL="${PARALLEL:-3}"             # Länder gleichzeitig (Straßennetz, Suche)
FILE_PREFIX="${FILE_PREFIX:-}"        # z. B. https://github.com/<owner>/<repo>/releases/download/<tag>/

SKIP_DOWNLOAD=0
ONLY="map,graph,search"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --skip-download) SKIP_DOWNLOAD=1 ;;
    --only) ONLY="$2"; shift ;;
    *) echo "Unbekannte Option: $1"; exit 1 ;;
  esac
  shift
done
want() { [[ ",$ONLY," == *",$1,"* ]]; }
step() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

PY="python3"
S="$ROOT/scripts"
mkdir -p "$WORK"/{poly,regions,pbf} "$DIST"
COUNTRY_PBF="$WORK/source.osm.pbf"

# Optional nur bestimmte Länder bauen (bei genau einem Land wird nur dieses als Quelle geladen)
if [[ -n "${REGIONS:-}" ]]; then
  $PY - "$CONFIG" "$REGIONS" "$WORK/regions.selected.json" <<'PYEOF'
import json, sys
cfg = json.load(open(sys.argv[1])); want = sys.argv[2].split(",")
cfg["regions"] = [r for r in cfg["regions"] if r["id"] in want]
if not cfg["regions"]: sys.exit("REGIONS passt zu keinem Eintrag in regions.json")
if len(cfg["regions"]) == 1:
    cfg["country_pbf"] = f'{cfg["geofabrik_base"]}/{cfg["regions"][0]["slug"]}-latest.osm.pbf'
json.dump(cfg, open(sys.argv[3], "w"), ensure_ascii=False)
PYEOF
  CONFIG="$WORK/regions.selected.json"
fi
IDS=$($PY -c "import json;print(' '.join(r['id'] for r in json.load(open('$CONFIG'))['regions']))")
SLUGS=$($PY -c "import json;print(' '.join(r['slug'] for r in json.load(open('$CONFIG'))['regions']))")
GF_BASE=$($PY -c "import json;print(json.load(open('$CONFIG'))['geofabrik_base'])")
GF_PBF=$($PY -c "import json;print(json.load(open('$CONFIG'))['country_pbf'])")

# ---------------------------------------------------------------- 1. Download
if [[ $SKIP_DOWNLOAD -eq 0 ]]; then
  step "Lade OSM-Daten ($GF_PBF)"
  curl -fL --retry 3 -o "$COUNTRY_PBF" "$GF_PBF"
  expected=$(curl -fsL "$GF_PBF.md5" | cut -d' ' -f1)
  actual=$(md5sum "$COUNTRY_PBF" | cut -d' ' -f1)
  [[ "$expected" == "$actual" ]] || { echo "MD5 stimmt nicht – Download beschädigt"; exit 1; }
  step "Lade Landesgrenzen (.poly)"
  for slug in $SLUGS; do
    curl -fsL --retry 3 -o "$WORK/poly/$slug.poly" "$GF_BASE/$slug.poly"
  done
fi
OSM_TS=$(osmium fileinfo -g header.option.osmosis_replication_timestamp "$COUNTRY_PBF" 2>/dev/null || true)

# ------------------------------------------------------- 2. Grenzen + Puffer
step "Bereite Regionen vor (Puffer ${BUFFER_KM} km)"
$PY "$S/regions_prepare.py" --config "$CONFIG" --poly-dir "$WORK/poly" \
  --out-dir "$WORK/regions" --pbf-out-dir "$WORK/pbf" --buffer-km "$BUFFER_KM"

# ------------------------------------------------------------- 3. Karte
if want map; then
  step "Rendere Vektorkacheln (Planetiler, z0–$MAXZOOM)"
  if [[ ! -f "$WORK/planetiler.jar" ]]; then
    curl -fL -o "$WORK/planetiler.jar" \
      https://github.com/onthegomap/planetiler/releases/latest/download/planetiler.jar
  fi
  java -Xmx"$JAVA_MEM" -jar "$WORK/planetiler.jar" \
    --osm_path="$COUNTRY_PBF" --output="$WORK/all.mbtiles" \
    --download --download_dir="$WORK/sources" --maxzoom="$MAXZOOM" --force
  step "Übersichtskarte (z0–$BASE_MAXZOOM)"
  $PY "$S/cut_mbtiles.py" "$WORK/all.mbtiles" "$WORK/regions/country.buffer.geojson" \
    "$DIST/base.map.mbtiles" --minzoom 0 --maxzoom "$BASE_MAXZOOM" --name base
  for id in $IDS; do
    step "Karte: $id"
    $PY "$S/cut_mbtiles.py" "$WORK/all.mbtiles" "$WORK/regions/$id.buffer.geojson" \
      "$DIST/$id.map.mbtiles" --minzoom $((BASE_MAXZOOM + 1)) --maxzoom "$MAXZOOM" --name "$id"
  done
  rm -f "$WORK/all.mbtiles"   # Platz sparen
fi

# ------------------------------------------------ 4. Straßennetz (Routing)
if want graph; then
  step "Schneide gepufferte Extrakte (osmium)"
  osmium extract -c "$WORK/regions/osmium-extract-buffer.json" --overwrite -s smart "$COUNTRY_PBF"
  step "Straßennetze (${PARALLEL} parallel)"
  printf '%s\n' $IDS | xargs -P "$PARALLEL" -I{} sh -c \
    "$PY '$S/build_graph.py' '$WORK/pbf/{}.buffer.osm.pbf' '$DIST/{}.graph.sqlite' --name {} && rm -f '$WORK/pbf/{}.buffer.osm.pbf'"
fi

# ------------------------------------------------------------- 5. Suche
if want search; then
  step "Schneide Landes-Extrakte (osmium)"
  osmium extract -c "$WORK/regions/osmium-extract.json" --overwrite -s smart "$COUNTRY_PBF"
  step "Suchdatenbanken (${PARALLEL} parallel)"
  printf '%s\n' $IDS | xargs -P "$PARALLEL" -I{} sh -c \
    "$PY '$S/build_search.py' '$WORK/pbf/{}.osm.pbf' '$DIST/{}.search.sqlite' --name {} && rm -f '$WORK/pbf/{}.osm.pbf'"
fi

# ---------------------------------------------------------- 6. Manifest
step "Manifest"
$PY "$S/make_manifest.py" --config "$CONFIG" --dist "$DIST" --regions-dir "$WORK/regions" \
  --version "$VERSION" --osm-timestamp "$OSM_TS" --file-prefix "$FILE_PREFIX"

step "Fertig."
du -sh "$DIST"/* | sort -k2
