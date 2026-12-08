#!/usr/bin/env bash
# Kartora-Datenpipeline: OSM -> Offline-Pakete eines Landes (pro Region: Karte, Straßennetz, Suche)
#
#   COUNTRY=de ./scripts/build.sh                  # Deutschland (alle Bundesländer)
#   COUNTRY=de REGIONS=hb ./scripts/build.sh       # nur Bremen (schneller Test)
#   COUNTRY=at ./scripts/build.sh                  # Österreich
#   ./scripts/build.sh --skip-download --only map,search
#
# Ergebnis in dist/: <region>.map.mbtiles, <region>.graph.sqlite, <region>.search.sqlite,
# base-<land>.map.mbtiles (Übersicht) und part-<land>.json (Teil des Manifests).
# Benötigt: curl, python3 (shapely, osmium), osmium-tool, Java 25+
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
COUNTRY="${COUNTRY:-de}"
REGIONS="${REGIONS:-}"
WORK="${WORK:-$ROOT/work/$COUNTRY}"
DIST="${DIST:-$ROOT/dist}"
BUFFER_KM="${BUFFER_KM:-10}"          # Rand der Nachbarregionen in Karte + Straßennetz
BASE_MAXZOOM="${BASE_MAXZOOM:-7}"     # Übersichtskarte
MAXZOOM="${MAXZOOM:-14}"
JAVA_MEM="${JAVA_MEM:-8g}"
PARALLEL="${PARALLEL:-3}"             # Regionen gleichzeitig (Straßennetz, Suche)
EXTRACT_BATCH="${EXTRACT_BATCH:-4}"   # osmium-Extrakte je Durchlauf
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

# Land (ggf. auf einzelne Regionen gefiltert) aus der Konfiguration
$PY "$S/config_tool.py" country "$COUNTRY" "$REGIONS" > "$WORK/country.json"
cfg() { $PY -c "import json,sys;c=json.load(open('$WORK/country.json'));print($1)"; }
IDS=$(cfg "' '.join(r['id'] for r in c['regions'])")
GEOFABRIK=$(cfg "c['geofabrik']")
MIRROR_EX=$(cfg "c['mirror_extracts']")
# Quelle: das ganze Land – bei genau einer ausgewählten Region nur diese (schneller Test)
SRC_PATH=$(cfg "c['regions'][0]['path'] if '$REGIONS' and len(c['regions'])==1 else c['path']")
SOURCE_PBF="$WORK/source.osm.pbf"
echo "Land: $COUNTRY · Regionen: $IDS · Quelle: $SRC_PATH"

fetch() { # fetch <ziel> <url> [<ausweich-url> ...]  – erste Quelle, die klappt
  local target="$1"; shift
  local first=1
  for url in "$@"; do
    [[ $first -eq 1 ]] || echo "  -> Ausweichquelle: $url"
    # Geofabrik lehnt manche Server zeitweise ab: dort länger und öfter versuchen
    local tries=3; [[ $first -eq 1 ]] && tries=8
    if curl -fL --retry "$tries" --retry-all-errors --retry-delay 30 --connect-timeout 30 -o "$target" "$url"; then
      return 0
    fi
    first=0
  done
  return 1
}

# ---------------------------------------------------------------- 1. Download
if [[ $SKIP_DOWNLOAD -eq 0 ]]; then
  step "Lade OSM-Daten ($SRC_PATH)"
  fetch "$SOURCE_PBF" "$GEOFABRIK/$SRC_PATH-latest.osm.pbf" \
    "$MIRROR_EX/$SRC_PATH-latest.osm.pbf" "$MIRROR_EX/$SRC_PATH.osm.pbf"
  osmium fileinfo "$SOURCE_PBF" > /dev/null || { echo "Download beschädigt"; exit 1; }
fi

# Grenzen der Regionen direkt aus den OSM-Daten (unabhängig von Geofabrik)
step "Grenzen aus OSM lesen"
osmium tags-filter "$SOURCE_PBF" r/boundary=administrative -o "$WORK/boundaries.osm.pbf" --overwrite
$PY "$S/make_polys.py" "$WORK/boundaries.osm.pbf" "$WORK/country.json" "$WORK/poly"
OSM_TS=$(osmium fileinfo -g header.option.osmosis_replication_timestamp "$SOURCE_PBF" 2>/dev/null || true)

# ------------------------------------------------------- 2. Grenzen + Puffer
step "Bereite Regionen vor (Puffer ${BUFFER_KM} km)"
$PY "$S/regions_prepare.py" --config "$WORK/country.json" --poly-dir "$WORK/poly" \
  --out-dir "$WORK/regions" --pbf-out-dir "$WORK/pbf" --buffer-km "$BUFFER_KM"

# ------------------------------------------------------------- 3. Karte
if want map; then
  step "Rendere Vektorkacheln (Planetiler, z0–$MAXZOOM)"
  if [[ ! -f "$ROOT/work/planetiler.jar" ]]; then
    fetch "$ROOT/work/planetiler.jar" https://github.com/onthegomap/planetiler/releases/latest/download/planetiler.jar
  fi
  java -Xmx"$JAVA_MEM" -jar "$ROOT/work/planetiler.jar" \
    --osm_path="$SOURCE_PBF" --output="$WORK/all.mbtiles" \
    --download --download_dir="$ROOT/work/sources" --maxzoom="$MAXZOOM" --force
  step "Übersichtskarte (z0–$BASE_MAXZOOM)"
  $PY "$S/cut_mbtiles.py" "$WORK/all.mbtiles" "$WORK/regions/country.buffer.geojson" \
    "$DIST/base-$COUNTRY.map.mbtiles" --minzoom 0 --maxzoom "$BASE_MAXZOOM" --name "base-$COUNTRY"
  for id in $IDS; do
    step "Karte: $id"
    $PY "$S/cut_mbtiles.py" "$WORK/all.mbtiles" "$WORK/regions/$id.buffer.geojson" \
      "$DIST/$id.map.mbtiles" --minzoom $((BASE_MAXZOOM + 1)) --maxzoom "$MAXZOOM" --name "$id"
  done
  rm -f "$WORK/all.mbtiles"   # Platz sparen
fi


# osmium extract in Gruppen: alle Bundesländer auf einmal sprengt den Arbeitsspeicher des Runners
extract_batched() {   # $1 = Konfiguration
  local cfg="$1" n i
  n=$($PY -c "import json,sys;print(len(json.load(open(sys.argv[1]))['extracts']))" "$cfg")
  for ((i=0; i<n; i+=EXTRACT_BATCH)); do
    $PY -c "import json,sys;c=json.load(open(sys.argv[1]));i=int(sys.argv[2]);b=int(sys.argv[3]);c['extracts']=c['extracts'][i:i+b];json.dump(c,open(sys.argv[4],'w'))" \
      "$cfg" "$i" "$EXTRACT_BATCH" "$WORK/extract-batch.json"
    echo "    Extrakte $((i+1))–$(( i+EXTRACT_BATCH < n ? i+EXTRACT_BATCH : n )) von $n"
    osmium extract -c "$WORK/extract-batch.json" --overwrite -s complete_ways "$SOURCE_PBF"
  done
}

# ------------------------------------------------ 4. Straßennetz (Routing)
if want graph; then
  step "Schneide gepufferte Extrakte (osmium)"
  extract_batched "$WORK/regions/osmium-extract-buffer.json"
  step "Straßennetze (${PARALLEL} parallel)"
  printf '%s\n' $IDS | xargs -P "$PARALLEL" -I{} sh -c \
    "$PY '$S/build_graph.py' '$WORK/pbf/{}.buffer.osm.pbf' '$DIST/{}.graph.sqlite' --name {} \
     && osmium tags-filter -O -o '$WORK/pbf/{}.cams.osm.pbf' '$WORK/pbf/{}.buffer.osm.pbf' n/highway=speed_camera \
     && $PY '$S/add_cameras.py' '$WORK/pbf/{}.cams.osm.pbf' '$DIST/{}.graph.sqlite' \
     && rm -f '$WORK/pbf/{}.buffer.osm.pbf' '$WORK/pbf/{}.cams.osm.pbf'"
  step "Fernstraßennetz des Landes"
  graphs=""; for id in $IDS; do graphs="$graphs $DIST/$id.graph.sqlite"; done
  $PY "$S/build_route.py" fern "$DIST/fern-$COUNTRY.route" $graphs
  step "Kompakte Straßennetze für die App"
  printf '%s\n' $IDS | xargs -P "$PARALLEL" -I{} sh -c \
    "$PY '$S/build_route.py' region '$DIST/{}.graph.sqlite' '$WORK/regions/{}.exact.geojson' '$DIST/{}.route'"
  rm -f "$DIST"/*.graph.sqlite
  # gepackt übertragen, die App entpackt
  gzip -6 -f "$DIST"/*.route
fi

# ------------------------------------------------------------- 5. Suche
if want search; then
  step "Schneide Regions-Extrakte (osmium)"
  extract_batched "$WORK/regions/osmium-extract.json"
  step "Suchdatenbanken (${PARALLEL} parallel)"
  printf '%s\n' $IDS | xargs -P "$PARALLEL" -I{} sh -c \
    "$PY '$S/build_search.py' '$WORK/pbf/{}.osm.pbf' '$DIST/{}.search.sqlite' --name {} && rm -f '$WORK/pbf/{}.osm.pbf' \
     && gzip -6 -f '$DIST/{}.search.sqlite'"
fi

# ------------------------------------------------- 6. Teil-Manifest des Landes
step "Teil-Manifest"
$PY "$S/make_manifest.py" part --country "$WORK/country.json" --dist "$DIST" --regions-dir "$WORK/regions" \
  --osm-timestamp "$OSM_TS" --file-prefix "$FILE_PREFIX"

step "Fertig."
du -sh "$DIST"/* | sort -k2
