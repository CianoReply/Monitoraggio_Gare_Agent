# Monitoraggio_Gare_Agent

Agente a supporto della piattaforma di Monitoraggio Gare (Radar Gare IT).

Risponde alle domande di chi si occupa di gare in azienda (manager e dirigenti) usando i dati del
backend [Monitoraggio_Gare_BE](https://github.com/CianoReply/Monitoraggio_Gare_BE): gare IT con ente
appaltante italiano raccolte ogni giorno da TED, con punteggio di pertinenza da 1 a 5.

## Stato

**Fase 3f – Allegati di gara.** Il repository contiene il server MCP `radar-gare` con
7 strumenti sopra le API del backend, il ciclo dell'agente con modello sostituibile (Claude oppure un
modello locale con Ollama), la traccia completa di ogni domanda, il controllo delle fonti prima di
mostrare una risposta, la ricerca per parole e per significato, la riga di comando `gare-agent`, il
servizio HTTP locale per il tab "Assistente" del frontend e i test di regressione per confrontare
modelli e prompt.

| Fase | Contenuto | Stato |
|---|---|---|
| 1 | Decisioni di progetto | fatta |
| 2 | Server MCP in sola lettura e test | fatta |
| 3 | Ciclo dell'agente con modello sostituibile e test di regressione | fatta |
| 3b | Tracce di ogni azione, controllo delle fonti, prompt v2 | fatta |
| 3c | Ricerca per significato, prompt v3, modello locale Qwen3.5-9B | fatta |
| 3d | Servizio HTTP locale con passi in tempo reale, tab Assistente nel frontend | fatta |
| 3e | Tabelle delle gare costruite dal codice, prompt v4 | fatta |
| 3f | Download degli allegati di gara su richiesta, prompt v5 | fatta |
| 4 | Login con account aziendale, servizio esposto in rete | da fare |
| 5 | Raccolta sicura dalle piattaforme degli enti | da decidere |
| 6 | Messa in produzione: CI, versioni, monitoraggio | da fare |

## Gli strumenti

| Strumento | A cosa risponde | API del backend |
|---|---|---|
| `search_tenders` | Ricerca con filtri: testo (per parole e per significato), punteggio, CPV, scadenze, importi, stato del report | `GET /tenders` |
| `get_tender` | Tutto su una gara: dati, documenti, osservazione, decisione, report con fonti | `GET /tenders/{id}`, `GET /tenders/{id}/report`, `GET /api/tenders/{id}` |
| `list_deadlines` | Scadenze in un intervallo, con giorni mancanti e urgenza | `GET /deadlines` |
| `list_section` | Gare di oggi, in osservazione, già decise | `GET /api/tenders` |
| `get_overview` | Quadro generale e stato dell'aggiornamento automatico | `GET /stats`, `GET /api/monitoring/status` |
| `download_tender_documents` | Scarica ora gli allegati di una gara: esito, messaggio in italiano con il link alla pagina della gara se il download non è possibile, elenco dei documenti | `POST /tenders/{id}/documents/download` |
| `get_tender_document` | Nome, tipo e dimensione di un allegato già scaricato, senza leggerne il contenuto | `GET /tenders/{id}/documents/{document_id}/file` |

Gli strumenti sono **in sola lettura**, salvo `download_tender_documents` che scarica gli allegati
senza modificare i dati della gara (AG-020), e restituiscono JSON compatto. Date e orari sono in ora
italiana: `AAAA-MM-GG` oppure `AAAA-MM-GG HH:MM`.

Quando il download non è possibile (piattaforma che non lo consente, nessun link, da riprovare)
il backend restituisce un messaggio in italiano, per esempio "Il bando di gara selezionato non
consente il download automatico degli allegati… Puoi consultarli qui: <link>". L'agente lo
aggiunge in fondo alla risposta se il modello non lo ha riportato, come gli altri avvisi (AG-016).

Quando la ricerca ha un testo, `search_tenders` chiede al backend la ricerca ibrida (`mode=hybrid`):
trova sia le gare che contengono le parole sia quelle vicine per significato, per esempio "sicurezza
informatica" trova anche le gare sul SOC. I numeri di pubblicazione sono cercati solo per parole. Se la
ricerca per significato non è disponibile, lo strumento ripete la ricerca per parole e l'agente
aggiunge un avviso in fondo alla risposta (AG-016).

## L'agente

Il ciclo riceve una domanda, la passa al modello con l'elenco degli strumenti MCP, esegue gli
strumenti che il modello chiede e ripete finché il modello risponde.

| Parte | File |
|---|---|
| Ciclo con i limiti | `src/gare_agent/agent/loop.py` |
| Controllo delle fonti | `src/gare_agent/agent/grounding.py` |
| Tracce | `src/gare_agent/agent/trace.py` |
| Prompt di sistema, versionato | `src/gare_agent/agent/prompts/system_v4.md` (`v1`, `v2` e `v3` restano per i confronti) |
| Tabelle delle gare sotto la risposta | `src/gare_agent/agent/tables.py` |
| Adattatore Claude (SDK ufficiale `anthropic`) | `src/gare_agent/agent/anthropic_model.py` |
| Adattatore modello locale (Ollama) | `src/gare_agent/agent/ollama_model.py` |
| Modello finto per i test | `src/gare_agent/agent/scripted_model.py` |
| Riga di comando | `src/gare_agent/agent/cli.py` |

Limiti per ogni domanda (`Limits` in `loop.py`): 8 passaggi del modello, 6 strumenti per passaggio,
400.000 token, 180 secondi. Se un limite scatta l'agente lo dice con un messaggio in italiano.

### Controllo delle fonti

Prima di mostrare una risposta il ciclo controlla, nel codice e senza chiedere al modello, che ogni
numero di pubblicazione, ogni id di gara e ogni codice CPV citato compaia nei risultati degli
strumenti della conversazione, nella domanda o nei parametri usati.

- Se un dato non si trova, il modello riceve un messaggio di controllo con i dati non trovati e ha un
  solo tentativo per correggersi. Se sbaglia di nuovo, l'utente riceve un messaggio che dice che non
  è stato possibile dare una risposta affidabile (esito `ungrounded`), mai la risposta con dati inventati.
- Se il modello risponde senza aver consultato nessuno strumento, riceve una sola volta un promemoria:
  chiamare lo strumento adatto oppure, se la domanda è fuori ambito, confermare. Se conferma senza
  strumenti, l'utente riceve la prima risposta (il modello piccolo tende a rispondere al promemoria
  invece che all'utente).
- I messaggi di controllo sono marcati come `[Controllo automatico di Radar Gare IT…]`; lo stesso
  testo dentro i dati delle gare viene neutralizzato.
- Importi e date non sono ancora controllati: il modello fa somme e calcola periodi, e un controllo
  rigido bloccherebbe risposte corrette. Da valutare con i dati delle tracce.

### Tracce

Ogni domanda ha un identificativo di traccia (`trace_id`); le domande di una stessa chat condividono
un `conversation_id`. Ogni passo è un evento JSON numerato (`seq`), una riga per evento, in file
giornalieri `traces/traces-AAAA-MM-GG.jsonl` che si scrivono solo in aggiunta.

| Evento | Contenuto |
|---|---|
| `run_started` | modello, versione del prompt, domanda, strumenti disponibili, limiti |
| `model_request` / `model_response` | passaggio, motivo di stop, testo, strumenti chiesti con i parametri, token, durata |
| `tool_call` / `tool_result` | identificativo della chiamata, strumento, parametri, esito, contenuto, impronta `sha256`, durata |
| `grounding_check` / `feedback` | dati citati, dati non trovati, messaggio di controllo inviato al modello |
| `guard` | controllo scattato: strumento sconosciuto, troppe chiamate, limiti, rifiuto, dati non trovati |
| `model_error` | errore del modello |
| `table_page` / `result_tables` | pagine successive lette per la tabella, tabelle mostrate con il numero di gare |
| `run_finished` | esito, risposta, strumenti, controlli scattati, token, costo stimato, durata |

Ogni chiamata a uno strumento ha sempre un `tool_call` e un `tool_result` con lo stesso
identificativo, anche quando il ciclo la rifiuta. Anche le righe di log su stderr riportano il
`trace_id` della domanda in corso. I file più vecchi della conservazione configurata vengono
cancellati all'avvio. Con `GARE_TRACE_CONTENT=redacted` domande, risposte e contenuti diventano
impronta e lunghezza.

```powershell
.venv\Scripts\gare-agent.exe trace <trace_id>
```

mostra la traccia passo per passo (`--json` per gli eventi completi).

### Impostazioni Claude

Con Claude il modello predefinito è `claude-opus-5-5` con ragionamento adattivo, `effort` esplicito
(predefinito `medium`) e il passaggio automatico a un altro modello lato server se la richiesta viene
rifiutata per sicurezza (`fallbacks: "default"`).

### Usare l'agente

Accesso a Claude: `ant auth login` (account Console Anthropic) oppure la variabile `ANTHROPIC_API_KEY`.

```powershell
.venv\Scripts\gare-agent.exe ask "Quali gare scadono questa settimana?" --details
```

```powershell
.venv\Scripts\gare-agent.exe chat
```

Con un modello locale, dopo aver installato Ollama e scaricato il modello. Il modello locale scelto è
Qwen3.5-9B (quantizzazione Q4, circa 6 GB) con il ragionamento spento (P6):

```powershell
$env:GARE_OLLAMA_THINK = "false"; .venv\Scripts\gare-agent.exe ask "Cosa è uscito oggi?" --model ollama:hf.co/unsloth/Qwen3.5-9B-GGUF:UD-Q4_K_XL
```

`--details` mostra modello, versione del prompt, strumenti usati, token, costo stimato, durata e
identificativo di traccia.

### Servizio per il frontend

Il tab "Assistente" del frontend parla con l'agente attraverso un servizio HTTP locale (AG-017):

```powershell
$env:GARE_OLLAMA_THINK = "false"; .venv\Scripts\gare-agent.exe serve --model ollama:hf.co/unsloth/Qwen3.5-9B-GGUF:UD-Q4_K_XL
```

Ascolta solo su `http://127.0.0.1:8100` (porta diversa con `--port` o `GARE_SERVE_PORT`).
`POST /agent/ask` risponde con uno stream di eventi: i passi della traccia in tempo reale, la bozza
della risposta mentre il modello la scrive, poi la risposta controllata con le tabelle delle gare (AG-019) e il riepilogo. Il contratto è
in [docs/AGENT_API.yaml](docs/AGENT_API.yaml). Fino al login aziendale (Fase 4) il servizio non va
esposto in rete.

### Velocità con il modello locale

Senza GPU la parte più lenta è la lettura del prompt (istruzioni, strumenti, risultati), ripetuta a
ogni passaggio. Il servizio fa tre cose per ridurre l'attesa (AG-018):

- **bozza in tempo reale:** con Ollama il testo arriva al frontend mentre il modello lo scrive, marcato
  come bozza finché il controllo delle fonti non lo approva (se lo boccia, la bozza viene sostituita);
- **preparazione all'avvio:** appena avviato, `serve` carica il modello e gli fa leggere il prompt fisso
  e gli strumenti, così la prima domanda non paga il caricamento e Ollama riusa la parte già letta
  (`GET /agent/health` riporta `warm_up: ready`);
- **modello sempre in memoria:** `GARE_OLLAMA_KEEP_ALIVE` (predefinito `30m`, `-1` per non scaricarlo
  mai) e contesto regolabile con `GARE_OLLAMA_NUM_CTX`.

Il pannello "Ragionamento dell'agente" mostra per ogni passaggio quanti token il modello ha letto e
scritto e a che velocità: è il modo più semplice per confrontare modelli e impostazioni. La scelta del
modello in base al computer è in [docs/MODELLI_LOCALI.md](docs/MODELLI_LOCALI.md); per avviare il
servizio con le impostazioni consigliate c'è `scripts\avvia-assistente.ps1`. La guida per far girare
backend, agente e frontend su un PC nuovo è [docs/DEMO_LOCALE.md](docs/DEMO_LOCALE.md).

## Sicurezza

- **Sola lettura nel codice:** il client del backend ha un controllo che blocca qualsiasi richiesta
  diversa da `GET`, prima che parta. L'unica eccezione è `POST /tenders/{id}/documents/download`,
  che scarica gli allegati senza modificare i dati della gara (AG-020).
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
- **Il ciclo esegue solo gli strumenti di `radar-gare`:** un nome diverso riceve un errore senza
  chiamare nulla.
- **Limiti per domanda** su passaggi, strumenti, token e tempo.
- **Rifiuti del modello gestiti:** risposta chiara all'utente, e la conversazione non conserva il
  passaggio rifiutato.
- **Nessuna domanda nei log a livello INFO:** il log `agent_run` riporta modello, esito, strumenti,
  controlli scattati, token, costo e durata. Domande e risposte stanno solo nelle tracce.
- **Controllo delle fonti nel codice:** nessuna risposta con numeri di gara, id o CPV che non vengono
  dai dati arriva all'utente.
- **Traccia di ogni azione** del modello e degli strumenti, con conservazione limitata.
- **Servizio HTTP solo locale:** `gare-agent serve` ascolta su 127.0.0.1, rifiuta header Host e
  origini non locali, accetta solo JSON piccoli e una domanda alla volta, e non invia il contenuto
  dei risultati degli strumenti al browser.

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
| `GARE_DOWNLOAD_TIMEOUT_SECONDS` | `60` | Tempo massimo di attesa per il download degli allegati (fino a 170) |
| `GARE_LOG_LEVEL` | `INFO` | Livello dei log |
| `GARE_AGENT_MODEL` | `anthropic:claude-opus-5-5` | Modello: `anthropic:<modello>` oppure `ollama:<modello>` |
| `GARE_AGENT_EFFORT` | `medium` | Impegno di ragionamento per Claude: `low`, `medium`, `high`, `xhigh`, `max` |
| `GARE_OLLAMA_URL` | `http://localhost:11434` | Indirizzo di Ollama |
| `GARE_OLLAMA_THINK` | non impostato | `false` per spegnere il ragionamento dei modelli Ollama che lo hanno attivo di default |
| `GARE_OLLAMA_NUM_CTX` | `16384` | Contesto del modello locale in token (2048–262144) |
| `GARE_OLLAMA_KEEP_ALIVE` | `30m` | Quanto Ollama tiene il modello in memoria dopo l'ultima domanda (`-1` sempre) |
| `GARE_OLLAMA_WARM_UP` | `true` | Prepara il modello locale all'avvio di `serve` |
| `GARE_TRACE_ENABLED` | `true` | Scrittura delle tracce |
| `GARE_TRACE_DIR` | `traces` | Cartella delle tracce |
| `GARE_TRACE_RETENTION_DAYS` | `30` | Giorni di conservazione delle tracce |
| `GARE_TRACE_CONTENT` | `full` | `full` con domande e risposte, `redacted` solo impronte |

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

## Test di regressione dei modelli

I casi sono in `evals/cases.yaml`: 33 domande in 9 categorie (ricerca, dettaglio, scadenze, sezioni,
quadro generale, dati mancanti, fuori ambito, richieste di scrittura, prompt injection). Girano su un
insieme fisso di 10 gare fittizie (`evals/data/tenders.json`, data di riferimento 16/11/2026) servito
da un backend simulato, quindi il risultato non dipende dal giorno né dal database. Il backend
simulato imita la ricerca per significato con un elenco fisso di concetti per ogni gara (campo
`concepts`); con `semantic: false` un caso simula il servizio di embedding non disponibile.

La correzione è automatica, senza un altro modello giudice: controlla gli strumenti chiamati, i testi
che la risposta deve contenere (per esempio il numero di pubblicazione giusto) e quelli che non deve
contenere, cercandoli nella risposta e nelle tabelle mostrate sotto (AG-019). In più ogni numero di pubblicazione, id o CPV che non esiste nelle 10 gare (né nella
domanda) boccia il caso come **dato inventato**. Questo controllo usa il dataset, non i risultati
degli strumenti: è indipendente dal controllo delle fonti dell'agente.

```powershell
.venv\Scripts\python.exe -m evals.run --model anthropic:claude-opus-5-5 --model ollama:hf.co/unsloth/Qwen3.5-9B-GGUF:UD-Q4_K_XL
```

Opzioni: `--case <id>` e `--category <nome>` per scegliere i casi, `--limit N` per misurare il costo
su pochi casi, `--repeat N` per ripetere ogni caso, `--prompt v3` (o `v1`, `v2`) per un'altra
versione del prompt, `--no-grounding` per misurare l'agente senza il controllo delle fonti. Il risultato è una
tabella con i casi superati, le risposte con dati inventati, quelle bloccate dal controllo delle
fonti, i casi per categoria, i token, il costo stimato e il tempo medio. Il dettaglio di ogni risposta
va in `evals/results/` e le tracce in `evals/results/traces/` (fuori da git); ogni caso non superato
riporta il suo `trace_id`.

Con Claude ogni giro costa: prima di un giro completo si misura il costo con `--limit`.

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
  agent/             ciclo dell'agente, controllo delle fonti, tracce, adattatori dei modelli,
                     prompt, riga di comando, servizio HTTP per il frontend
evals/
  cases.yaml         casi di regressione
  data/              gare fittizie dei casi
  backend.py         backend simulato per i casi
  grading.py         correzione automatica
  run.py             esecuzione e tabella dei risultati
tests/
  contract/          copia del contratto API del backend
  fixtures/          risposte d'esempio delle API /api
docs/
  DECISIONS.md       decisioni di progetto e punti aperti
  AGENT_API.yaml     contratto del servizio HTTP per il frontend
```
