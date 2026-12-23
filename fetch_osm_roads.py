#!/usr/bin/env python3
"""
Scarica da OpenStreetMap le strade intorno ai distributori vicini ad autostrade e superstrade, per riconoscere
quale verso di marcia serve ogni area di servizio (vedi headings.py).

Un'area di servizio lungo una carreggiata a senso unico si raggiunge solo da quel verso: nei tragitti l'app non deve
proporre quella sull'altra carreggiata. Si scaricano le carreggiate a senso unico (motorway, trunk con oneway) a meno
di NEAR_M dai distributori OSM, e tutte le strade intorno ai distributori che ne hanno una vicina: servono a capire
se il distributore si affaccia sulla carreggiata o su un'altra strada. Come per le posizioni, si scarica al massimo
una volta a settimana, provando più server, e se nessuno risponde si ripubblica l'ultima copia valida.

Formato di output (UTF-8, campi separati da '|', coordinate con 5 decimali, circa 1 m):
    #osm-strade|1|<scaricato il, ISO 8601 UTC>|<data dei dati OSM>
    c|lat,lon;lat,lon;...   carreggiata a senso unico di autostrada o superstrada, punti nel verso di marcia
    r|lat,lon;lat,lon;...   altra strada
Dati © OpenStreetMap contributors, licenza ODbL.

Uso: python3 fetch_osm_roads.py <cartella di output> [URL della copia pubblicata in precedenza]
"""

import gzip
import json
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

# Il workflow usa python3 -I, che non mette la cartella dello script in sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_osm_positions import OVERPASS_SERVERS, REFRESH_AFTER, http_get  # noqa: E402

FORMAT_VERSION = 1
OUTPUT_NAME = f"osm-strade-v{FORMAT_VERSION}.txt.gz"
HEADER = "#osm-strade"
NEAR_M = 150
# Strade su cui si affaccia un distributore; esclusi rampe, strade di servizio (anche quelle dentro le aree di
# servizio), sentieri e simili.
ROADS = "motorway|trunk|primary|secondary|tertiary|unclassified|residential|living_street|road"
QUERY = f"""[out:json][timeout:600];
nwr["amenity"="fuel"](35.4,6.6,47.1,18.6)->.fuel;
way(around.fuel:{NEAR_M})["highway"~"^(motorway|trunk)$"]->.fast;
nwr.fuel(around.fast:{NEAR_M})->.candidates;
way(around.candidates:{NEAR_M})["highway"~"^({ROADS})$"];
out tags geom qt;"""
# Protezione contro risposte troncate: in Italia le carreggiate vicine ai distributori sono qualche migliaio.
MIN_CARRIAGEWAYS = 2_000


def is_carriageway(tags: dict) -> bool:
    """Carreggiata a senso unico: le autostrade lo sono salvo oneway=no, le superstrade solo se lo dicono."""
    highway, oneway = tags.get("highway"), tags.get("oneway")
    if highway == "motorway":
        return oneway != "no"
    return highway == "trunk" and oneway in ("yes", "true", "1", "-1")


def road_lines(elements) -> list:
    lines = []
    for element in elements:
        tags = element.get("tags", {})
        geometry = element.get("geometry") or []
        points = [(p["lat"], p["lon"]) for p in geometry if p]
        if element.get("type") != "way" or len(points) < 2:
            continue
        carriageway = is_carriageway(tags)
        if carriageway and tags.get("oneway") == "-1":
            points.reverse()  # si percorre al contrario del disegno
        coordinates = ";".join(f"{lat:.5f},{lon:.5f}" for lat, lon in points)
        lines.append(f"{'c' if carriageway else 'r'}|{coordinates}")
    lines.sort()
    return lines


def query_overpass() -> tuple:
    """Restituisce (data dei dati OSM, righe di output); solleva un'eccezione se nessun server risponde."""
    errors = []
    for server in OVERPASS_SERVERS:
        try:
            body = http_get(server, urllib.parse.urlencode({"data": QUERY}).encode(), timeout=700)
            result = json.loads(body)
        except Exception as error:  # noqa: BLE001 - si prova il server successivo
            errors.append(f"{server}: {error}")
            continue
        lines = road_lines(result.get("elements", []))
        carriageways = sum(1 for line in lines if line.startswith("c|"))
        if carriageways < MIN_CARRIAGEWAYS:
            errors.append(f"{server}: solo {carriageways} carreggiate")
            continue
        return result.get("osm3s", {}).get("timestamp_osm_base", ""), lines
    raise RuntimeError("; ".join(errors))


def previous_copy(url: str):
    """(contenuto compresso, data di scaricamento) della copia pubblicata; None se non c'è."""
    try:
        data = http_get(url)
        header = gzip.decompress(data).decode("utf-8").split("\n", 1)[0].split("|")
        if header[0] != HEADER or header[1] != str(FORMAT_VERSION):
            return None
        return data, datetime.fromisoformat(header[2].replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001 - copia assente o illeggibile: si riscarica
        return None


def build(output_dir: Path, previous_url=None) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / OUTPUT_NAME
    now = datetime.now(timezone.utc)
    previous = previous_copy(previous_url) if previous_url else None
    if previous and now - previous[1] < REFRESH_AFTER:
        target.write_bytes(previous[0])
        return {"file": OUTPUT_NAME, "reused": True, "downloaded": previous[1].isoformat()}
    try:
        osm_date, lines = query_overpass()
    except Exception as error:  # noqa: BLE001
        if previous is None:
            # Senza strade il dataset si genera lo stesso, senza la direzione delle aree di servizio.
            print(f"Overpass non disponibile e nessuna copia precedente: {error}", file=sys.stderr)
            return {"file": None, "error": str(error)}
        print(f"Overpass non disponibile ({error}): si ripubblica la copia del {previous[1]:%d/%m/%Y}", file=sys.stderr)
        target.write_bytes(previous[0])
        return {"file": OUTPUT_NAME, "reused": True, "downloaded": previous[1].isoformat()}
    header = f"{HEADER}|{FORMAT_VERSION}|{now:%Y-%m-%dT%H:%M:%SZ}|{osm_date}"
    target.write_bytes(gzip.compress(("\n".join([header, *lines]) + "\n").encode("utf-8"), compresslevel=9, mtime=0))
    return {"file": OUTPUT_NAME, "reused": False, "roads": len(lines), "osm_date": osm_date}


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    print(build(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) == 3 else None))
