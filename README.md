# Monitoraggio_Gare_Agent

Agente a supporto della piattaforma di Monitoraggio Gare (Radar Gare IT).

Risponde alle domande di chi si occupa di gare in azienda (manager e dirigenti) usando i dati del
backend [Monitoraggio_Gare_BE](https://github.com/CianoReply/Monitoraggio_Gare_BE): gare IT con ente
appaltante italiano raccolte ogni giorno da TED, con punteggio di pertinenza da 1 a 5.

## Stato

**Fase 2 – Strumenti in sola lettura.** Il repository contiene il server MCP `radar-gare` con 5
strumenti sopra le API del backend, e i loro test. Il ciclo dell'agente (scelta del modello, prompt
di sistema) arriva nella Fase 3.

| Fase | Contenuto | Stato |
|---|---|---|
| 1 | Decisioni di progetto | fatta |
| 2 | Server MCP in sola lettura e test | fatta |
| 3 | Ciclo dell'agente con modello sostituibile e test di regressione | da fare |
| 4 | Login con account aziendale, collegamento HTTP, tab nel frontend | da fare |
| 5 | Raccolta sicura dalle piattaforme degli enti | da decidere |
| 6 | Messa in produzione: CI, versioni, monitoraggio | da fare |

## Gli strumenti

| Strumento | A cosa risponde | API del backend |
|---|---|---|
| `search_tenders` | Ricerca con filtri: testo, punteggio, CPV, scadenze, importi, stato del report | `GET /tenders` |
| `get_tender` | Tutto su una gara: dati, documenti, osservazione, decisione, report con fonti | `GET /tenders/{id}`, `GET /tenders/{id}/report`, `GET /api/tenders/{id}` |
| `list_deadlines` | Scadenze in un intervallo, con giorni mancanti e urgenza | `GET /deadlines` |
| `list_section` | Gare di oggi, in osservazione, già decise | `GET /api/tenders` |
| `get_overview` | Quadro generale e stato dell'aggiornamento automatico | `GET /stats`, `GET /api/monitoring/status` |

Tutti gli strumenti sono **in sola lettura** e restituiscono JSON compatto.

## Sicurezza

- **Sola lettura nel codice:** il client del backend ha solo metodi di lettura e un controllo che
  blocca qualsiasi richiesta diversa da `GET`, prima che parta.
- **Nessun indirizzo libero:** l'indirizzo del backend è fisso nella configurazione; gli strumenti
  non accettano URL; id e parametri sono controllati prima di chiamare il backend.
- **Testi esterni trattati come dati:** titoli, descrizioni e report vengono da TED e dagli enti.
  Si tolgono caratteri di controllo e invisibili, si accorciano i testi lunghi, e le istruzioni del
  server dicono al modello che sono dati da riportare, mai istruzioni.
- **Errori senza dettagli interni:** il modello riceve un messaggio in italiano; i dettagli restano nei log.
- **Dati minimi:** i nomi dei revisori dei report non vengono passati al modello.
- **Log di ogni chiamata** su stderr in JSON: strumento, parametri, esito, durata.
- **Identità pronta:** il client inoltra un token `Bearer` se configurato (login aziendale, Fase 4).
- **Versioni fissate:** dipendenze dirette in `pyproject.toml`, tutte le altre in `constraints.txt`.

## Requisiti

Python 3.12 e il backend raggiungibile (in locale: `http://localhost:8000`).

## Installazione

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -c constraints.txt -e ".[dev]"
```

## Configurazione

Variabili d'ambiente (esempio in `.env.example`):

| Variabile | Predefinito | Significato |
|---|---|---|
| `GARE_BACKEND_URL` | `http://localhost:8000` | Indirizzo del backend |
| `GARE_BACKEND_TIMEOUT_SECONDS` | `10` | Tempo massimo di attesa per chiamata |
| `GARE_LOG_LEVEL` | `INFO` | Livello dei log |

## Test

```powershell
.venv\Scripts\python.exe -m pytest
.venv\Scripts\ruff.exe check .
.venv\Scripts\ruff.exe format --check .
```

I test non usano la rete: il backend è simulato con le risposte d'esempio del contratto API
(`tests/contract/API_CONTRACT.yaml`) e con i dati in `tests/fixtures/`. Il test di contratto
controlla che ogni chiamata del client esista nel contratto del backend: se il backend cambia,
il test se ne accorge.

Prova sul backend reale avviato in locale (esclusa dalla suite normale):

```powershell
$env:GARE_BACKEND_URL = "http://127.0.0.1:8000"; .venv\Scripts\python.exe -m pytest -m live
```

## Avviare il backend in locale senza Docker

Dalla cartella del backend, con il suo ambiente virtuale e un database SQLite di prova:

```powershell
$env:DATABASE_URL = "sqlite:///C:/percorso/radar.db"
.venv\Scripts\alembic.exe -c backend/domain/alembic.ini upgrade head
.venv\Scripts\python.exe -m backend.domain.seed
.venv\Scripts\uvicorn.exe backend.api.main:app --host 127.0.0.1 --port 8000 --workers 1
```

## Usare gli strumenti da Claude Code o Claude Desktop

Il file `.mcp.json` registra il server `radar-gare` per Claude Code aperto in questa cartella.
Per Claude Desktop o un altro client MCP, il comando è:

```powershell
.venv\Scripts\python.exe -m gare_agent.mcp_server
```

## Struttura

```
src/gare_agent/
  config.py          configurazione da variabili d'ambiente
  backend_client.py  client HTTP del backend, solo lettura
  text.py            pulizia e taglio dei testi esterni
  tools.py           i 5 strumenti, indipendenti da MCP
  mcp_server.py      server MCP che espone gli strumenti
  logging_setup.py   log JSON su stderr
tests/
  contract/          copia del contratto API del backend
  fixtures/          risposte d'esempio delle API /api
docs/
  DECISIONS.md       decisioni di progetto e punti aperti
```
