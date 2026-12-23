"""
Verso di marcia servito dalle aree di servizio di autostrade e superstrade.

Le due carreggiate sono strade separate a senso unico, a volte a pochi metri l'una dall'altra, a volte lontane
(varianti, piazzali delle aree di servizio): un distributore che si affaccia su una carreggiata si raggiunge solo
viaggiando in quel verso. Nei tragitti l'app confronta questa direzione con quella di marcia e non propone le aree
di servizio dell'altra carreggiata, anche dove andata e ritorno seguono strade diverse.

Un impianto ha una direzione se la carreggiata a senso unico più vicina (fetch_osm_roads.py) è entro MAX_KM e non
c'è un'altra strada più vicina: un distributore in paese accanto all'autostrada si affaccia sulla via, non su questa.
La direzione è quella della carreggiata nel punto più vicino, in gradi da nord in senso orario.
"""

import gzip
import math
from collections import defaultdict
from pathlib import Path

MAX_KM = 0.15
KM_PER_DEGREE = 111.2
CELL_DEGREES = 0.005  # ~500 m di latitudine, più di MAX_KM anche in longitudine


def load_roads(path):
    """Segmenti delle strade per cella: (lat a, lon a, lat b, lon b, carreggiata). Vuoto senza file."""
    cells = defaultdict(list)
    if path is None or not Path(path).exists():
        return cells
    with gzip.open(path, "rt", encoding="utf-8") as file:
        for line in file:
            kind, _, coordinates = line.rstrip("\n").partition("|")
            if kind not in ("c", "r"):
                continue
            points = [tuple(map(float, point.split(","))) for point in coordinates.split(";")]
            for a, b in zip(points, points[1:]):
                segment = (a[0], a[1], b[0], b[1], kind == "c")
                for x in range(_cell(min(a[1], b[1])), _cell(max(a[1], b[1])) + 1):
                    for y in range(_cell(min(a[0], b[0])), _cell(max(a[0], b[0])) + 1):
                        cells[(x, y)].append(segment)
    return cells


def _cell(degrees: float) -> int:
    return math.floor(degrees / CELL_DEGREES)


def _distance_and_bearing(lat, lon, segment):
    """Distanza in km dal segmento e sua direzione in gradi, in una proiezione locale."""
    a_lat, a_lon, b_lat, b_lon, _ = segment
    k = math.cos(math.radians((a_lat + b_lat) / 2)) * KM_PER_DEGREE
    px, py = (lon - a_lon) * k, (lat - a_lat) * KM_PER_DEGREE
    bx, by = (b_lon - a_lon) * k, (b_lat - a_lat) * KM_PER_DEGREE
    length = bx * bx + by * by
    t = 0.0 if length == 0 else max(0.0, min(1.0, (px * bx + py * by) / length))
    return math.hypot(t * bx - px, t * by - py), math.degrees(math.atan2(bx, by)) % 360


def heading(cells, lat: float, lon: float):
    """Direzione servita dall'impianto in (lat, lon), da 0 a 359; None se non si affaccia su una carreggiata."""
    best_carriageway = None
    best_other = math.inf
    cx, cy = _cell(lon), _cell(lat)
    seen = set()
    for x in (cx - 1, cx, cx + 1):
        for y in (cy - 1, cy, cy + 1):
            for segment in cells.get((x, y), ()):
                if segment in seen:
                    continue
                seen.add(segment)
                distance, bearing = _distance_and_bearing(lat, lon, segment)
                if segment[4]:
                    if best_carriageway is None or distance < best_carriageway[0]:
                        best_carriageway = (distance, bearing)
                elif distance < best_other:
                    best_other = distance
    if best_carriageway is None or best_carriageway[0] > MAX_KM or best_other < best_carriageway[0]:
        return None
    return round(best_carriageway[1]) % 360
