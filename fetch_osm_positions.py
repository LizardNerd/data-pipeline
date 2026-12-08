#!/usr/bin/env python3
"""
Scarica da OpenStreetMap la posizione dei distributori italiani, con l'id dell'impianto MIMIT quando lo riportano
(tag ref:mise), per correggere le coordinate sbagliate dell'anagrafica MIMIT (vedi positions.py).

Le coordinate MIMIT le inserisce il gestore e nessuno le verifica: a volte indicano il civico o il centro della via,
a volte la sede dell'azienda o un'altra regione. In OpenStreetMap i mappatori posizionano i distributori sulle foto
aeree. I dati arrivano dall'API Overpass, che è spesso sovraccarica: si scaricano al massimo una volta a settimana,
provando più server, e se nessuno risponde si ripubblica l'ultima copia valida.

Formato di output (UTF-8, campi separati da '|'):
    #osm-distributori|1|<scaricato il, ISO 8601 UTC>|<data dei dati OSM>
    <id impianto MIMIT, vuoto se OSM non lo riporta>|latitudine|longitudine|<tipo/id dell'oggetto OSM>
Dati © OpenStreetMap contributors, licenza ODbL.

Uso: python3 fetch_osm_positions.py <cartella di output> [URL della copia pubblicata in precedenza]
"""

import gzip
import json
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

FORMAT_VERSION = 1
OUTPUT_NAME = f"osm-distributori-v{FORMAT_VERSION}.txt.gz"
HEADER = "#osm-distributori"
USER_AGENT = "PompaSmart-dataset/1.0 (+https://github.com/LizardNerd/data-pipeline)"
OVERPASS_SERVERS = (
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
# Riquadro dell'Italia (comprende un po' dei paesi vicini: non dà fastidio).
QUERY = '[out:json][timeout:300];nwr["amenity"="fuel"](35.4,6.6,47.1,18.6);out center tags;'
REFRESH_AFTER = timedelta(days=7)
# Protezione contro risposte troncate: in OSM ci sono più di 12.000 distributori con ref:mise.
MIN_POSITIONS = 8_000


def http_get(url: str, data=None, timeout=60) -> bytes:
    request = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def query_overpass() -> tuple:
    """Restituisce (data dei dati OSM, righe di output); solleva un'eccezione se nessun server risponde."""
    errors = []
    for server in OVERPASS_SERVERS:
        try:
            body = http_get(server, urllib.parse.urlencode({"data": QUERY}).encode(), timeout=400)
            result = json.loads(body)
        except Exception as error:  # noqa: BLE001 - si prova il server successivo
            errors.append(f"{server}: {error}")
            continue
        lines = []
        with_ref = set()
        for element in result.get("elements", []):
            tags = element.get("tags", {})
            center = element.get("center", element)
            if "lat" not in center:
                continue
            point = f"{center['lat']:.6f}|{center['lon']:.6f}|{element['type']}/{element['id']}"
            # Un oggetto può riportare più impianti ("12345;12346"); un impianto può comparire più volte
            # (doppioni in OSM): i dubbi li risolve positions.py con la distanza.
            refs = [ref.strip() for ref in re.split(r"[;,]", tags.get("ref:mise", "")) if ref.strip().isdigit()]
            for ref in refs:
                with_ref.add(int(ref))
                lines.append(f"{int(ref)}|{point}")
            if not refs:
                lines.append(f"|{point}")
        lines.sort()
        if len(with_ref) < MIN_POSITIONS:
            errors.append(f"{server}: solo {len(with_ref)} distributori con ref:mise")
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
            # Senza posizioni OSM il dataset si genera lo stesso, con le sole coordinate MIMIT.
            print(f"Overpass non disponibile e nessuna copia precedente: {error}", file=sys.stderr)
            return {"file": None, "error": str(error)}
        print(f"Overpass non disponibile ({error}): si ripubblica la copia del {previous[1]:%d/%m/%Y}", file=sys.stderr)
        target.write_bytes(previous[0])
        return {"file": OUTPUT_NAME, "reused": True, "downloaded": previous[1].isoformat()}
    header = f"{HEADER}|{FORMAT_VERSION}|{now:%Y-%m-%dT%H:%M:%SZ}|{osm_date}"
    target.write_bytes(gzip.compress(("\n".join([header, *lines]) + "\n").encode("utf-8"), compresslevel=9, mtime=0))
    return {"file": OUTPUT_NAME, "reused": False, "positions": len(lines), "osm_date": osm_date}


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    print(build(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) == 3 else None))
