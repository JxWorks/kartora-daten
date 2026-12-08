#!/usr/bin/env python3
"""Kompaktes Straßennetz für die App (.route, Format KRT2) aus den Graph-Datenbanken.

  build_route.py region <id>.graph.sqlite <id>.exact.geojson <id>.route
      Netz einer Region, zugeschnitten auf die Landesgrenze (+ ~300 m).
  build_route.py fern <land>.route <a>.graph.sqlite <b>.graph.sqlite ...
      Fernstraßennetz eines Landes: Autobahn, Bundes- und Landstraßen erster Ordnung
      (Klasse 1–3) aller Regionen. Damit rechnet die App lange Strecken, ohne alle
      Bundesländer laden zu müssen.

Die App lädt für eine Route nur Start- und Zielregion plus das Fernnetz. Die Teile
werden über OSM-Knoten-IDs zusammengesetzt. IDs stehen deshalb nur an Knoten, die
das brauchen: an der Grenze (Kanten, die hinausführen) und an Fernstraßen.

Aufbau (little-endian), Kopf 80 Byte:
  "KRT2", u32 Version=1, u32 Knoten n, u32 Kanten m, u32 IDs k, u32 Namen, u32 Extras,
  u32 Abbiegeregeln, u32 Blitzer, i32 minLat, minLon, maxLat, maxLon (·1e6),
  u64 Geometrie-Offset, u64 Geometrie-Länge, u32 Flags (1 = Fernnetz), u32 Zellen z, 4 Byte frei
Dann:
  i32 lat[n], i32 lon[n]                         (·1e6, räumlich sortiert)
  u8 nodeFlags[n]  (ab Version 2: 1 Auto, 2 Rad, 4 Fuß = Knoten hängt am großen Netz; kleine
                    abgeschlossene Inseln wie Fußgängerzonen-Zufahrten eignen sich nicht als Start/Ziel)
  u32 idNode[k] (aufsteigend), i64 idOsm[k]
  u32 a[m], u32 b[m], u8 flags[m], u8 speed[m], u8 cls[m], u8 maxspeed[m], f32 dist[m], u32 name[m],
  u32 geomOff[m+1]                               (relativ zum Geometrie-Abschnitt)
  Namen:   je u16 Länge + UTF-8
  Extras:  je u32 Kante, u8 Art (1 = Spuren vorwärts/rückwärts, 2 = Wegweiser), Text, Text
  Regeln:  je u32 vonKante, u32 überKnoten, u32 zuKante, u8 nurErlaubt
  Blitzer: je i32 lat, i32 lon, u8 Tempo
  Zellen:  je i32 floor(lat/0.05), i32 floor(lon/0.05)  (wo das Netz Knoten hat)
  Geometrie: je Kante die Zwischenpunkte (ohne Anfang/Ende) als Zickzack-Varint-Differenzen
             (lat, lon abwechselnd), die erste Differenz zum Anfangsknoten.
"""
import argparse
import struct
import sqlite3
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))

CAR = 1 | 2
FERN_MAX_CLS = 3
CELL_DEG = 0.05   # Raster der Abdeckung, muss zur App passen (RouteFile.CellDeg)
EPS_DEG = 0.003   # ~300 m: Toleranz an der Landesgrenze (Grenzen benachbarter Regionen sind nie ganz deckungsgleich)
CHUNK = 500_000
MAIN_COMPONENT = 500   # Knoten: kleinere, abgeschlossene Teilnetze taugen nicht als Start/Ziel


# ------------------------------------------------------------------ Lesen
def read_graph(path, edge_filter_sql=""):
    """Liest eine Graph-Datenbank in numpy-Arrays (Kanten in id-Reihenfolge)."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    ids, lats, lons = [], [], []
    cur = db.execute("SELECT id, lat, lon FROM nodes ORDER BY id")
    while rows := cur.fetchmany(CHUNK):
        a = np.array(rows, dtype=np.float64)
        ids.append(np.array([r[0] for r in rows], dtype=np.int64))
        lats.append(np.round(a[:, 1] * 1e6).astype(np.int32))
        lons.append(np.round(a[:, 2] * 1e6).astype(np.int32))
    node_id = np.concatenate(ids) if ids else np.zeros(0, np.int64)
    node_lat = np.concatenate(lats) if lats else np.zeros(0, np.int32)
    node_lon = np.concatenate(lons) if lons else np.zeros(0, np.int32)

    cols = {k: [] for k in ("row", "way", "a", "b", "flags", "dist", "speed", "cls", "name", "max")}
    geoms, glen = bytearray(), []
    cur = db.execute(f"SELECT id, way, a, b, flags, dist, speed, cls, name, maxspeed, geom FROM edges {edge_filter_sql} ORDER BY id")
    while rows := cur.fetchmany(CHUNK):
        for k, i in (("row", 0), ("way", 1), ("a", 2), ("b", 3)):
            cols[k].append(np.array([r[i] for r in rows], dtype=np.int64))
        for k, i in (("flags", 4), ("speed", 6), ("cls", 7), ("name", 8), ("max", 9)):
            cols[k].append(np.array([r[i] for r in rows], dtype=np.int64))
        cols["dist"].append(np.array([r[5] for r in rows], dtype=np.float32))
        for r in rows:
            geoms += r[10]
            glen.append(len(r[10]) // 8)
    e = {k: (np.concatenate(v) if v else np.zeros(0, np.int64)) for k, v in cols.items()}
    e["gpts"] = np.frombuffer(bytes(geoms), dtype="<i4").reshape(-1, 2).astype(np.int64)
    e["gcount"] = np.array(glen, dtype=np.int64)

    names = dict(db.execute("SELECT id, name FROM names"))
    extras = {}
    for row, lf, lb, dest in db.execute(
            "SELECT id, lanes_fwd, lanes_bwd, dest FROM edges WHERE lanes_fwd IS NOT NULL OR lanes_bwd IS NOT NULL OR dest IS NOT NULL"):
        extras[row] = (lf or "", lb or "", dest or "")
    restr = db.execute("SELECT from_way, via, to_way, only FROM restrictions").fetchall()
    try:
        cams = db.execute("SELECT lat, lon, maxspeed FROM cameras").fetchall()
    except sqlite3.OperationalError:
        cams = []
    db.close()
    return node_id, node_lat, node_lon, e, names, extras, restr, cams


def take(e, mask):
    """Teilmenge der Kanten (inkl. Geometrie)."""
    starts = np.cumsum(e["gcount"]) - e["gcount"]
    out = {k: v[mask] for k, v in e.items() if k not in ("gpts", "gcount")}
    cnt = e["gcount"][mask]
    st = starts[mask]
    idx = np.repeat(st, cnt) + (np.arange(cnt.sum()) - np.repeat(np.cumsum(cnt) - cnt, cnt))
    out["gpts"] = e["gpts"][idx]
    out["gcount"] = cnt
    return out


# ------------------------------------------------------------------ Kodieren
def encode_geometry(gpts, gcount):
    """Zwischenpunkte je Kante als Zickzack-Varint-Differenzen. -> (bytes, offsets[m+1])"""
    m = len(gcount)
    if m == 0:
        return b"", np.zeros(1, np.uint32)
    first = np.cumsum(gcount) - gcount
    edge_of_pt = np.repeat(np.arange(m), gcount)
    pos_in_edge = np.arange(len(gpts)) - first[edge_of_pt]
    inner = (pos_in_edge > 0) & (pos_in_edge < gcount[edge_of_pt] - 1)
    delta = np.zeros_like(gpts)
    delta[1:] = gpts[1:] - gpts[:-1]
    vals = delta[inner].reshape(-1)                       # lat, lon abwechselnd
    val_edge = np.repeat(edge_of_pt[inner], 2)
    z = ((vals << 1) ^ (vals >> 63)).astype(np.uint64)
    nb = np.ones(len(z), np.int64)
    for k in range(1, 10):
        nb += (z >= np.uint64(1) << np.uint64(7 * k)).astype(np.int64)
    pos = np.concatenate([[0], np.cumsum(nb)[:-1]])
    out = np.zeros(int(nb.sum()), np.uint8)
    for k in range(int(nb.max()) if len(nb) else 0):
        sel = nb > k
        byte = ((z[sel] >> np.uint64(7 * k)) & np.uint64(0x7F)).astype(np.uint8)
        byte |= np.where(nb[sel] > k + 1, 0x80, 0).astype(np.uint8)
        out[pos[sel] + k] = byte
    per_edge = np.bincount(val_edge, weights=nb, minlength=m).astype(np.int64)
    offs = np.concatenate([[0], np.cumsum(per_edge)])
    if offs[-1] >= 2 ** 32:
        sys.exit("Geometrie zu groß für u32-Offsets")
    return out.tobytes(), offs.astype(np.uint32)


def spatial_order(lat, lon):
    """Z-Ordnung (Morton): nah beieinander liegende Knoten liegen auch im Speicher nah beieinander."""
    if len(lat) == 0:
        return np.zeros(0, np.int64)
    y = ((lat - lat.min()) // 200).astype(np.uint64)   # ~20 m Raster
    x = ((lon - lon.min()) // 300).astype(np.uint64)

    def spread(v):
        v = v & np.uint64(0xFFFFFFFF)
        v = (v | (v << np.uint64(16))) & np.uint64(0x0000FFFF0000FFFF)
        v = (v | (v << np.uint64(8))) & np.uint64(0x00FF00FF00FF00FF)
        v = (v | (v << np.uint64(4))) & np.uint64(0x0F0F0F0F0F0F0F0F)
        v = (v | (v << np.uint64(2))) & np.uint64(0x3333333333333333)
        v = (v | (v << np.uint64(1))) & np.uint64(0x5555555555555555)
        return v
    return np.argsort(spread(y) | (spread(x) << np.uint64(1)), kind="stable")


def reach_flags(n, na, nb, flags, idmask_nodes):
    """Je Verkehrsmittel: liegt der Knoten in einem großen (stark zusammenhängenden) Teilnetz?"""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    out = np.zeros(n, np.uint8)
    for bit, fwd, bwd in ((1, 1, 2), (2, 4, 8), (4, 16, 16)):
        f = (flags & fwd) != 0
        b = (flags & bwd) != 0
        rows = np.concatenate([na[f], nb[b]])
        cols = np.concatenate([nb[f], na[b]])
        g = coo_matrix((np.ones(len(rows), np.int8), (rows, cols)), shape=(n, n)).tocsr()
        _, lab = connected_components(g, directed=True, connection="strong")
        size = np.bincount(lab)
        # Teilnetz mit Grenz-/Fernknoten kann über die Nachbarregion angebunden sein
        open_comp = np.zeros(len(size), bool)
        open_comp[lab[idmask_nodes]] = True
        # größtes Teilnetz zählt immer (kleine Testnetze, Inseln)
        biggest = np.zeros(len(size), bool)
        used_lab = lab[np.unique(np.concatenate([na[f | b], nb[f | b]]))] if (f | b).any() else np.zeros(0, np.int64)
        if len(used_lab):
            biggest[np.bincount(used_lab, minlength=len(size)).argmax()] = True
        ok = (size[lab] >= MAIN_COMPONENT) | open_comp[lab] | biggest[lab]
        used = np.zeros(n, bool)
        used[na[f | b]] = True
        used[nb[f | b]] = True
        out[ok & used] |= bit
    return out


def s16(text):
    b = text.encode("utf-8")[:65535]
    return struct.pack("<H", len(b)) + b


# ------------------------------------------------------------------ Bauen
def build(node_id, node_lat, node_lon, e, names, extras, restr, cams, id_edge_mask, all_ids, out_path, fern):
    """e: schon ausgewählte Kanten. id_edge_mask: Kanten, deren Endpunkte eine OSM-ID bekommen."""
    # Endknoten der Kanten -> Zeilen in node_id
    ia = np.searchsorted(node_id, e["a"])
    ib = np.searchsorted(node_id, e["b"])
    used = np.unique(np.concatenate([ia, ib]))
    lat, lon = node_lat[used], node_lon[used]
    order = spatial_order(lat, lon)
    used = used[order]
    lat, lon = lat[order], lon[order]
    remap = np.full(len(node_id), -1, np.int64)
    remap[used] = np.arange(len(used))
    na, nb_ = remap[ia], remap[ib]

    # Kanten nach Anfangsknoten ordnen (Speicher-Nähe beim Suchen)
    eorder = np.argsort(np.minimum(na, nb_), kind="stable")
    e = take(e, eorder)
    na, nb_ = na[eorder], nb_[eorder]
    id_edge_mask = id_edge_mask[eorder]

    # OSM-IDs
    if all_ids:
        idn = np.arange(len(used))
    else:
        idn = np.unique(np.concatenate([na[id_edge_mask], nb_[id_edge_mask]]))
    ido = node_id[used[idn]]

    # Namen neu nummerieren (nur benutzte; 0 = ohne Namen)
    uniq = np.unique(e["name"])
    name_list, lut = [""], np.zeros(len(uniq), np.uint32)
    for j, i in enumerate(uniq.tolist()):
        t = names.get(i, "")
        if t:
            lut[j] = len(name_list)
            name_list.append(t)
    ename = lut[np.searchsorted(uniq, e["name"])] if len(uniq) else np.zeros(0, np.uint32)

    # Extras (Spuren, Wegweiser)
    row_to_edge = {int(r): i for i, r in enumerate(e["row"])}
    ext = bytearray()
    n_ext = 0
    for row, (lf, lb, dest) in extras.items():
        ei = row_to_edge.get(row)
        if ei is None:
            continue
        if lf or lb:
            ext += struct.pack("<IB", ei, 1) + s16(lf) + s16(lb)
            n_ext += 1
        if dest:
            ext += struct.pack("<IB", ei, 2) + s16(dest) + s16("")
            n_ext += 1

    # Abbiegeregeln: Wege -> Kanten am Via-Knoten
    rbuf = bytearray()
    n_restr = 0
    if restr:
        via_osm = np.array([r[1] for r in restr], dtype=np.int64)
        via_row = np.searchsorted(node_id, via_osm).clip(0, max(len(node_id) - 1, 0))
        ok = (node_id[via_row] == via_osm) if len(node_id) else np.zeros(len(restr), bool)
        via_idx = np.where(ok, remap[via_row], -1)
        wanted = set(int(v) for v in via_idx if v >= 0)
        inc = {}
        if wanted:
            touch = np.isin(na, list(wanted)) | np.isin(nb_, list(wanted))
            for ei in np.nonzero(touch)[0]:
                for v in (int(na[ei]), int(nb_[ei])):
                    if v in wanted:
                        inc.setdefault(v, []).append((int(e["way"][ei]), int(ei)))
        for (fw, _, tw, only), v in zip(restr, via_idx):
            v = int(v)
            if v < 0 or v not in inc:
                continue
            froms = [ei for w, ei in inc[v] if w == fw]
            tos = [ei for w, ei in inc[v] if w == tw]
            for f in froms:
                for t in tos:
                    rbuf += struct.pack("<IIIB", f, v, t, only)
                    n_restr += 1

    # Blitzer
    cbuf = bytearray()
    for clat, clon, sp in cams:
        cbuf += struct.pack("<iiB", round(clat * 1e6), round(clon * 1e6), max(0, min(255, int(sp or 0))))

    geom, goff = encode_geometry(e["gpts"], e["gcount"])
    nflags = reach_flags(len(used), na, nb_, e["flags"].astype(np.int64), idn)

    # Abdeckung: ~5-km-Zellen mit Knoten (damit die App ohne Laden weiß, ob eine Position in der Region liegt)
    cells = np.unique(np.stack([np.floor(lat / 1e6 / CELL_DEG), np.floor(lon / 1e6 / CELL_DEG)], axis=1).astype(np.int32), axis=0) \
        if len(lat) else np.zeros((0, 2), np.int32)

    n, m = len(used), len(na)
    bbox = (int(lat.min()), int(lon.min()), int(lat.max()), int(lon.max())) if n else (0, 0, 0, 0)
    body = bytearray()
    body += lat.astype("<i4").tobytes() + lon.astype("<i4").tobytes()
    body += nflags.tobytes()
    body += idn.astype("<u4").tobytes() + ido.astype("<i8").tobytes()
    body += na.astype("<u4").tobytes() + nb_.astype("<u4").tobytes()
    body += e["flags"].astype(np.uint8).tobytes() + np.clip(e["speed"], 0, 255).astype(np.uint8).tobytes()
    body += np.clip(e["cls"], 0, 255).astype(np.uint8).tobytes() + np.clip(e["max"], 0, 255).astype(np.uint8).tobytes()
    body += e["dist"].astype("<f4").tobytes() + ename.astype("<u4").tobytes()
    body += goff.astype("<u4").tobytes()
    for s in name_list:
        body += s16(s)
    body += ext + rbuf + cbuf
    body += cells.astype("<i4").tobytes()
    header_len = 80
    geom_off = header_len + len(body)
    header = struct.pack("<4sIIIIIIII4iQQII4x", b"KRT2", 2, n, m, len(idn), len(name_list), n_ext, n_restr,
                         len(cams), *bbox, geom_off, len(geom), 1 if fern else 0, len(cells))
    assert len(header) == header_len
    with open(out_path, "wb") as f:
        f.write(header)
        f.write(body)
        f.write(geom)
    size = Path(out_path).stat().st_size
    print(f"    {Path(out_path).name}: {n} Knoten, {m} Kanten, {len(idn)} IDs, {n_restr} Regeln, {size / 1e6:.1f} MB")


def region(a):
    from geo_common import load_geojson_geom
    import shapely
    node_id, node_lat, node_lon, e, names, extras, restr, cams = read_graph(a.graph)
    poly = load_geojson_geom(a.poly).simplify(0.0005)
    outer = poly.buffer(a.eps)
    inner = poly.buffer(-a.eps)
    shapely.prepare(outer)
    shapely.prepare(inner)
    lat_d, lon_d = node_lat / 1e6, node_lon / 1e6
    in_outer = shapely.contains_xy(outer, lon_d, lat_d)
    in_inner = shapely.contains_xy(inner, lon_d, lat_d)
    ia = np.searchsorted(node_id, e["a"])
    ib = np.searchsorted(node_id, e["b"])
    keep = in_outer[ia] | in_outer[ib]
    border = ~(in_inner[ia] & in_inner[ib])
    fernish = ((e["flags"] & CAR) != 0) & (e["cls"] <= FERN_MAX_CLS)
    e2 = take(e, keep)
    id_mask = (border | fernish)[keep]
    cams = [c for c in cams if shapely.contains_xy(outer, c[1], c[0])]
    build(node_id, node_lat, node_lon, e2, names, extras, restr, cams, id_mask, False, a.out, False)


def fern(a):
    parts = []
    seen = set()
    for g in a.graphs:
        node_id, node_lat, node_lon, e, names, extras, restr, _ = read_graph(
            g, f"WHERE cls <= {FERN_MAX_CLS} AND (flags & {CAR}) != 0")
        keys = list(zip(e["way"].tolist(), e["a"].tolist(), e["b"].tolist()))
        mask = np.array([k not in seen for k in keys], dtype=bool)
        seen.update(keys)
        parts.append((node_id, node_lat, node_lon, take(e, mask), names, extras, restr))
        print(f"    {Path(g).name}: {int(mask.sum())} Fernstraßen-Kanten")
    # Zusammenführen: Knoten über OSM-ID, Namen als Text, Zeilen-IDs eindeutig machen
    all_ids = np.unique(np.concatenate([p[0] for p in parts]))
    lat = np.zeros(len(all_ids), np.int32)
    lon = np.zeros(len(all_ids), np.int32)
    names, extras, restr = {0: ""}, {}, []
    name_idx = {"": 0}
    cols = {}
    row_base = 0
    for node_id, nlat, nlon, e, nm, ex, rs in parts:
        pos = np.searchsorted(all_ids, node_id)
        lat[pos], lon[pos] = nlat, nlon
        local = {}
        for i, s in nm.items():
            if s not in name_idx:
                name_idx[s] = len(name_idx)
                names[name_idx[s]] = s
            local[i] = name_idx[s]
        e = dict(e)
        e["name"] = np.array([local.get(int(i), 0) for i in e["name"]], dtype=np.int64)
        rows = set(int(r) for r in e["row"])
        for r, v in ex.items():
            if r in rows:
                extras[r + row_base] = v
        e["row"] = e["row"] + row_base
        row_base = int(e["row"].max()) + 1 if len(e["row"]) else row_base
        restr += rs
        for k, v in e.items():
            cols.setdefault(k, []).append(v)
    e = {k: np.concatenate(v) for k, v in cols.items()}
    restr = list({r for r in restr})
    build(all_ids, lat, lon, e, names, extras, restr, [], np.ones(len(e["a"]), bool), True, a.out, True)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("region")
    r.add_argument("graph")
    r.add_argument("poly")
    r.add_argument("out")
    r.add_argument("--eps", type=float, default=EPS_DEG, help="Toleranz an der Grenze in Grad")
    f = sub.add_parser("fern")
    f.add_argument("out")
    f.add_argument("graphs", nargs="+")
    a = ap.parse_args()
    region(a) if a.cmd == "region" else fern(a)


if __name__ == "__main__":
    main()
