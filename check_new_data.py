#!/usr/bin/env python3
"""
Decide se il workflow deve rigenerare e ripubblicare il dataset.

Il MIMIT pubblica una volta al giorno, in mattinata, l'estrazione del giorno prima
("Estrazione del 2026-12-07" compare l'8 dicembre). Il workflow viene avviato ogni 15 minuti,
quindi quasi sempre il dataset online è già aggiornato e si può saltare tutto.

    python3 check_new_data.py published <url di meta.json>
        Senza VPN. Salta se il dataset online è stato generato da questo stesso commit, ha il verso di marcia
        delle aree di servizio e contiene già l'estrazione di ieri (fuso di Roma): oggi non può arrivare niente
        di nuovo.

    python3 check_new_data.py mimit <url di meta.json>
        Con la VPN attiva. Legge solo la prima riga del file prezzi MIMIT e salta se l'estrazione
        è la stessa già pubblicata.

Scrive skip=true oppure skip=false in $GITHUB_OUTPUT (o su stdout fuori da GitHub Actions).
Nel dubbio (meta.json irraggiungibile, formati inattesi, errori di rete) non salta mai:
al massimo si ripubblica lo stesso file.
"""

import json
import os
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

# Il workflow usa python3 -I, che non mette la cartella dello script in sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_dataset import PRICES_URL, USER_AGENT  # noqa: E402

ROME = ZoneInfo("Europe/Rome")


def published_meta(url: str):
    # Parametro sempre diverso: la CDN di GitHub Pages tiene in cache meta.json per qualche minuto.
    request = urllib.request.Request(f"{url}?t={int(time.time())}", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except Exception as error:  # noqa: BLE001 - qualsiasi errore vuol dire "non saltare"
        print(f"meta.json pubblicato non leggibile ({error}): si rigenera")
        return None


def mimit_extraction():
    # Basta la prima riga ("Estrazione del AAAA-MM-GG"): si chiedono solo i primi byte del file.
    request = urllib.request.Request(PRICES_URL, headers={"User-Agent": USER_AGENT, "Range": "bytes=0-1023"})
    with urllib.request.urlopen(request, timeout=60) as response:
        head = response.read(1024).decode("utf-8", errors="replace")
    first = head.splitlines()[0] if head else ""
    return first.removeprefix("Estrazione del").strip() if first.startswith("Estrazione del") else None


def decide(mode: str, meta_url: str):
    """Restituisce (salta?, motivo)."""
    meta = published_meta(meta_url)
    if meta is None:
        return False, "dataset pubblicato non disponibile"
    published = meta.get("extraction")
    commit = os.environ.get("GITHUB_SHA")
    if commit and meta.get("commit") != commit:
        return False, f"il dataset online viene da un altro commit ({meta.get('commit')})"
    if not meta.get("headings"):
        # Strade OSM non arrivate (Overpass sovraccarico) e nessuna copia da riusare: si riprova al giro dopo.
        return False, "il dataset online non ha il verso di marcia delle aree di servizio"

    if mode == "published":
        try:
            published_day = date.fromisoformat(published)
        except (TypeError, ValueError):
            return False, f"data di estrazione pubblicata non riconosciuta ({published!r})"
        yesterday = datetime.now(ROME).date() - timedelta(days=1)
        if published_day >= yesterday:
            return True, f"online c'è già l'estrazione {published}, la più recente possibile oggi"
        return False, f"online c'è l'estrazione {published}: si controlla il MIMIT"

    try:
        current = mimit_extraction()
    except Exception as error:  # noqa: BLE001
        return False, f"intestazione MIMIT non leggibile ({error})"
    if current and current == published:
        return True, f"il MIMIT ha ancora l'estrazione {current}, già pubblicata"
    return False, f"nuova estrazione MIMIT: {current} (online {published})"


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ("published", "mimit"):
        raise SystemExit(__doc__)
    skip, reason = decide(sys.argv[1], sys.argv[2])
    print(("Salto: " if skip else "Pubblico: ") + reason)
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a") as f:
            f.write(f"skip={'true' if skip else 'false'}\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(("**Nessuna novità**: " if skip else "**Da pubblicare**: ") + reason + "\n\n")


if __name__ == "__main__":
    main()
