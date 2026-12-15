# Radar Gare IT in locale, da zero

Guida per far girare backend, agente e frontend su un PC Windows con PowerShell, partendo da un
computer senza niente installato. Tempo: circa un'ora, quasi tutta di download.

## In un comando

Con i tre repository nella stessa cartella (punto 2), dalla cartella dell'agente:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\avvia-demo.ps1
```

Lo script installa quello che manca (Python 3.12, Node.js, Ollama), imposta Ollama per la scheda
video, scarica i modelli, prepara backend, agente e frontend, raccoglie da TED le gare degli ultimi 3
giorni, apre i tre servizi in tre finestre e il browser sul tab Assistente. Opzioni: `-Model` per un
altro modello, `-Days` per i giorni da raccogliere, `-SkipIngestion` per non rifare la raccolta. I
punti seguenti sono gli stessi passi fatti a mano.

## 1. Programmi

```powershell
winget install --id Git.Git -e
winget install --id Python.Python.3.12 -e
winget install --id OpenJS.NodeJS.LTS -e
winget install --id Ollama.Ollama -e
```

Chiudere e riaprire PowerShell, poi le impostazioni di Ollama per la memoria (una volta sola, poi
chiudere Ollama dall'icona nella barra delle applicazioni e riaprirlo):

```powershell
setx OLLAMA_FLASH_ATTENTION 1
setx OLLAMA_KV_CACHE_TYPE q8_0
setx OLLAMA_NUM_PARALLEL 1
```

## 2. I tre repository

```powershell
mkdir $HOME\radar; cd $HOME\radar
git clone https://github.com/CianoReply/Monitoraggio_Gare_BE.git
git clone https://github.com/CianoReply/Monitoraggio_Gare_Agent.git
git clone https://github.com/CianoReply/Monitoraggio_Gare_FE.git
git -C Monitoraggio_Gare_BE switch develop
git -C Monitoraggio_Gare_Agent switch feat/agent-http-stream
git -C Monitoraggio_Gare_FE switch feat/tab-assistente
```

## 3. Backend con dati reali da TED

Nella prima finestra di PowerShell:

```powershell
cd $HOME\radar\Monitoraggio_Gare_BE
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
ollama pull qwen3-embedding:0.6b
$env:DATABASE_URL = "sqlite:///$($HOME -replace '\\','/')/radar/radar.db"
$env:EMBEDDING_URL = "http://localhost:11434/v1"
.venv\Scripts\alembic.exe -c backend/domain/alembic.ini upgrade head
.venv\Scripts\python.exe -m backend.ingestion.pipeline --date (Get-Date).AddDays(-1).ToString("yyyy-MM-dd")
.venv\Scripts\python.exe -m backend.ingestion.embeddings
.venv\Scripts\uvicorn.exe backend.api.main:app --host 127.0.0.1 --port 8000 --workers 1
```

La raccolta scarica da TED le gare IT con ente italiano del giorno indicato; per avere più gare si
ripete la riga `backend.ingestion.pipeline` con altre date prima di avviare l'API. Con
`.venv\Scripts\python.exe -m backend.domain.seed` si aggiungono invece 20 gare **fittizie**, utili per
le prove ma da non mostrare come dati reali.

## 4. Agente

Nella seconda finestra:

```powershell
cd $HOME\radar\Monitoraggio_Gare_Agent
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -c constraints.txt -e ".[dev]"
.venv\Scripts\python.exe -m pytest -q
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\avvia-assistente.ps1
```

Lo script scarica il modello se manca (`qwen3.5:4b`, circa 3,4 GB), imposta contesto, ragionamento
spento e permanenza in memoria e avvia il servizio su `http://127.0.0.1:8100`. La scelta del modello
è spiegata in [MODELLI_LOCALI.md](MODELLI_LOCALI.md). Prima di una demo conviene il controllo veloce
della qualità, in un'altra finestra:

```powershell
cd $HOME\radar\Monitoraggio_Gare_Agent
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\confronta-modelli.ps1 -Models "qwen3.5:4b", "hf.co/unsloth/Qwen3.5-9B-GGUF:UD-Q4_K_XL" -Limit 10
```

## 5. Frontend

Nella terza finestra:

```powershell
cd $HOME\radar\Monitoraggio_Gare_FE
npm install
$env:VITE_USE_MOCKS = "false"
$env:VITE_API_BASE_URL = "http://localhost:8000/api"
npm run dev
```

Aprire `http://localhost:5173/assistente`. Sotto il titolo la pastiglia diventa verde quando il
modello è pronto; durante una domanda il pannello a destra mostra i passi e la velocità del modello.

## Prima di registrare

- portatile collegato alla corrente e modalità di risparmio energia su "Prestazioni migliori";
- altri programmi pesanti chiusi;
- una domanda di prova appena avviato tutto, poi `ollama ps`: la colonna PROCESSOR deve indicare la
  GPU (vedi [MODELLI_LOCALI.md](MODELLI_LOCALI.md));
- domande sulle gare: per un saluto l'agente fa un passaggio di verifica in più e risponde più lento.
