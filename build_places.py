#!/usr/bin/env python3
"""
Genera l'indice delle località italiane (comuni, frazioni, quartieri) per la ricerca nell'app PompaSmart.

L'app lo scarica e cerca in locale mentre l'utente scrive, anche con parole incomplete ("firenz"): i suggerimenti
non dipendono da un geocoder online, che può essere lento o non disponibile. Vie e indirizzi restano al geocoder.

Fonte: GeoNames (https://www.geonames.org), file IT.zip, licenza CC BY 4.0. Dei comuni si usa il nome italiano
dell'ente (ADM3, es. "Firenze", "Vandoies/Vintl") con le coordinate del capoluogo; delle altre località abitate
(frazioni e quartieri) il nome della località, legata al comune tramite il codice ISTAT.

Formato di output (UTF-8, campi separati da '|'):
    #localita|1|<generato il, ISO 8601 UTC>
    R|codice regione|nome
    C|codice ISTAT|nome|sigla provincia|codice regione|latitudine|longitudine|abitanti
    L|codice ISTAT del comune|nome|latitudine|longitudine|tipo (F frazione, Q quartiere)
Le righe R precedono le C, che precedono le L.

Uso: python3 build_places.py <cartella di output> [URL dell'indice pubblicato in precedenza]
Se GeoNames non è raggiungibile o il file è sospetto, si ripubblica l'indice precedente.
"""

import csv
import gzip
import io
import sys
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

FORMAT_VERSION = 1
GEONAMES_URL = "https://download.geonames.org/export/dump/IT.zip"
USER_AGENT = "PompaSmart-dataset/1.0 (+https://github.com/LizardNerd/data-pipeline)"
OUTPUT_NAME = f"localita-v{FORMAT_VERSION}.txt.gz"

# Sede del comune (capoluogo di comune, provincia, regione, capitale): coincide con il comune stesso.
SEAT_CODES = {"PPLA", "PPLA2", "PPLA3", "PPLA4", "PPLC"}
# Altre località abitate; esclusi luoghi storici (PPLH), abbandonati (PPLQ), distrutti (PPLW) e simili.
PLACE_CODES = {"PPL": "F", "PPLL": "F", "PPLF": "F", "PPLR": "F", "PPLS": "F", "PPLX": "Q"}
REGION_PREFIXES = ("Regione Autonoma ", "Regione ")

# Protezione contro file troncati: in Italia ci sono circa 7.900 comuni.
MIN_MUNICIPALITIES = 7_500


def clean(value: str) -> str:
    return " ".join(value.replace("|", " ").split())


def download_geonames() -> list:
    request = urllib.request.Request(GEONAMES_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        archive = zipfile.ZipFile(io.BytesIO(response.read()))
    with archive.open("IT.txt") as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8")
        return list(csv.reader(text, delimiter="\t", quoting=csv.QUOTE_NONE))


def build_lines(rows: list) -> list:
    # Colonne GeoNames: 1 nome, 4 lat, 5 lon, 6 classe, 7 codice, 10 regione, 11 provincia, 12 comune ISTAT, 14 abitanti.
    regions = {}
    municipalities = {}
    seats = {}
    for r in rows:
        if len(r) < 15:
            continue
        if r[7] == "ADM1" and r[10]:
            name = r[1]
            for prefix in REGION_PREFIXES:
                name = name.removeprefix(prefix)
            regions[r[10]] = clean(name)
        elif r[7] == "ADM3" and r[12]:
            municipalities[r[12]] = r
        elif r[6] == "P" and r[7] in SEAT_CODES and r[12]:
            # Più sedi per lo stesso comune (raro): vale la più popolosa.
            if r[12] not in seats or int(r[14] or 0) > int(seats[r[12]][14] or 0):
                seats[r[12]] = r

    lines = [f"R|{code}|{name}" for code, name in sorted(regions.items())]
    names = {}
    for istat, r in sorted(municipalities.items()):
        seat = seats.get(istat)
        lat, lon = (seat[4], seat[5]) if seat else (r[4], r[5])
        population = max(int(r[14] or 0), int(seat[14] or 0) if seat else 0)
        name = clean(r[1])
        names[istat] = name.lower()
        lines.append(f"C|{istat}|{name}|{clean(r[11])}|{r[10]}|{float(lat):.5f}|{float(lon):.5f}|{population}")

    seen = set()
    places = []
    for r in rows:
        if len(r) < 15 or r[6] != "P" or r[7] not in PLACE_CODES or r[12] not in municipalities:
            continue
        name = clean(r[1])
        key = (r[12], name.lower())
        # La località con lo stesso nome del suo comune è il comune stesso: c'è già.
        if not name or name.lower() == names[r[12]] or key in seen:
            continue
        seen.add(key)
        places.append(f"L|{r[12]}|{name}|{float(r[4]):.5f}|{float(r[5]):.5f}|{PLACE_CODES[r[7]]}")
    lines.extend(sorted(places))
    return lines


def previous_index(url: str):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def build(output_dir: Path, previous_url=None) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / OUTPUT_NAME
    try:
        lines = build_lines(download_geonames())
        municipalities = sum(1 for line in lines if line.startswith("C|"))
        if municipalities < MIN_MUNICIPALITIES:
            raise ValueError(f"solo {municipalities} comuni")
    except Exception as error:  # noqa: BLE001 - qualsiasi problema: si tiene l'indice già pubblicato
        if not previous_url:
            raise
        print(f"GeoNames non utilizzabile ({error}): si ripubblica l'indice precedente", file=sys.stderr)
        target.write_bytes(previous_index(previous_url))
        return {"file": OUTPUT_NAME, "reused": True}

    generated = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = "\n".join([f"#localita|{FORMAT_VERSION}|{generated}", *lines]) + "\n"
    target.write_bytes(gzip.compress(payload.encode("utf-8"), compresslevel=9, mtime=0))
    return {
        "file": OUTPUT_NAME,
        "municipalities": sum(1 for line in lines if line.startswith("C|")),
        "places": sum(1 for line in lines if line.startswith("L|")),
        "source": "GeoNames, https://www.geonames.org (CC BY 4.0)",
    }


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    print(build(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) == 3 else None))
