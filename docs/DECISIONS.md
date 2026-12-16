# Decisioni di progetto

Formato: contesto, decisione, motivazione, conseguenze. Numerazione progressiva, mai riusata.

| N. | Titolo | Stato |
|---|---|---|
| AG-001 | L'agente vive fuori dal backend | Accettata |
| AG-002 | Prima versione in sola lettura | Accettata |
| AG-003 | Strumenti esposti con un server MCP | Accettata |
| AG-004 | Agente indipendente dal modello | Accettata |
| AG-005 | Contratto pubblico prima, API `/api` solo dove servono | Accettata |
| AG-006 | Risposte compatte in testo JSON | Accettata |
| AG-007 | Versioni delle dipendenze fissate | Accettata |
| AG-008 | Ciclo dell'agente scritto da noi | Accettata |
| AG-009 | Impostazioni dei modelli Claude | Accettata |
| AG-010 | Prompt di sistema versionato | Accettata |
| AG-011 | Limiti per ogni domanda | Accettata |
| AG-012 | Test di regressione su dati fissi con correzione automatica | Accettata |
| AG-013 | Date e orari in ora italiana | Accettata |
| AG-020 | Download degli allegati di gara, unica eccezione alla sola lettura | Accettata |

## AG-001 – L'agente vive fuori dal backend
- **Contesto:** il backend ha deciso di non contenere agenti LLM (ADR-002 del backend) per restare deterministico e testabile. Ora serve un agente da portare in produzione.
- **Decisione:** l'agente è un progetto separato che usa il backend come qualsiasi altro client delle sue API, come il frontend.
- **Motivazione:** il backend resta invariato e verificabile; l'agente si aggiorna senza toccarlo.
- **Conseguenze:** ogni dato passa dalle API del backend; un cambiamento delle API va seguito dal test di contratto.

## AG-002 – Prima versione in sola lettura
- **Contesto:** l'API del backend non ha ancora autenticazione (ADR-015 del backend) e chi decide o revisiona è un testo libero; i testi delle gare vengono da fonti esterne.
- **Decisione:** l'agente legge soltanto. Il client del backend ha solo metodi di lettura e blocca ogni richiesta diversa da `GET`.
- **Motivazione:** un testo manipolato non può far scrivere nulla; l'etichetta "revisionato da" resta legata a una persona reale.
- **Conseguenze:** osservazione, decisioni e revisione dei report restano nel frontend. Eventuali scritture future richiedono login aziendale e conferma della persona.

## AG-003 – Strumenti esposti con un server MCP
- **Contesto:** l'agente va usato sia in un tab del frontend sia in un ecosistema di altri agenti.
- **Decisione:** gli strumenti sono un server MCP (`radar-gare`), separato dal ciclo dell'agente.
- **Motivazione:** MCP è lo standard per collegare strumenti a modelli e agenti; il server si testa da solo e si riusa in Claude Code, Claude Desktop e in altri agenti.
- **Conseguenze:** in questa fase solo collegamento locale (stdio); il collegamento HTTP arriva con il login aziendale.

## AG-004 – Agente indipendente dal modello
- **Contesto:** il budget non è ancora noto; si vuole poter usare anche un modello open source locale e cambiare modello in sicurezza.
- **Decisione:** gli strumenti (`tools.py`) non dipendono da MCP né da un modello. Il ciclo dell'agente (Fase 3) userà un adattatore per ogni fornitore di modelli e test di regressione comuni.
- **Motivazione:** cambiare modello significa cambiare un adattatore e rieseguire gli stessi test.
- **Conseguenze:** l'SDK degli agenti di Claude non si usa per il ciclo, perché funziona solo con i modelli Claude.

## AG-005 – Contratto pubblico prima, API `/api` solo dove servono
- **Contesto:** il backend ha due insiemi di API: il contratto pubblico (`docs/API_CONTRACT.yaml`, stabile e verificato) e `/api`, fatto per il frontend (ADR-016 del backend).
- **Decisione:** gli strumenti usano il contratto pubblico; `/api` solo per gare di oggi, osservazione, decisioni e stato del monitoraggio, che esistono solo lì.
- **Motivazione:** il contratto pubblico cambia solo con l'accordo di tutto il team.
- **Conseguenze:** `/api` non ha un contratto scritto: il test di contratto ne elenca a mano percorsi e parametri.

## AG-006 – Risposte compatte in testo JSON
- **Contesto:** ogni carattere restituito da uno strumento costa e occupa il contesto del modello.
- **Decisione:** gli strumenti restituiscono JSON compatto come testo, senza la copia strutturata; testi lunghi accorciati; massimo 20 gare per pagina e 50 per sezione.
- **Motivazione:** meno costi e meno spazio per testi manipolati.
- **Conseguenze:** i client ricevono lo schema dei parametri ma non quello delle risposte.

## AG-007 – Versioni delle dipendenze fissate
- **Contesto:** nella revisione T4.3 del backend le versioni non fissate erano un limite aperto.
- **Decisione:** versioni esatte in `pyproject.toml` per le dipendenze dirette e in `constraints.txt` per tutte le altre.
- **Motivazione:** installazioni ripetibili; un aggiornamento è una modifica esplicita, verificata dai test.
- **Conseguenze:** aggiornare una dipendenza significa cambiare i due file e rieseguire i test.

## AG-008 – Ciclo dell'agente scritto da noi
- **Contesto:** servono un modello locale come alternativa e la possibilità di cambiare fornitore. Le soluzioni pronte di Anthropic (Managed Agents, che ospita ciclo e ambiente sui server di Anthropic, e il Tool Runner dell'SDK) funzionano solo con i modelli Claude.
- **Decisione:** un ciclo piccolo nostro (`agent/loop.py`) che parla con il modello tramite un adattatore per fornitore (`ModelAdapter`) e con gli strumenti tramite il server MCP `radar-gare`, collegato nello stesso processo.
- **Motivazione:** lo stesso ciclo, gli stessi strumenti e gli stessi test valgono per ogni modello; il ciclo controlla quali strumenti si eseguono e con quali limiti.
- **Conseguenze:** aggiungere un fornitore significa scrivere un adattatore e i suoi test. Se in futuro si sceglie solo Claude, Managed Agents resta un'alternativa da valutare.

## AG-009 – Impostazioni dei modelli Claude
- **Contesto:** i modelli Claude attuali hanno parametri diversi dai precedenti (ragionamento adattivo, `effort`, rifiuti per sicurezza con passaggio a un altro modello).
- **Decisione:** modello predefinito `claude-opus-5-5`; `thinking` adattivo; `effort` sempre esplicito (predefinito `medium`); `tool_choice` automatico; cache del prompt attiva; `fallbacks: "default"` (beta `server-side-fallback-2026-07-01`); `stop_reason: "refusal"` gestito come esito a sé.
- **Motivazione:** sono le impostazioni consigliate da Anthropic per questi modelli; il passaggio automatico evita risposte vuote quando una richiesta legittima viene rifiutata.
- **Conseguenze:** la scelta finale tra Opus, Sonnet e Haiku dipende dal budget (P2) e dalla tabella dei test di regressione.

## AG-010 – Prompt di sistema versionato
- **Contesto:** il comportamento dell'agente dipende dal prompt quanto dal modello.
- **Decisione:** il prompt è un file (`agent/prompts/system_v1.md`, `system_v2.md`, …); ogni modifica crea una nuova versione, registrata nei log, nelle tracce e nei risultati dei test di regressione. Il v2 aggiunge una procedura passo per passo, la differenza tra id e numero di pubblicazione e un calendario calcolato dal codice (oggi, domani, settimana, mese). Il v3, ora predefinito, nasce dalle tracce dei test di regressione: numero di pubblicazione anche nelle tabelle, "prossima scadenza" cercata nei 30 giorni, "(da verificare)" accanto ai dati estratti con IA, rifiuto esplicito delle richieste di modifica e strumento esatto per le gare scartate.
- **Motivazione:** si può confrontare una versione con l'altra e tornare indietro.
- **Conseguenze:** prima di adottare una nuova versione si rieseguono i test di regressione sui modelli in uso.

## AG-011 – Limiti per ogni domanda
- **Contesto:** un modello può entrare in un giro di chiamate senza fine o leggere troppi dati, con costi e tempi imprevisti.
- **Decisione:** per ogni domanda al massimo 8 passaggi del modello, 6 strumenti per passaggio, 400.000 token e 180 secondi; superato un limite l'agente si ferma e lo dice.
- **Motivazione:** costi e tempi prevedibili anche con modelli diversi.
- **Conseguenze:** i valori sono da rivedere con i dati reali di utilizzo.

## AG-012 – Test di regressione su dati fissi con correzione automatica
- **Contesto:** per cambiare modello o prompt in sicurezza serve una misura ripetibile della qualità.
- **Decisione:** casi in `evals/cases.yaml` su 10 gare fittizie fisse, con correzione automatica: strumenti chiamati, testi obbligatori e testi vietati nella risposta. Nessun modello usato come giudice.
- **Motivazione:** stesso risultato a ogni giro, correzione gratuita e trasparente.
- **Conseguenze:** i controlli sui testi possono bocciare una risposta corretta scritta in altro modo: i casi non superati vanno letti, non solo contati. I casi crescono con le domande reali degli utenti.

## AG-013 – Date e orari in ora italiana
- **Contesto:** il contratto pubblico restituisce le scadenze con il fuso (`2026-12-31T13:00:00+01:00`), le API `/api` in ora di Roma senza fuso (`2026-12-31T13:00`). Entrambe sono ora italiana.
- **Decisione:** gli strumenti convertono ogni data e ora in ora italiana, nel formato `AAAA-MM-GG` oppure `AAAA-MM-GG HH:MM`.
- **Motivazione:** il modello riceve un formato unico e non deve fare conti con i fusi.
- **Conseguenze:** nuova dipendenza `tzdata`, che su Windows e in alcune immagini Docker serve per conoscere il fuso Europe/Rome. Nessuna modifica al backend.

## AG-014 – Traccia di ogni azione dell'agente
- **Contesto:** per capire un errore serve vedere cosa ha chiesto il modello, cosa hanno restituito gli strumenti e quali controlli sono scattati, nell'ordine in cui è successo.
- **Decisione:** ogni domanda ha un `trace_id`, ogni chat un `conversation_id`; ogni passo (richiesta e risposta del modello, chiamata e risultato di ogni strumento, controlli, esito) è un evento JSON numerato, scritto solo in aggiunta in un file al giorno. Conservazione e contenuto sono configurabili; le righe di log riportano il `trace_id`. Il formato è pensato per essere inviato in seguito a una piattaforma di osservabilità compatibile con OpenTelemetry.
- **Motivazione:** risalire a un errore senza ripetere la domanda; trasformare un errore reale in un nuovo caso di regressione.
- **Conseguenze:** conservazione decisa a 30 giorni con domande e risposte complete. Con il login aziendale le tracce conterranno anche l'utente: si rivedrà allora se cambiare conservazione o contenuto. Se il disco non è scrivibile l'agente continua a rispondere e scrive un errore nel log.

## AG-015 – Controllo delle fonti nel codice, non solo nel prompt
- **Contesto:** nei test di regressione il modello locale ha inventato gare (numeri, id e CPV inesistenti) e ha risposto senza consultare gli strumenti. Il prompt da solo non basta, soprattutto con modelli piccoli.
- **Decisione:** prima di mostrare una risposta il ciclo controlla che numeri di pubblicazione, id e CPV citati vengano dai risultati degli strumenti, dalla domanda o dai parametri usati. Un solo tentativo di correzione, poi un messaggio onesto (esito `ungrounded`). Una risposta data senza strumenti riceve una sola volta un promemoria; se il modello conferma senza strumenti, si mostra la prima risposta. Si può disattivare solo nei test di regressione, per misurarne l'effetto.
- **Motivazione:** il controllo è deterministico e vale per ogni modello. Un database vettoriale (RAG) non risolve questo problema: i dati c'erano, il modello non li ha cercati. Il RAG resta utile per la ricerca per significato e per i documenti di gara (Fase 5).
- **Conseguenze:** qualche passaggio in più del modello quando scatta un controllo. Importi e date non sono controllati, perché il modello fa somme e calcola periodi: da valutare con i dati delle tracce.

## AG-016 – Ricerca per parole e per significato decisa dal codice
- **Contesto:** il backend ha aggiunto la ricerca per significato (ADR-017 del backend): `GET /tenders` con `mode=semantic` o `mode=hybrid`. Se il servizio di embedding non risponde, restituisce `503 semantic_search_unavailable`.
- **Decisione:** quando `search_tenders` riceve un testo, l'agente chiede sempre `mode=hybrid` (parole e significato insieme). Fanno eccezione i testi fatti solo di cifre e trattini, come un numero di pubblicazione, cercati solo per parole. Il modello non sceglie la modalità. Se la ricerca per significato non è disponibile, l'agente ripete la ricerca per parole e lo segnala nel risultato (`search_mode: "text"`). L'avviso all'utente lo aggiunge il codice in fondo alla risposta, perché nei test il modello lo ignorava; lo stesso vale per le gare non ancora indicizzate. Il codice accetta solo avvisi di un elenco fisso e solo dai risultati della domanda corrente. Al modello arrivano anche `similarity`, `match` e il numero di gare non ancora indicizzate. La soglia di somiglianza resta quella configurata nel backend.
- **Motivazione:** la ricerca ibrida trova sia le parole esatte (numeri, nomi degli enti) sia i concetti ("sicurezza informatica" trova il SOC). Lasciare la scelta al modello aggiungerebbe un errore possibile, soprattutto con i modelli piccoli. Il ripiego evita che un guasto del servizio di embedding blocchi la ricerca.
- **Conseguenze:** i test di regressione imitano la ricerca per significato con un elenco fisso di concetti per ogni gara. Misurano come l'agente usa la ricerca, non la qualità del modello di embedding, che il backend verifica a parte con gare reali.

## AG-017 – Servizio HTTP locale con i passi in tempo reale
- **Contesto:** il frontend ha un tab "Assistente" con una chat e un pannello che mostra il processo dell'agente mentre risponde. Con il modello locale una risposta richiede circa un minuto.
- **Decisione:** `gare-agent serve` avvia un servizio HTTP (Starlette, uvicorn, sse-starlette) con `POST /agent/ask`, che risponde con uno stream di eventi, e `GET /agent/health`. Il contratto è in `docs/AGENT_API.yaml`. I passi inviati sono gli stessi eventi della traccia (AG-014), ridotti ai campi utili al pannello e senza il contenuto dei risultati. Quando il modello fornisce il proprio ragionamento (Ollama con il ragionamento acceso, riassunto del ragionamento con Claude) arriva come evento `model_thinking`, registrato anche nella traccia. Finché non c'è il login (P1) il servizio ascolta solo su 127.0.0.1, accetta solo l'header Host locale e pagine locali come origine, solo JSON fino a 16 KB, una domanda alla volta, conversazioni in memoria per un'ora (al massimo 50). Se il browser chiude la connessione la domanda si interrompe (evento `run_cancelled`).
- **Motivazione:** il pannello mostra la stessa fonte di verità delle tracce, quindi quello che vede l'utente è quello che resta registrato. Le protezioni locali impediscono a una pagina web qualsiasi di usare l'agente dal browser di chi lo ha avviato (DNS rebinding, richieste da altri siti), cosa che con Claude avrebbe anche un costo.
- **Conseguenze:** Starlette, uvicorn e sse-starlette diventano dipendenze dirette, alle versioni già installate con `mcp`. Per esporre il servizio in rete servono il login aziendale, HTTPS e conversazioni legate all'utente (Fase 4).

## AG-018 – Bozza in tempo reale e modello locale preparato all'avvio
- **Contesto:** dal tab Assistente, con il modello locale su un portatile senza GPU, l'utente aspettava circa un minuto davanti a un messaggio fisso: la risposta arrivava tutta insieme alla fine. Il tempo va soprattutto nella lettura del prompt, ripetuta a ogni passaggio, e al primo uso nel caricamento del modello.
- **Decisione:** l'adattatore Ollama legge la risposta del modello in streaming e passa ogni pezzo di testo al servizio, che lo inoltra come evento `delta`. Il testo è una bozza: la risposta che fa fede resta l'evento `answer`, inviato dopo il controllo delle fonti (AG-015), e il frontend sostituisce la bozza con quella. All'avvio `serve` prepara il modello con una richiesta che contiene il prompt fisso e gli strumenti e chiede un solo token, così il modello è in memoria e Ollama riusa la parte di prompt già letta. Tempo di permanenza in memoria e contesto diventano impostazioni. Ogni `model_response` dei modelli Ollama riporta token letti e scritti con i tempi.
- **Motivazione:** chi usa l'assistente vede subito che il lavoro procede e legge mentre il modello scrive; il controllo delle fonti resta l'unico che decide cosa viene mostrato come risposta. Le misure di velocità permettono di scegliere modello e impostazioni con dati, sul computer di chi lo usa.
- **Conseguenze:** per un attimo l'utente può vedere una bozza che il controllo poi sostituisce; il frontend la marca come "in verifica". Con Claude lo streaming non è ancora attivo. Prompt e strumenti non cambiano, quindi i test di regressione restano validi.

## AG-019 – Le tabelle delle gare le costruisce il codice
- **Contesto:** con il modello locale su un PC senza scheda grafica il modello scrive circa 6 parole al secondo. La domanda "gare sopra 250.000 euro" ha trovato 14 gare in meno di un secondo, ma il modello ha superato il limite di 180 secondi mentre ricopiava la tabella. Gli utenti vogliono vedere tutte le gare trovate.
- **Decisione:** alla fine di una risposta il codice prende i risultati di `search_tenders`, `list_section` e `list_deadlines` dell'ultimo passaggio in cui il modello li ha chiamati e li mostra come tabella sotto la risposta, con le colonne Id, Numero di pubblicazione, Titolo, Ente appaltante, Importo stimato e Scadenza. Per `search_tenders` il codice legge anche le pagine successive con gli stessi parametri, fino a 100 gare; oltre, la tabella dice quante ne mostra su quante. Al modello la regola arriva solo dopo che ha cercato: il codice aggiunge ai risultati di questi strumenti, quando contengono gare, il campo `nota_per_la_risposta` ("queste gare sono già in tabella sotto la risposta: non ricopiarle, scrivi una-tre frasi…"). Il prompt v4 è il v3 con una sola riga cambiata: al posto di "usa un elenco o una tabella" dice che quel campo viene da Radar Gare IT e va seguito. Il codice toglie un eventuale campo con lo stesso nome già presente nei risultati, quindi i testi delle gare non possono imitarlo. Prima abbiamo provato a scrivere la regola nel prompt: Qwen3.5 a volte rispondeva senza cercare, sapendo che l'elenco sarebbe comparso comunque, e i test di regressione scendevano da 33/33 a 31/33 e 28/33 a seconda della formulazione. Le letture delle pagine successive sono nella traccia (`table_page`, `result_tables`) e contano nel limite di tempo. Nel servizio HTTP le tabelle arrivano nell'evento `answer`; nella riga di comando e nei test di regressione sono aggiunte in markdown dopo la risposta, e il voto dei test considera risposta e tabelle insieme.
- **Motivazione:** i dati della tabella sono copiati dai risultati, quindi non possono essere inventati né ricopiati male, e arrivano subito. Il modello fa solo quello che il codice non sa fare: dire cosa conta nella risposta. Una prima ricerca troppo larga, corretta in un passaggio successivo, non finisce in tabella.
- **Conseguenze:** la tabella mostra tutto quello che lo strumento ha restituito: se il modello non mette un filtro nei parametri, l'utente vede anche le gare che non c'entrano (i test di regressione lo controllano con `not_contains`). Una domanda come "le 5 più pertinenti" mostra tutte le gare trovate in ordine di pertinenza, e il testo indica le prime 5.
- **Nota solo nel passaggio corrente e filtro sulla risposta:** con Qwen3.5 4B la nota finiva ricopiata all'inizio delle risposte, e nelle domande successive della stessa conversazione il modello la rivedeva una volta per ogni ricerca precedente. Ora la nota è più corta e si presenta come "nota interna per l'assistente, da non riportare"; arriva al modello solo nei risultati della domanda in corso, mentre i risultati delle domande precedenti gli tornano senza il campo (la storia salvata dal servizio non cambia). Prima di mostrare la risposta il codice toglie il nome del campo e le frasi della nota eventualmente ricopiate, anche in parte; se non resta niente, la risposta diventa "Ecco le gare trovate: sono nella tabella qui sotto.", e la traccia registra `table_note_removed`. La bozza in tempo reale può ancora mostrare la nota per un istante: la sostituisce la risposta finale. I test di regressione bocciano qualunque risposta che contenga il campo o una frase della nota. Il prompt di sistema non cambia.

## AG-020 – Download degli allegati di gara, unica eccezione alla sola lettura
- **Contesto:** il backend (T7.2, branch `feat/documenti-digitalpa`) non scarica più gli allegati con il job giornaliero: li scarica su richiesta con `POST /tenders/{id}/documents/download`, pensato per il tasto del frontend e per l'agente. Risponde sempre con un esito e un messaggio in italiano, anche quando il bando non consente il download (per esempio "Il bando di gara selezionato non consente il download automatico degli allegati… Puoi consultarli qui: <link>"). Il file si legge con `GET /tenders/{id}/documents/{document_id}/file`.
- **Decisione:** due strumenti nuovi. `download_tender_documents` chiama il `POST` e restituisce esito, messaggio, numero di file scaricati ed elenco dei documenti con id, nome, stato e link (mai il percorso sul server). `get_tender_document` chiama il `GET` del file leggendo solo le intestazioni e restituisce nome, tipo e dimensione: non legge il contenuto. Il controllo del client continua a bloccare ogni richiesta diversa da `GET`, con una sola eccezione esatta: `POST` su `/tenders/{id}/documents/download`. Il download ha un tempo di attesa suo (`GARE_DOWNLOAD_TIMEOUT_SECONDS`, 60 secondi). Quando l'esito non è `downloaded`, il messaggio del backend va in `user_notices` e il codice lo aggiunge in fondo alla risposta se il modello non lo ha riportato: è l'unico avviso a testo libero accettato, e solo dai risultati di questo strumento (AG-016). Prompt v5: il v4 con le due righe della procedura e la sezione "Allegati di gara".
- **Motivazione:** il download non modifica i dati della gara, non ha effetti fuori dal backend se non leggere le pagine pubbliche delle piattaforme, ed è idempotente (i file già scaricati non si riscaricano). L'utente deve sapere perché gli allegati non ci sono e dove trovarli, anche quando il modello piccolo dimentica di dirlo.
- **Conseguenze:** l'agente può far partire download sul backend: senza login (P1) chiunque usi l'agente in locale può farlo, come dal tasto del frontend. Il contenuto degli allegati non arriva al modello: leggerli richiede l'estrazione del testo nel backend (Fase 5). Il cambio di prompt va misurato con i test di regressione (nuova categoria `allegati`).

## Punti aperti

| # | Punto | Chi decide |
|---|---|---|
| P1 | Provider di identità aziendale (login Reply), registrazione dell'applicazione, gruppi per i ruoli | IT aziendale |
| P2 | Budget per i modelli e scelta del modello di produzione | Responsabili del progetto |
| P3 | Piattaforme degli enti da cui raccogliere informazioni e permesso legale alla lettura automatica delle pagine pubbliche | Responsabili del progetto, ufficio legale |
| P4 | ~~Ricerca per numero di pubblicazione TED~~: risolto nel backend (`q` cerca anche il numero, commit `581295d`) | – |
| P5 | ~~Formato unico delle date~~: risolto dall'agente (AG-013) | – |
| P6 | ~~Modello locale~~: deciso Qwen3.5-9B (Q4, Apache 2.0) con `GARE_OLLAMA_THINK=false`. Nei test di regressione con prompt v3: 29/30, poi 31/33 con la ricerca per significato, 0 dati inventati; `qwen3:4b-instruct` abbandonato (25/30) | – |
| P7 | Accesso all'API di Claude per i test di regressione | Responsabili del progetto |
| P8 | ~~Conservazione delle tracce~~: deciso 30 giorni con domande e risposte complete, da rivedere con il login aziendale (AG-014) | – |
| P9 | ~~Ricerca per significato~~: fatta nel backend (ADR-017, commit `1be122b`) e usata dall'agente (AG-016). Resta la prova sull'italiano con gare reali prima del rilascio | Team del backend |
