# Dataset carburanti per PompaSmart

Pubblica ogni giorno un file statico con impianti e prezzi dei carburanti in Italia,
ricavato dagli open data del MIMIT, che l'app Android scarica una volta al giorno.

- **Fonte dati:** [MIMIT – Carburanti, prezzi praticati e anagrafica degli impianti](https://www.mimit.gov.it/it/open-data/elenco-dataset/carburanti-prezzi-praticati-e-anagrafica-degli-impianti)
- **Licenza dei dati:** [Italian Open Data License 2.0 (IODL 2.0)](https://www.dati.gov.it/iodl/2.0/), titolare il
  Ministero delle Imprese e del Made in Italy. Il dataset pubblicato qui ne è una rielaborazione e resta soggetto alla
  stessa licenza: chi lo riusa deve citare la fonte (MIMIT) e la licenza. I prezzi sono comunicati dai gestori e
  possono contenere errori; il progetto non è affiliato al Ministero.
- **Regole di pulizia:** riprese da [Prezzi Carburante](https://github.com/dstmrk/prezzi-carburante) di dstmrk (licenza MIT)

## Come funziona

`build_dataset.py` (solo libreria standard, Python ≥ 3.9) scarica i due CSV MIMIT, li pulisce e scrive:

- `carburanti-v1.txt.gz`: il dataset compresso (~1,3 MB), formato descritto in testa allo script;
- `meta.json`: data di estrazione, conteggi e record scartati, utile per il monitoraggio.

Se il MIMIT pubblica file vuoti o troncati lo script termina con errore e resta online il dataset precedente.

Nell'app un distributore sparisce solo quando esce dall'anagrafica degli impianti attivi:

- i prezzi comunicati più di 15 giorni prima non si scartano, ma si pubblicano come righe `V` (`stale_prices` in
  `meta.json`). L'app li mostra in grigio come "non aggiornati" e non li usa per fasce, più economico, medie e
  notifiche; le versioni precedenti dell'app ignorano queste righe;
- il file prezzi MIMIT a volte non contiene, per qualche giorno, impianti ancora attivi: per questi lo script tiene
  i prezzi del dataset già pubblicato (secondo argomento, l'URL di `carburanti-v1.txt.gz`), che diventano `V` dopo
  15 giorni come gli altri; `meta.json` ne riporta il numero in `carried_over`.

```bash
python3 build_dataset.py public   # genera i file in public/
python3 build_places.py public    # genera l'indice delle località
```

Le coordinate dell'anagrafica MIMIT le inserisce il gestore e nessuno le verifica: centinaia di impianti sono a
qualche centinaio di metri dalle pompe, un centinaio in un altro comune o in un'altra regione. `fetch_osm_positions.py`
scarica da OpenStreetMap (al massimo una volta a settimana, tenendo l'ultima copia valida se Overpass non risponde)
i distributori italiani e il loro id MIMIT (`ref:mise`), pubblicati in `osm-distributori-v1.txt.gz`. Poi
`positions.py`, dentro `build_dataset.py`:

- usa la posizione OSM quando OSM riporta lo stesso id in un punto diverso (`osm_corrected` in `meta.json`);
- non pubblica gli impianti a più di 35 km dal capoluogo del comune dichiarato senza una posizione OSM plausibile,
  a meno che OSM non abbia un distributore proprio in quel punto (`dropped_far_from_municipality`).

Le coordinate corrette sono dati © OpenStreetMap contributors (ODbL): il dataset ne riporta l'attribuzione.

Le aree di servizio di autostrade e superstrade si raggiungono da un solo verso di marcia. `fetch_osm_roads.py`
scarica da OpenStreetMap (anche questo al massimo una volta a settimana, con la stessa riserva) le carreggiate a senso
unico vicine ai distributori e le altre strade intorno, pubblicate in `osm-strade-v1.txt.gz`. `headings.py`, dentro
`build_dataset.py`, dà a ogni impianto che si affaccia su una carreggiata (entro 150 m, senza un'altra strada più
vicina) la direzione di quella carreggiata, nel campo facoltativo in fondo alle righe `S` (`headings` in `meta.json`).
Nei tragitti l'app non propone gli impianti con la direzione opposta a quella di marcia, anche dove andata e ritorno
seguono strade diverse o le carreggiate distano pochi metri.

`build_places.py` genera `localita-v1.txt.gz` (~0,9 MB): comuni, frazioni e quartieri d'Italia da
[GeoNames](https://www.geonames.org) (licenza CC BY 4.0), con comune e provincia di appartenenza. L'app lo usa per
suggerire le località mentre si scrive, anche con parole incomplete, senza interrogare un geocoder online.
Il formato è descritto in testa allo script. Se GeoNames non è raggiungibile si ripubblica l'indice già online.

## Pubblicazione

Il workflow `.github/workflows/publish.yml` pubblica `public/` su GitHub Pages. Lo avvia ogni 15 minuti
un cronjob esterno (cron-job.org) tramite l'API `workflow_dispatch`, ed è l'unico avvio: GitHub salta spesso i job
programmati. Il job finale `cleanup` elimina le esecuzioni concluse da più di 3 giorni.

Il MIMIT pubblica una sola estrazione al giorno (in mattinata, con la data del giorno prima), quindi
`check_new_data.py` ferma subito il workflow quando non c'è niente di nuovo:

- se il `meta.json` online contiene già l'estrazione di ieri, si salta tutto, anche la VPN;
- altrimenti, con la VPN attiva, si legge solo la prima riga del file prezzi MIMIT e si salta se l'estrazione è
  la stessa già pubblicata.

Si ripubblica sempre quando il dataset online è stato generato da un altro commit (campo `commit` di `meta.json`),
così le modifiche allo script o a `site/` vanno online al primo avvio. Per forzare la pubblicazione:
*Run workflow* con l'opzione **force**.
Insieme al dataset pubblica le pagine statiche in `site/`, come l'informativa privacy dell'app
(`https://<utente>.github.io/<repository>/privacy.html`).

1. Crea un repository GitHub con il contenuto di questa cartella.
2. In *Settings › Pages* scegli **Source: GitHub Actions**.
3. Il MIMIT non risponde agli IP dei runner GitHub, quindi il download passa da una VPN WireGuard in Italia:
   salva la configurazione (es. Proton VPN, server italiano, NetShield disattivato) nel secret `PROTON_WG_CONF`.
4. Avvia il workflow da *Actions › Pubblica dataset carburanti › Run workflow*.
5. Il file sarà su `https://<utente>.github.io/<repository>/carburanti-v1.txt.gz`:
   imposta questo URL in `fuelDataUrl` nel `gradle.properties` dell'app.

### Traffico e CDN

Ogni utente scarica il file al massimo una volta al giorno (richieste condizionali con
`If-Modified-Since`). GitHub Pages ha però un limite indicativo di 100 GB al mese,
cioè circa 2.500 utenti attivi ogni giorno. Oltre quella soglia conviene servire `public/`
da **Cloudflare Pages** o **Cloudflare R2**, senza costi di traffico in uscita:
basta sostituire il job `deploy` con la pubblicazione su Cloudflare e aggiornare `fuelDataUrl`.

## Compatibilità

Il nome del file contiene la versione del formato. Una modifica incompatibile va pubblicata
con un nuovo nome (`carburanti-v2.txt.gz`) mantenendo anche il vecchio finché le versioni
dell'app che lo leggono sono in circolazione.
