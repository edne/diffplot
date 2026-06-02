# diffplot

Genera un **diagramma SVG deterministico** delle *modifiche proposte* a una codebase
Python: quali moduli sono **presenti** vs proposti in **aggiunta / rimozione / modifica**
(da cui *diff*).

È un **tool**, non una skill per LLM: pensato per essere eseguito anche da agenti con
capacità minime. L'agente fornisce solo un piccolo manifest JSON; diffplot fa da sé la
scoperta dei moduli, il layout, il rendering e la validazione — tutto deterministico.

- **Solo standard library** (nessuna dipendenza). Gira ovunque ci sia Python ≥ 3.12.
- **Output byte-identico**: stesso (codebase + manifest) → stesso identico SVG.
- **SVG sempre valido**: il file emesso viene riparsato come XML prima di essere scritto.

![esempio](etc/example.svg)

## Modello

- Il tool **scansiona** una directory radice e scopre i moduli `.py` esistenti
  (ignora `__pycache__` e le voci nascoste). Tutto ciò che è scoperto e non citato
  nel manifest è **`present`**.
- Un **container** per ogni directory di primo livello; i moduli in sottopackage
  appaiono come card con il nome relativo (es. `sub/io.py`). I moduli nella radice
  vanno nel container `(root)`.
- Un package di primo livello interamente nuovo (tutte le sue card `add`, directory
  non ancora esistente) viene disegnato come container verde tratteggiato.

## Uso

```bash
# 1. Vedi cosa esiste (per scrivere il manifest)
diffplot scan src

# 1b. Vedi i simboli di un modulo (per i selettori path::Simbolo)
diffplot symbols src pkg/mod.py

# 2. Valida un manifest contro la codebase
diffplot validate src --manifest changes.json

# 3. Rendi il diagramma
diffplot render src --manifest changes.json --out diff.svg
```

Senza install, da un checkout:

```bash
PYTHONPATH=src python3 -m diffplot.cli render src --manifest changes.json --out diff.svg
# oppure
python3 main.py render src --manifest changes.json --out diff.svg
```

Il manifest può arrivare da stdin con `--manifest -`; l'SVG va su stdout se ometti `--out`.

## Formato del manifest

```json
{
  "title": "opzionale",
  "subtitle": "opzionale (default: conteggio +N/~N/−N)",
  "changes": [
    {"path": "pkg/mod.py", "status": "add|remove|modify", "note": "una riga opzionale"}
  ]
}
```

- `path` è relativo alla radice e deve puntare a un modulo `.py`.
- I moduli non elencati sono automaticamente `present`; elencare `present` è ridondante
  (genera un warning).
- Regole di validazione: `modify`/`remove` richiedono che il file **esista**; `add`
  richiede che **non** esista; niente path assoluti o con `..`; niente duplicati.
  Vengono raccolti **tutti** gli errori in un colpo solo.

### Livello simboli (classi / funzioni / metodi)

Un `path` può puntare a un **simbolo** dentro un modulo con il selettore `::`:

```json
{"path": "pkg/api.py::Client.run", "status": "modify", "note": "retry"}
{"path": "pkg/api.py::legacy",     "status": "remove"}
{"path": "pkg/api.py::parse()",    "status": "add"}
```

- diffplot fa il **parse AST** del modulo. Solo i moduli con almeno una modifica di
  simbolo vengono **espansi**; gli altri restano card compatte.
- Di default la card espansa mostra **solo i simboli cambiati** (add/remove/modify) —
  sui moduli grandi elencarli tutti è rumoroso — più l'header della classe a cui
  appartiene un metodo cambiato (così il rientro resta leggibile). Con `--all-symbols`
  vengono mostrati anche tutti i fratelli `present` come contesto.
- Granularità: funzioni e classi top-level, più i metodi (nome qualificato `Classe.metodo`).
- Resa per **kind**: le classi sono righe-header, i loro metodi sono rientrati sotto
  (nome corto, senza prefisso `Classe.`), le funzioni top-level restano a sinistra.
- Ogni funzione/metodo mostra la **firma** estratta dall'AST: i parametri sono indicati
  per **tipo** (i nomi e i default sono omessi, i qualificatori di modulo rimossi —
  `model.Symbol`→`Symbol`, `self`/`cls` tolti dai metodi) più il tipo di ritorno. Le firme
  lunghe **vanno a capo** (niente troncamento) e la card cresce in altezza. Visibile anche
  via `diffplot symbols`.
- Le classi mostrano le **basi inline** (ereditarietà): `ManifestError(Exception)`
  (qualificatori rimossi, `object` implicito omesso).
- **Visibilità API**: i simboli **interni** hanno il nome attenuato (grigio); il
  "pubblico" è definito da `__all__` se presente, altrimenti dalla convenzione underscore
  (i dunder come `__init__` contano come pubblici). Il glyph di stato resta colorato.
- Un modulo con voci-simbolo diventa automaticamente `modify` (o `add` se il file non
  esiste ancora — in tal caso i simboli vanno dichiarati tutti come `add`, col marcatore
  `()` per distinguere funzioni da classi).
- Validazione: `add` di un simbolo richiede che **non** esista; `modify`/`remove` che
  esista; niente conflitto fra una voce modulo-livello `add`/`remove` e voci-simbolo sullo
  stesso file; i moduli non parsabili (`SyntaxError`) sono un errore.

Usa `diffplot symbols ROOT PATH` per elencare i simboli indirizzabili di un modulo.

Un esempio completo (moduli + simboli) è in
[`etc/example-manifest.json`](etc/example-manifest.json).

### Grafo import e blast-radius

diffplot fa il parse AST di **tutti** i moduli e ricostruisce il grafo di import
**interno** (stdlib e terze parti scartate). Dato l'insieme dei moduli cambiati
(`modify`/`remove`), evidenzia chi ne risente:

- I moduli **impattati** ricevono il tag `↯` — intenso per gli importatori diretti
  (1-hop), tenue per quelli a catena (transitivi).
- Una **freccia** collega ogni importatore diretto al modulo cambiato; la freccia verso
  un modulo `remove` è rosa (import *dangling*).
- Un modulo rimosso ma ancora importato da uno che sopravvive genera un **warning**
  (non blocca il render).

Quando l'impatto è attivo, dentro ogni package i moduli sono ordinati per **dipendenza
di import** (i moduli importati stanno più in alto, chi li importa più in basso), così le
frecce — disegnate come curve di Bézier — tendono a fluire nella stessa direzione. Con
`--no-impact` l'ordine torna alfabetico.

Sui moduli **cambiati e impattati** compaiono anche le **metriche**:
- **fan-in/fan-out** in basso a destra della card (`↓N ↑M`): proprietà di accoppiamento del
  modulo (↓ = quanti moduli lo importano, ↑ = quanti ne importa).
- **dimensione (LOC)** alla granularità del cambiamento: il **totale del modulo** in basso
  a sinistra sulle card non espanse; la **taglia del singolo simbolo** (numerino a destra
  della riga) sulle card espanse. Il numero dei **simboli più grandi** è in grassetto, così
  i cambiamenti corposi saltano all'occhio.

Le metriche derivano dal grafo, quindi seguono `--no-impact`.

L'analisi è automatica quando c'è un manifest; usa `--no-impact` per il diff "piatto".
Per ispezionare il grafo a parte:

```bash
diffplot imports src                      # grafo delle dipendenze (JSON)
diffplot imports src --manifest changes.json   # + moduli impattati (con livello) e dangling
```

Limiti dichiarati: import dinamici (`importlib`) invisibili; `import *` risolto al modulo;
import dentro funzioni/`TYPE_CHECKING` inclusi.

## Stati e palette (light theme)

| Stato | Glyph | Colore (fill / stroke) |
|---|---|---|
| present | ✓ | `#cffafe` / `#0891b2` (cyan) |
| add | + | `#d1fae5` / `#059669` (verde) |
| modify | ~ | `#fffbeb` / `#d97706` (amber, tratteggiato) |
| remove | − | `#fef2f2` / `#e11d48` (rosa, tratteggiato) |

## Exit code

`0` ok · `1` uso / radice non valida · `2` errore di validazione manifest · `3`
auto-validazione dell'SVG fallita · `4` errore di I/O.

## Test

```bash
python3 -m unittest discover -s tests
```
