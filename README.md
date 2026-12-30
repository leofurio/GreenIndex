# 🌿 GreenIndex

![GreenIndex](greenindex-badge.svg)

**How green is your code?**

GreenIndex analizza un repository alla ricerca di **violazioni di regole di
consumo tecnologico** (anti-pattern che sprecano CPU, memoria, rete ed energia)
e calcola un **KPI sintetico da 0 a 100** con una **classe di efficienza A–G**
in stile etichetta energetica.

L'idea è semplice: più il codice viola regole di efficienza, più basso è il
GreenIndex. Il KPI è pensato per essere usato sia come cruscotto visuale sia
come **gate di qualità in CI/CD**.

```
  GreenIndex:  99.0/100  ██████████████████████████████  classe A (Eccellente)
  3053 righe di codice • 23 file di codice • 1 violazioni • densità 1.0 pen./KLOC
```

---

## Caratteristiche

- 🔎 **Analisi multi-linguaggio** (Python, JavaScript/TypeScript, Java, C/C++,
  C#, Go, Ruby, PHP, SQL, HTML/CSS, Dockerfile…).
- 🧠 **Rilevamento accurato**: AST per Python, scanner strutturale dei cicli
  per i linguaggi C-like e regole regex con rimozione di commenti/stringhe per
  ridurre i falsi positivi.
- 📊 **KPI GreenIndex** (0–100) e **classe energetica A–G**, con scomposizione
  per categoria di impatto e per regola.
- 🛠️ **Guida "come risolverlo"** per ogni segnalazione: passi operativi ed
  esempio di codice *prima/dopo*, sia nel report sia nel catalogo `/rules`.
- 🖥️ **CLI** con report a colori, export **JSON**, **HTML** autonomo e
  **badge SVG** per il README.
- 🌐 **Dashboard web** (Flask) per analizzare un percorso locale o un URL git.
- ✅ **Gate per la CI**: `--min-score` fa fallire la build sotto soglia, con
  **GitHub Action** pronta all'uso (`action.yml`).
- 🔇 **Governance delle segnalazioni**: soppressioni inline
  (`# greenindex: ignore GCxxx`), configurazione per repository
  (`.greenindex.toml`) e **baseline** per adottare il gate su codebase con
  debito pregresso ("blocca solo le violazioni nuove").
- 🌱 **Leggero per definizione**: nessun framework JS pesante, CSS inline,
  poche dipendenze.

---

## Installazione

Requisiti: Python ≥ 3.8.

```bash
# Clona il repository
git clone https://github.com/leofurio/GreenIndex.git
cd GreenIndex

# Installazione (CLI + export HTML)
pip install .

# Con la dashboard web
pip install ".[web]"
```

Per lo sviluppo (test inclusi):

```bash
pip install ".[dev]"
pytest
```

---

## Uso da riga di comando

```bash
# Analizza la cartella corrente
greenindex analyze .

# Analizza un percorso e genera i report
greenindex analyze /path/al/repo --html report.html --json report.json

# Analizza direttamente un repository remoto (clone shallow)
greenindex analyze https://github.com/utente/repo.git

# Gate per la CI: esce con codice 1 se il GreenIndex è sotto 70
greenindex analyze . --min-score 70
```

In alternativa: `python -m greenindex analyze .`

Opzioni principali di `analyze`:

| Opzione | Descrizione |
|---|---|
| `--json FILE` | Scrive un report JSON completo. |
| `--html FILE` | Scrive un report HTML autonomo. |
| `--badge FILE` | Scrive un badge SVG con punteggio e classe (per il README). |
| `--min-score N` | Esce con codice 1 se il GreenIndex < N (gate CI). |
| `--write-baseline [FILE]` | Fotografa le violazioni attuali in una baseline e salta il gate. |
| `--baseline FILE` | Applica una baseline specifica (default: auto-rilevata nel repo). |
| `--no-baseline` | Non applica nessuna baseline. |
| `--include-tests` | Conta nel punteggio anche il codice di test (escluso di default). |
| `-k FLOAT` | Costante di scala della penalità (default 1.0). |
| `--no-color` | Disabilita i colori ANSI. |
| `--quiet` | Non stampa il report a terminale. |

---

## Governare le segnalazioni

Ogni analizzatore euristico produce qualche falso positivo: senza una "valvola
di sfogo" il primo falso positivo su una regola grave rende il gate CI
inutilizzabile. GreenIndex offre tre livelli di controllo.

### 1. Soppressione inline (una singola occorrenza)

Un commento sulla riga silenzia la segnalazione, in qualunque linguaggio:

```python
time.sleep(backoff)   # greenindex: ignore GC003  (retry con backoff: voluto)
```

```sql
SELECT * FROM config; -- greenindex: ignore
```

- `greenindex: ignore` — ignora **tutte** le regole sulla riga;
- `greenindex: ignore GC003, GC040` — ignora solo le regole elencate;
- `greenindex: ignore-file` — ignora l'intero file;
- su una riga di **solo commento**, il marcatore vale per la riga successiva.

### 2. Configurazione per repository (`.greenindex.toml`)

Nella root del repository analizzato (in alternativa: `[tool.greenindex]`
in `pyproject.toml`). Le opzioni CLI hanno sempre la precedenza.

```toml
[greenindex]
disable   = ["GC041"]              # regole spente per tutto il repo
exclude   = ["migrations/*", "vendor"]  # path esclusi dall'analisi
min_score = 70                     # soglia del gate CI
k         = 1.0                    # scala della severità del punteggio
baseline  = ".greenindex-baseline.json"
include_tests = false              # true = anche i test pesano sul punteggio
```

Questo stesso repository si auto-analizza con un [`.greenindex.toml`](.greenindex.toml)
che esclude gli esempi di anti-pattern citati nelle regole e nei test.

**Codice di test.** Di default i file di test (cartelle `test`, `tests`,
`__tests__`, `spec`, `testdata` e nomi come `test_*.py`, `*.spec.ts`,
`*Test.java`) non contano: non girano in produzione e falserebbero sia le
violazioni sia le righe di codice. Il report indica quanti ne sono stati esclusi;
per contarli usa `--include-tests` o `include_tests = true`.

### 3. Baseline (adottare il gate su codebase esistenti)

Su un progetto con debito pregresso non serve azzerare 400 segnalazioni prima
di attivare il gate: basta **non peggiorare**.

```bash
greenindex analyze . --write-baseline      # fotografa lo stato attuale
git add .greenindex-baseline.json          # committa la baseline
greenindex analyze . --min-score 90        # d'ora in poi contano solo le violazioni NUOVE
```

Le violazioni in baseline sono identificate da un fingerprint su
(regola, file, contenuto della riga): spostare il codice non le "risveglia",
ma ogni violazione nuova fa scattare il gate.

---

## Dashboard web

```bash
greenindex serve              # http://127.0.0.1:8000
greenindex serve --port 5000
```

La dashboard ha due modalità:

- **locale** (default): inserisci un **percorso locale** o un **URL `.git`**
  (richiede `git`) e ottieni il cruscotto con gauge, etichetta energetica A–G,
  scomposizione per categoria e dettaglio delle violazioni con suggerimenti.
- **hosted** (`HOSTED=True`, pensata per il deploy pubblico): analizza un
  **repository GitHub pubblico** (scaricato via HTTPS, senza `git`) oppure uno
  **snippet di codice incollato**. Non accede al filesystem dell'utente.

È disponibile anche un'API JSON:

```bash
curl "http://127.0.0.1:8000/api/analyze?target=/path/al/repo"
# in hosted: ?target=https://github.com/utente/repo  oppure  utente/repo
```

> ⚠️ **Sicurezza**: in modalità locale la dashboard legge percorsi locali e può
> clonare URL git: non esporla su reti non fidate. In modalità hosted gli host
> remoti sono limitati a una whitelist (`github.com`) per mitigare gli SSRF.

---

## 🚀 Deploy online su Vercel

Il repository è pronto per essere pubblicato come **applicazione serverless**
su [Vercel](https://vercel.com): la dashboard parte automaticamente in modalità
**hosted**.

**Deploy in due passi:**

```bash
npm i -g vercel
vercel            # dalla cartella del progetto (poi: vercel --prod)
```

In alternativa, su [vercel.com](https://vercel.com) scegli *Add New → Project*,
importa questo repository e fai *Deploy*: non serve configurare nulla.

**Cosa offre la versione online:**

- 📦 Analisi di un **repository GitHub pubblico** (incolla l'URL o `owner/repo`).
- ✍️ Analisi di uno **snippet** di codice incollato (con scelta del linguaggio).
- Stesso cruscotto della versione locale (gauge, classe A–G, dettaglio).

**Come funziona** (file inclusi nel repo):

| File | Ruolo |
|---|---|
| `app.py` | Entrypoint Flask rilevato automaticamente da Vercel: espone l'app WSGI in modalità hosted. |
| `api/index.py` | Entrypoint serverless compatibile con configurazioni Vercel/API legacy. |
| `requirements.txt` | Dipendenze installate da Vercel (Flask, Jinja2). |

Niente binario `git` né accesso al filesystem: il repository GitHub viene
scaricato come tarball via HTTPS (`app.py` → `greenindex.web.fetch`).

**Variabili d'ambiente (opzionali):**

- `GITHUB_TOKEN` — alza il limite di richieste all'API di GitHub. I repository
  privati a cui il token ha accesso restano rifiutati, perché chiunque visiti la
  demo potrebbe leggerne il codice nei report.
- `GREENINDEX_ALLOW_PRIVATE=1` — li consente; usalo solo se il deploy è protetto
  da autenticazione.

**Limiti della demo serverless:** solo repository GitHub pubblici, tarball
≤ 30 MB / ≤ 6000 file, timeout della funzione serverless (≈10 s sul piano
Hobby di Vercel), rate limit GitHub di 60 richieste all'ora per IP senza token.
Lo snippet e i repository piccoli rientrano comodamente; per repository grandi
usa la CLI in locale.

---

## Come vengono calcolati KPI, kWh e CO₂e

GreenIndex è un indicatore statico: non misura i consumi reali in produzione,
ma stima la qualità energetica del codice a partire da anti-pattern noti. Ogni
violazione rilevata aggiunge una penalità pari alla gravità della regola.

**Gravità e pesi usati nel calcolo:**

| Gravità | Peso | Significato |
|---|---:|---|
| info | 1 | Segnale lieve, utile soprattutto per pulizia e riproducibilità. |
| minore | 2 | Inefficienza locale o rischio contenuto. |
| media | 3 | Pattern che può crescere male su input o traffico reali. |
| alta | 4 | Spreco significativo di CPU, I/O, rete o storage. |
| critica | 5 | Pattern ad altissimo consumo o potenzialmente abusivo. |

Formula del KPI:

```
penalità   = Σ peso_gravità(violazione)
KLOC       = righe_di_codice / 1000
densità    = penalità / max(KLOC, 0.1)
GreenIndex = 100 · e^(−k · densità / 100)       # k default = 1.0
```

Le `righe_di_codice` escludono righe vuote, commenti e docstring.

La densità normalizza la penalità sui KLOC, così un repository piccolo e uno
grande restano confrontabili. Il minimo `0.1 KLOC` evita che snippet o progetti
minuscoli producano densità infinite o sproporzionate.

Il **decadimento esponenziale** coincide con la retta `100 − densità` per
densità basse (a densità 10 la differenza è mezzo punto), ma non si azzera
mai: densità 30 → 74, 100 → 37, 300 → 5, 600 → 0.2. Così il punteggio continua
a discriminare anche tra progetti molto compromessi e ogni miglioramento muove
sempre l'indicatore — chi passa da densità 300 a 150 vede il punteggio salire,
invece di restare inchiodato a zero come con una formula lineare troncata.

Classi di efficienza:

| Classe | Punteggio | Giudizio |
|:---:|:---:|---|
| **A** | 90–100 | Eccellente |
| **B** | 80–89 | Ottimo |
| **C** | 70–79 | Buono |
| **D** | 60–69 | Sufficiente |
| **E** | 45–59 | Migliorabile |
| **F** | 25–44 | Scarso |
| **G** | 0–24 | Critico |

### Stima illustrativa kWh/anno e kg CO₂e/anno

Il report mostra anche una stima in **kWh/anno** e **kg CO₂e/anno**. È una
stima didattica e comparativa, non una misura scientifica delle emissioni reali:
non usa dati di runtime, traffico, hardware, regione cloud o mix energetico
effettivo. Serve a trasformare le penalità in un ordine di grandezza leggibile.

Coefficienti correnti:

```
kWh_anno_indicativi = penalità · 0.05
kg_CO2e_anno        = kWh_anno_indicativi · 0.30
```

Esempio: 40 punti di penalità producono `40 · 0.05 = 2.0 kWh/anno` indicativi e
`2.0 · 0.30 = 0.6 kg CO₂e/anno` indicativi. Per misure reali servono
strumentazione runtime, metriche di carico, profili hardware e fattori di
emissione della regione in cui gira il software.

---

## Regole di consumo tecnologico

Le regole sono raggruppate per categoria d'impatto:

- **Calcolo / CPU**: complessità evitabile, polling e lavoro ripetuto.
- **Memoria**: caricamenti completi e risorse non chiuse.
- **Rete & I/O**: chiamate remote non governate, N+1 e richieste senza timeout.
- **Dati & Storage**: query non selettive o distruttive senza filtri.
- **Osservabilità**: log e debug che generano I/O o storage inutile.
- **Dipendenze**: librerie pesanti, wildcard import e versioni non riproducibili.
- **Energia & Runtime**: debug, animazioni/timer continui e pattern abusivi.
- **Asset**: immagini/media troppo grandi.
- **Infrastruttura**: immagini Docker non fissate o troppo pesanti.
- **Software Carbon Intensity (SCI)**: anti-pattern che alzano i fattori
  riducibili dell'SCI (energia, hardware, intensità di carbonio).

| ID | Categoria | Regola | Gravità | Cosa intercetta |
|---|---|---|:---:|---|
| GC001 | Calcolo / CPU | Cicli annidati | media | Complessità O(n²) o peggiore su Python e linguaggi C-like. In Python non segnala chi scorre il contenuto dell'elemento esterno (`for riga in tabella: for cella in riga`). |
| GC002 | Calcolo / CPU | Concatenazione di stringhe in un ciclo | minore | `+=` su stringhe dentro loop Python. |
| GC003 | Calcolo / CPU | Busy-wait / polling attivo | alta | `while True` con `sleep` (esclusi i retry con backoff), preferibile con eventi/queue. |
| GC004 | Calcolo / CPU | Regex (ri)compilata dentro un ciclo | minore | `re.compile/search/sub/...` con pattern fisso in loop: precompila fuori. |
| GC005 | Calcolo / CPU | `time.sleep()` in funzione async | media | Sleep bloccante che ferma l'event loop; usa `await asyncio.sleep`. |
| GC006 | Calcolo / CPU | Iterazione pandas con `iterrows()` | minore | Iterazione riga-per-riga lenta; preferisci la vettorizzazione. |
| GC007 | Calcolo / CPU | Ordinamento dentro un ciclo | minore | `sorted()`/`.sort()` ripetuto a ogni iterazione. |
| GC008 | Calcolo / CPU | Appartenenza a lista/tupla letterale in ciclo | info | `x in [..]` O(n) in loop; usa un `set`. |
| GC009 | Calcolo / CPU | Ricorsione senza memoizzazione | minore | Auto-chiamate multiple senza cache (rischio esponenziale). |
| GC010 | Memoria | Lettura dell'intero file in memoria | minore | `read()`, `readlines()`, `readFileSync`, `file_get_contents`. |
| GC011 | Memoria | Risorsa file non chiusa | media | `open()` Python senza context manager `with`. |
| GC012 | Memoria | Materializzazione inutile di una lista | minore | `sum/any/all/min/max([...])`: usa un generatore. |
| GC013 | Memoria | `copy.deepcopy()` dentro un ciclo | minore | Copie profonde ripetute: copia fuori dal loop. |
| GC020 | Rete & I/O | Chiamata di rete dentro un ciclo | alta | HTTP ripetuto in loop Python, JavaScript e TypeScript (anche in `map`/`forEach`). |
| GC021 | Rete & I/O | Query al DB dentro un ciclo (N+1) | alta | Query/ORM ripetuti per elemento in Python, JavaScript e TypeScript (SQL, Prisma, Mongoose, Sequelize, TypeORM). |
| GC022 | Rete & I/O | Richiesta HTTP Python senza timeout | minore | `requests.*(...)` senza `timeout`. |
| GC023 | Rete & I/O | Richiesta HTTP JavaScript senza timeout/abort | minore | `fetch`/`axios` senza `timeout`, `signal` o `AbortController`. |
| GC030 | Dati & Storage | `SELECT *` | minore | Query che trasferiscono colonne non necessarie. |
| GC031 | Dati & Storage | Query senza `WHERE`/`LIMIT` | minore | Letture potenzialmente full-scan. |
| GC032 | Dati & Storage | `UPDATE`/`DELETE` senza `WHERE` | alta | Scritture/cancellazioni non filtrate o full-scan. |
| GC033 | Dati & Storage | `LIKE` con wildcard iniziale | minore | `LIKE '%...'` non-sargable: forza full table scan. |
| GC040 | Osservabilità | `print`/`console.log` di debug | info | Debug lasciato nel codice applicativo. |
| GC041 | Osservabilità | Logging in livello DEBUG | info | `logger.debug`/`logging.debug` persistenti. |
| GC042 | Osservabilità | Messaggio di log formattato in modo eager | info | f-string nel log costruita anche se il livello è disattivo. |
| GC050 | Dipendenze | Import wildcard (`import *`) | info | Import Python non espliciti. |
| GC051 | Dipendenze | Dipendenza pesante | minore | Librerie con footprint elevato quando rilevate nei manifest. |
| GC052 | Dipendenze | Versione dipendenza non vincolata | info | Dipendenze senza vincolo o con `*`/`latest`/`x`. |
| GC060 | Energia & Runtime | Modalità debug abilitata | media | Flag `debug`/`DEBUG` attivi in config o codice. |
| GC061 | Energia & Runtime | Animazione CSS infinita | minore | `animation: ... infinite`. |
| GC062 | Energia & Runtime | Pattern di cryptomining | critica | Script/keyword di mining in contesto d'uso. |
| GC063 | Energia & Runtime | `setInterval` ad alta frequenza | minore | Timer JavaScript sotto 100 ms. |
| GC064 | Energia & Runtime | Media HTML in autoplay | minore | `<video>`/`<audio>` con `autoplay`: decodifica e rete inutili. |
| GC070 | Asset | Asset di grandi dimensioni non ottimizzato | minore | Immagini >500 KB o media/archivi >2 MB. |
| GC071 | Asset | Immagine senza `loading="lazy"` | info | `<img>` senza lazy-load: scarica anche le immagini fuori schermo. |
| GC072 | Asset | Bundle JS/CSS non minificato di grandi dimensioni | minore | File `.js`/`.css` >150 KB non `.min.`. |
| GC080 | Infrastruttura | Immagine Docker con tag non fissato | info | `FROM image` senza tag o con `:latest`. |
| GC081 | Infrastruttura | Dockerfile senza multi-stage build | info | Immagini finali che includono toolchain/build artefact. |
| GC082 | Infrastruttura | Installazione pacchetti senza pulizia cache | info | `pip` senza `--no-cache-dir` / `apt` senza `--no-install-recommends`. |
| GC083 | Infrastruttura | Immagine base Docker non-slim | info | `FROM node/python/ubuntu...` senza `-slim`/`-alpine`. |
| GC084 | Infrastruttura | `ADD` usato al posto di `COPY` | info | `ADD` per file locali: preferisci `COPY`. |
| GC090 | Software Carbon Intensity (SCI) | Schedulazione cron ad altissima frequenza | minore | Cron `* * * * *` (ogni minuto): risvegli continui e nessuna carbon awareness. |
| GC091 | Software Carbon Intensity (SCI) | Container sempre attivo | info | `restart: always` / `restartPolicy: Always`: risorse riservate 24/7. |
| GC092 | Software Carbon Intensity (SCI) | Caching HTTP disabilitato | info | `Cache-Control: no-store`: forza refetch e ricalcolo a ogni richiesta. |
| GC093 | Software Carbon Intensity (SCI) | Repliche fisse elevate senza autoscaling | info | `replicas: ≥4` sempre accese: hardware sovradimensionato. |

### Software Carbon Intensity (SCI)

Le regole della categoria **SCI** si ispirano alla *Software Carbon Intensity
Specification* della [Green Software Foundation](https://sci.greensoftware.foundation/)
(ISO/IEC 21031:2024), che misura il carbonio emesso per unità funzionale del
software:

```
SCI = ((E · I) + M) / R

  E = energia consumata dal software (kWh)
  I = intensità di carbonio della rete elettrica (gCO₂e/kWh)
  M = emissioni "incorporate" dell'hardware (embodied carbon)
  R = unità funzionale (per utente, per richiesta, ...)
```

GreenIndex non calcola l'SCI (servirebbero dati di runtime), ma intercetta
staticamente anti-pattern che fanno crescere i fattori riducibili, secondo i
tre pilastri del green software:

- **Efficienza energetica (E)** — es. GC092 (caching disabilitato).
- **Efficienza hardware / embodied carbon (M)** — es. GC091 (container
  sempre attivo), GC093 (repliche fisse sovradimensionate).
- **Carbon awareness (I)** — es. GC090 (job pianificati senza riguardo per le
  finestre a bassa intensità di carbonio).

---

## Integrazione in CI

### GitHub Action (consigliata)

Il repository include una **Action composita** (`action.yml`): tre righe di
YAML e il gate è attivo.

```yaml
- uses: actions/checkout@v4
- uses: actions/setup-python@v5
  with: { python-version: "3.11" }
- uses: leofurio/GreenIndex@main
  with:
    path: .
    min-score: "70"
    badge: greenindex-badge.svg        # opzionale
    html-report: greenindex-report.html  # opzionale
```

Input disponibili: `path`, `min-score`, `badge`, `json-report`, `html-report`,
`args` (argomenti extra passati a `greenindex analyze`). Report e badge vengono
scritti **prima** della verifica della soglia, quindi sono disponibili come
artifact anche quando il gate fallisce.

### A mano

```yaml
- run: pip install .
- run: greenindex analyze . --min-score 70
```

Se il GreenIndex scende sotto la soglia, la build fallisce. Il workflow di
questo repository (`.github/workflows/greenindex.yml`) usa la Action su se
stessa come dogfooding.

---

## Architettura

```
greenindex/
├── rules.py        # catalogo delle regole di consumo tecnologico
├── textutils.py    # rilevamento linguaggio, pulizia commenti/stringhe
├── analyzer.py     # scansione del repo + rilevatori (regex, AST, struttura)
├── jsloops.py      # chiamate di rete e query nei cicli JavaScript/TypeScript
├── suppress.py     # soppressioni inline (`greenindex: ignore`)
├── config.py       # configurazione per repository (.greenindex.toml)
├── baseline.py     # baseline delle violazioni ("non peggiorare")
├── scoring.py      # calcolo del KPI GreenIndex e della classe A–G
├── badge.py        # badge SVG con punteggio e classe
├── report.py       # rendering terminale / JSON / HTML
├── cli.py          # interfaccia a riga di comando
└── web/            # dashboard Flask (template + CSS condivisi con l'HTML)
    ├── app.py      # factory dell'app (modalità locale / hosted)
    └── fetch.py    # download sicuro del tarball GitHub (no `git`, anti-SSRF)

action.yml                 # GitHub Action composita (gate CI in 3 righe di YAML)
api/index.py               # entrypoint serverless per Vercel
app.py                     # entrypoint Flask rilevato da Vercel
examples/sample_project/   # progetto di esempio con violazioni volute
tests/                     # suite di test (pytest)
```

## Provalo subito

```bash
greenindex analyze examples/sample_project        # progetto "cattivo" → classe G
greenindex analyze .                               # questo repository → classe A
```

---

## Licenza

MIT © leofurio
