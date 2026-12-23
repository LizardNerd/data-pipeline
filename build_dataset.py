#!/usr/bin/env python3
"""
Genera il dataset compatto dei prezzi carburante per l'app PompaSmart.

Scarica gli open data MIMIT (anagrafica impianti attivi + prezzi alle 8), li pulisce
e scrive un unico file di testo compresso con gzip, pensato per essere servito come
file statico da una CDN (es. GitHub Pages) e scaricato dall'app una volta al giorno.

Le regole di pulizia riprendono quelle documentate dal progetto Prezzi Carburante
di dstmrk (https://github.com/dstmrk/prezzi-carburante, licenza MIT):
- i nomi impianto possono contenere il separatore '|': i campi in eccesso finiscono nel nome;
- il formato MIMIT non usa il quoting: le virgolette restano testo;
- la codifica viene riconosciuta automaticamente (UTF-8, altrimenti Latin-1);
- si scartano i prezzi fuori da 0,6×–2× la mediana nazionale del carburante;
- i prezzi comunicati più di 15 giorni prima (fuso di Roma) non sono più affidabili.

Differenze per PompaSmart, perché nell'app un impianto non sparisca finché resta tra quelli attivi:
- i prezzi più vecchi di 15 giorni non si scartano ma si pubblicano come righe V, che l'app mostra come
  "non aggiornati" e non usa nei confronti di prezzo;
- gli impianti attivi che mancano per qualche giorno dal file prezzi MIMIT mantengono i prezzi del dataset
  pubblicato in precedenza (carry_over), che a loro volta diventano V dopo 15 giorni.

Formato di output (UTF-8, una riga per record, campi separati da '|'):
    #carburanti|1|<data estrazione MIMIT>|<generato il, ISO 8601 UTC>
    S|id|bandiera|nome|indirizzo|comune|provincia|latitudine|longitudine[|direzione]
    P|id|carburante|self(1/0)|prezzo|data comunicazione gg/mm/aaaa
    V|id|carburante|self(1/0)|prezzo|data comunicazione gg/mm/aaaa   (prezzo vecchio)
Le righe S precedono le righe P e V. Per ogni impianto, carburante e modalità (self/servito) c'è al più
un prezzo: il più basso tra quelli aggiornati, altrimenti il più basso tra quelli vecchi. Le versioni
dell'app che non conoscono le righe V le ignorano, e ignorano gli impianti che hanno solo righe V.

La direzione (0–359°) c'è solo per le aree di servizio di autostrade e superstrade: è il verso di marcia servito,
perché dall'altra carreggiata non ci si arriva (vedi headings.py). Le versioni dell'app che non la conoscono ignorano
il campo in più.

Le coordinate dell'anagrafica si correggono con OpenStreetMap e gli impianti posizionati lontano dal loro comune
non si pubblicano (vedi positions.py).

Uso: python3 build_dataset.py <cartella di output> [URL del dataset precedente] [--places FILE] [--osm FILE]
                              [--roads FILE]
"""

import argparse
import gzip
import json
import os
import statistics
import sys
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# Il workflow usa python3 -I, che non mette la cartella dello script in sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from headings import heading, load_roads  # noqa: E402
from positions import fix_positions, load_municipalities, load_osm  # noqa: E402

FORMAT_VERSION = 1
BASE_URL = "https://www.mimit.gov.it/images/exportCSV/"
STATIONS_URL = BASE_URL + "anagrafica_impianti_attivi.csv"
PRICES_URL = BASE_URL + "prezzo_alle_8.csv"
# Contatti di chi scarica i dati: il repository della pipeline e l'email dell'app.
USER_AGENT = "PompaSmart-dataset/1.0 (+https://github.com/LizardNerd/data-pipeline; trophylandgamer@gmail.com)"

ROME = ZoneInfo("Europe/Rome")
MAX_PRICE_AGE_DAYS = 15
MEDIAN_MIN_FACTOR = 0.6
MEDIAN_MAX_FACTOR = 2.0
# Limiti larghi del territorio italiano, per scartare coordinate assenti o errate.
LAT_RANGE = (35.0, 47.5)
LON_RANGE = (6.0, 19.0)

OUTPUT_NAME = f"carburanti-v{FORMAT_VERSION}.txt.gz"


def download(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        raw = response.read()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def data_rows(text: str):
    """Restituisce (data di estrazione, righe dopo l'intestazione 'idImpianto|...')."""
    lines = text.splitlines()
    extraction = None
    for i, line in enumerate(lines):
        if line.startswith("Estrazione del"):
            extraction = line.removeprefix("Estrazione del").strip()
        elif line.startswith("idImpianto"):
            return extraction, [row for row in lines[i + 1:] if row.strip()]
    return extraction, []


def clean(value: str) -> str:
    # '|' è il separatore del formato di output: non può comparire nei campi.
    return " ".join(value.replace("|", " ").split())


def to_float(value: str):
    try:
        return float(value.strip().replace(",", "."))
    except ValueError:
        return None


def parse_stations(text: str) -> dict:
    """Restituisce {id: campi dell'impianto}; la riga S si scrive alla fine, dopo la correzione delle coordinate."""
    _, rows = data_rows(text)
    stations = {}
    for line in rows:
        f = line.split("|")
        if len(f) < 10:
            continue
        n = len(f)
        try:
            station_id = int(f[0].strip())
        except ValueError:
            continue
        lat, lon = to_float(f[n - 2]), to_float(f[n - 1])
        if lat is None or lon is None:
            continue
        if not (LAT_RANGE[0] <= lat <= LAT_RANGE[1] and LON_RANGE[0] <= lon <= LON_RANGE[1]):
            continue
        # Campi in eccesso dovuti a '|' nel nome: i primi 4 e gli ultimi 5 sono fissi.
        name = clean(" ".join(f[4:n - 5]))
        address, municipality, province = (clean(v) for v in f[n - 5:n - 2])
        stations[station_id] = {
            "brand": clean(f[2]), "name": name, "address": address,
            "municipality": municipality, "province": province, "lat": lat, "lon": lon,
        }
    return stations


def station_line(station_id: int, s: dict) -> str:
    return (
        f"S|{station_id}|{s['brand']}|{s['name']}|{s['address']}|{s['municipality']}|{s['province']}"
        f"|{s['lat']:.6f}|{s['lon']:.6f}" + (f"|{s['heading']}" if s.get("heading") is not None else "")
    )


def oldest_fresh_day(now: datetime):
    """Primo giorno di comunicazione di un prezzo aggiornato: prima di questo il prezzo è vecchio."""
    return (now - timedelta(days=MAX_PRICE_AGE_DAYS)).date()


def parse_prices(text: str, stations: dict, now: datetime):
    """
    Restituisce (data estrazione, {(id, carburante, self): (prezzo, data, vecchio)}, statistiche).
    vecchio: il prezzo è stato comunicato più di MAX_PRICE_AGE_DAYS giorni prima.
    """
    extraction, rows = data_rows(text)
    oldest = oldest_fresh_day(now)
    candidates = []
    by_fuel = defaultdict(list)
    stats = Counter()
    for line in rows:
        f = line.split("|")
        if len(f) < 5:
            stats["malformed"] += 1
            continue
        try:
            station_id = int(f[0].strip())
        except ValueError:
            stats["malformed"] += 1
            continue
        if station_id not in stations:
            stats["unknown_station"] += 1
            continue
        fuel = clean(f[1]).lower()
        price = to_float(f[2])
        if not fuel or price is None or price <= 0:
            stats["malformed"] += 1
            continue
        try:
            date = datetime.strptime(f[4].strip(), "%d/%m/%Y %H:%M:%S").replace(tzinfo=ROME)
        except ValueError:
            stats["bad_date"] += 1
            continue
        stale = date.date() < oldest
        candidates.append((station_id, fuel, f[3].strip() == "1", price, date, stale))
        # La mediana si calcola sui soli prezzi aggiornati: quelli vecchi non devono spostarla.
        if not stale:
            by_fuel[fuel].append(price)

    bounds = {}
    for fuel, fuel_prices in by_fuel.items():
        median = statistics.median(fuel_prices)
        bounds[fuel] = (MEDIAN_MIN_FACTOR * median, MEDIAN_MAX_FACTOR * median)
    best = {}
    for station_id, fuel, is_self, price, date, stale in candidates:
        low, high = bounds.get(fuel, (0.0, 0.0))
        if not (low <= price <= high):
            stats["outlier"] += 1
            continue
        key = (station_id, fuel, is_self)
        # Un prezzo aggiornato vince su uno vecchio; a parità, il più basso.
        if key not in best or (stale, price) < (best[key][2], best[key][0]):
            best[key] = (price, date, stale)
    return extraction, best, stats


def previous_prices(url: str) -> dict:
    """Prezzi del dataset pubblicato in precedenza: {(id, carburante, self): (prezzo, data)}; vuoto se non leggibile."""
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=60) as response:
            text = gzip.decompress(response.read()).decode("utf-8")
    except Exception as error:  # noqa: BLE001 - senza dataset precedente si pubblica solo quello del giorno
        print(f"Dataset precedente non leggibile ({error}): nessun prezzo recuperato", file=sys.stderr)
        return {}
    prices = {}
    for line in text.splitlines():
        f = line.split("|")
        # Righe P (prezzi aggiornati) e V (vecchi): se un prezzo sia vecchio lo decide di nuovo carry_over.
        if f[0] not in ("P", "V") or len(f) != 6:
            continue
        try:
            date = datetime.strptime(f[5], "%d/%m/%Y").replace(tzinfo=ROME)
            prices[(int(f[1]), f[2], f[3] == "1")] = (float(f[4]), date)
        except ValueError:
            continue
    return prices


def carry_over(prices: dict, previous: dict, stations: dict, now: datetime) -> int:
    """
    Il file prezzi MIMIT a volte non contiene per qualche giorno impianti che restano nell'anagrafica degli
    impianti attivi: nell'app sparirebbero per poi ricomparire. Per questi impianti si tengono i prezzi già
    pubblicati, che diventano vecchi (righe V) dopo MAX_PRICE_AGE_DAYS giorni come tutti gli altri: un impianto
    sparisce solo quando esce dall'anagrafica. Si recuperano solo impianti senza alcun prezzo nel file del
    giorno: se il MIMIT ne riporta anche uno solo, i carburanti mancanti sono davvero cambiati.
    Restituisce i prezzi recuperati.
    """
    oldest = oldest_fresh_day(now)
    present = {station_id for station_id, _, _ in prices}
    recovered = 0
    for (station_id, fuel, is_self), (price, date) in previous.items():
        if station_id in present or station_id not in stations:
            continue
        prices[(station_id, fuel, is_self)] = (price, date, date.date() < oldest)
        recovered += 1
    return recovered


def build(output_dir: Path, previous_url=None, places_file=None, osm_file=None, roads_file=None) -> dict:
    now = datetime.now(ROME)
    # I due file sono indipendenti: scaricarli in parallelo dimezza l'attesa sul server MIMIT.
    with ThreadPoolExecutor(max_workers=2) as pool:
        stations_text, prices_text = pool.map(download, (STATIONS_URL, PRICES_URL))
    stations = parse_stations(stations_text)
    # Coordinate corrette con OpenStreetMap; tolti gli impianti posizionati lontano dal loro comune.
    positions = fix_positions(stations, load_osm(osm_file), load_municipalities(places_file))
    for station_id, shift_m, ref in positions.pop("_corrected"):
        print(f"Posizione da OSM {ref}: impianto {station_id} spostato di {shift_m} m", file=sys.stderr)
    for station_id, distance_km, municipality, province in positions.pop("_dropped"):
        print(f"Tolto l'impianto {station_id}: a {distance_km} km da {municipality} ({province})", file=sys.stderr)
    # Verso di marcia delle aree di servizio, sulle coordinate già corrette.
    roads = load_roads(roads_file)
    for s in stations.values():
        s["heading"] = heading(roads, s["lat"], s["lon"])
    extraction, prices, stats = parse_prices(prices_text, stations, now)
    fresh = sum(1 for _, _, stale in prices.values() if not stale)
    if len(stations) < 10_000 or fresh < 20_000:
        # Protezione contro file MIMIT vuoti o troncati: meglio lasciare online il dataset precedente.
        raise SystemExit(f"Dataset sospetto: {len(stations)} impianti, {fresh} prezzi aggiornati")
    recovered = carry_over(prices, previous_prices(previous_url), stations, now) if previous_url else 0

    with_prices = {station_id for station_id, _, _ in prices}
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [f"#carburanti|{FORMAT_VERSION}|{extraction or ''}|{generated}"]
    lines.extend(station_line(station_id, stations[station_id]) for station_id in sorted(with_prices))
    for (station_id, fuel, is_self), (price, date, stale) in sorted(prices.items()):
        kind = "V" if stale else "P"
        lines.append(f"{kind}|{station_id}|{fuel}|{int(is_self)}|{price:.3f}|{date:%d/%m/%Y}")
    stale_count = sum(1 for _, _, stale in prices.values() if stale)

    output_dir.mkdir(parents=True, exist_ok=True)
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    # mtime=0: a parità di contenuto il file compresso è identico byte per byte.
    (output_dir / OUTPUT_NAME).write_bytes(gzip.compress(payload, compresslevel=9, mtime=0))

    meta = {
        "format": FORMAT_VERSION,
        "file": OUTPUT_NAME,
        "extraction": extraction,
        "generated": generated,
        # Commit della pipeline che ha generato i file: check_new_data.py ripubblica se il codice cambia.
        "commit": os.environ.get("GITHUB_SHA"),
        "stations": len(with_prices),
        "prices": len(prices) - stale_count,
        # Prezzi comunicati più di MAX_PRICE_AGE_DAYS giorni prima (righe V): l'app li mostra come non aggiornati.
        "stale_prices": stale_count,
        "discarded": dict(stats),
        # Prezzi assenti dal file MIMIT del giorno, ripresi dal dataset precedente (vedi carry_over).
        "carried_over": recovered,
        "positions": positions,
        # Impianti con il verso di marcia servito (aree di servizio di autostrade e superstrade).
        "headings": sum(1 for station_id in with_prices if stations[station_id].get("heading") is not None),
        "source": "MIMIT – Osservatorio prezzi carburanti (open data)",
        "license": "Italian Open Data License 2.0 (IODL 2.0), https://www.dati.gov.it/iodl/2.0/ - titolare: Ministero delle Imprese e del Made in Italy; coordinate corrette e direzione delle aree di servizio con dati © OpenStreetMap contributors, Open Database License (ODbL), https://www.openstreetmap.org/copyright",
        "credits": "Regole di pulizia da Prezzi Carburante di dstmrk, https://github.com/dstmrk/prezzi-carburante (MIT)",
    }
    (output_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    return meta


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Genera il dataset dei prezzi carburante per PompaSmart.")
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("previous_url", nargs="?", help="URL del dataset pubblicato in precedenza")
    parser.add_argument("--places", type=Path, help="indice delle località (build_places.py), per i comuni")
    parser.add_argument("--osm", type=Path, help="posizioni OSM dei distributori (fetch_osm_positions.py)")
    parser.add_argument("--roads", type=Path, help="strade intorno ai distributori (fetch_osm_roads.py)")
    args = parser.parse_args()
    meta = build(args.output_dir, args.previous_url, args.places, args.osm, args.roads)
    print(json.dumps(meta, ensure_ascii=False, indent=2))
