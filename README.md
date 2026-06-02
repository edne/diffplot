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

Un esempio completo è in [`etc/example-manifest.json`](etc/example-manifest.json).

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
