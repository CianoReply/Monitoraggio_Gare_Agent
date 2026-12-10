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

## Punti aperti

| # | Punto | Chi decide |
|---|---|---|
| P1 | Provider di identità aziendale (login Reply), registrazione dell'applicazione, gruppi per i ruoli | IT aziendale |
| P2 | Budget per i modelli e scelta del modello di produzione | Responsabili del progetto |
| P3 | Piattaforme degli enti da cui raccogliere informazioni e permesso legale alla lettura automatica delle pagine pubbliche | Responsabili del progetto, ufficio legale |
| P4 | Ricerca per numero di pubblicazione TED: oggi `q` del backend cerca solo in titolo, descrizione ed ente | Team del backend |
| P5 | Le scadenze arrivano con il fuso (`2026-12-31T13:00:00+01:00`) dal contratto pubblico e in ora locale di Roma (`2026-12-31T13:00`) da `/api`: valutare un formato unico | Da decidere insieme |
