"""
Correzione delle coordinate degli impianti dell'anagrafica MIMIT.

Le coordinate le inserisce il gestore e nessuno le verifica: in centinaia di casi il punto è a qualche centinaio
di metri dalle pompe (il civico, il centro della via), in un centinaio è in un altro comune o in un'altra regione
(la sede dell'azienda, coordinate sbagliate). Nell'app un distributore nel posto sbagliato è un rischio: l'utente
può andare dove non c'è niente.

1. Se OpenStreetMap ha un distributore con lo stesso id MIMIT (tag ref:mise, vedi fetch_osm_positions.py) in una
   posizione diversa, vale quella: in OSM i distributori li posizionano i mappatori sulle foto aeree.
2. Un impianto lontano più di MAX_FROM_MUNICIPALITY_KM dal capoluogo del suo comune (dall'indice delle località,
   vedi build_places.py), senza una posizione OSM plausibile, non si pubblica: meglio non mostrarlo che mostrarlo
   in un'altra zona. Resta però se OSM ha un distributore senza id, o con il suo id, entro CONFIRMED_KM dalle
   coordinate MIMIT: allora le coordinate sono giuste e a essere sbagliato è il comune dichiarato, oppure il comune
   è molto esteso o fatto di più isole (Lipari, Lampedusa e Linosa). Un distributore OSM con l'id di un altro
   impianto non conferma niente: spesso il gestore ha copiato le coordinate di un altro impianto.
"""

import gzip
import math
import unicodedata
from pathlib import Path

# Oltre questa distanza dal capoluogo del comune dichiarato le coordinate sono sbagliate. È larga perché alcuni
# comuni sono molto estesi (Roma arriva a circa 30 km dal centro).
MAX_FROM_MUNICIPALITY_KM = 35.0
# Sotto questa distanza MIMIT e OSM indicano lo stesso punto: si tengono le coordinate MIMIT.
SAME_PLACE_KM = 0.05
# Senza il comune per verificarla, una posizione OSM si accetta solo se vicina a quella MIMIT.
MAX_UNVERIFIED_SHIFT_KM = 5.0
# Un distributore OSM entro questa distanza conferma le coordinate MIMIT.
CONFIRMED_KM = 0.15
GRID = 50  # celle della griglia per la ricerca del distributore OSM più vicino, ~2 km


def km(a, b) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


def normalize(name: str) -> str:
    """Nome di comune confrontabile: "CANTU'" e "Cantù" → "cantu"."""
    text = unicodedata.normalize("NFD", name.lower())
    text = "".join(c if c.isalnum() else " " for c in text if not unicodedata.combining(c))
    return " ".join(text.split())


def load_municipalities(path: Path) -> dict:
    """{(nome normalizzato, sigla provincia): (lat, lon)} dalle righe C dell'indice delle località."""
    municipalities = {}
    if not path or not path.exists():
        return municipalities
    for line in gzip.decompress(path.read_bytes()).decode("utf-8").splitlines():
        f = line.split("|")
        if f[0] != "C" or len(f) < 8:
            continue
        seat = (float(f[5]), float(f[6]))
        # Comuni bilingui ("Vandoies/Vintl"): il MIMIT può usare l'uno o l'altro nome, o entrambi.
        for name in [f[2], *f[2].split("/")]:
            municipalities[(normalize(name), f[3].upper())] = seat
    return municipalities


class OsmFuel:
    """Distributori OpenStreetMap dal file di fetch_osm_positions.py."""

    def __init__(self, path: Path = None):
        self.by_ref = {}
        self.grid = {}
        if not path or not path.exists():
            return
        for line in gzip.decompress(path.read_bytes()).decode("utf-8").splitlines():
            f = line.split("|")
            if line.startswith("#") or len(f) < 4:
                continue
            point = (float(f[1]), float(f[2]), f[3])
            ref = int(f[0]) if f[0] else None
            if ref is not None:
                self.by_ref.setdefault(ref, []).append(point)
            self.grid.setdefault((int(point[0] * GRID), int(point[1] * GRID)), []).append((*point[:2], ref))

    def confirms(self, station_id: int, point, radius_km: float) -> bool:
        """C'è un distributore OSM senza id, o con [station_id], entro [radius_km] da [point]."""
        i, j = int(point[0] * GRID), int(point[1] * GRID)
        return any(
            ref in (None, station_id) and km(point, (lat, lon)) <= radius_km
            for di in (-1, 0, 1) for dj in (-1, 0, 1)
            for lat, lon, ref in self.grid.get((i + di, j + dj), ())
        )


def load_osm(path: Path) -> OsmFuel:
    return OsmFuel(path)


def fix_positions(stations: dict, osm: OsmFuel, municipalities: dict) -> dict:
    """
    Corregge sul posto le coordinate di [stations] ({id: dict con lat, lon, municipality, province}) e toglie gli
    impianti con coordinate impossibili. Restituisce le statistiche e gli impianti tolti, per il log.
    """
    corrected, dropped, unchecked = [], [], 0
    for station_id in list(stations):
        station = stations[station_id]
        mimit = (station["lat"], station["lon"])
        seat = municipalities.get((normalize(station["municipality"]), station["province"].upper()))
        if seat is None:
            unchecked += 1

        def plausible(point):
            return seat is None or km(seat, point) <= MAX_FROM_MUNICIPALITY_KM

        candidates = [
            (km(mimit, (lat, lon)), (lat, lon), ref)
            for lat, lon, ref in osm.by_ref.get(station_id, [])
            if plausible((lat, lon)) and (seat is not None or km(mimit, (lat, lon)) <= MAX_UNVERIFIED_SHIFT_KM)
        ]
        if candidates:
            shift, point, ref = min(candidates)
            if shift > SAME_PLACE_KM:
                station["lat"], station["lon"] = point
                corrected.append((station_id, round(shift * 1000), ref))
            continue
        if not plausible(mimit) and not osm.confirms(station_id, mimit, CONFIRMED_KM):
            dropped.append((station_id, round(km(seat, mimit)), station["municipality"], station["province"]))
            del stations[station_id]
    return {
        "osm_corrected": len(corrected),
        "dropped_far_from_municipality": len(dropped),
        "municipality_not_found": unchecked,
        "_corrected": corrected,
        "_dropped": dropped,
    }
