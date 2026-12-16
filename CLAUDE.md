# CLAUDE.md – Monitoraggio_Gare_Agent

## Progetto
Agente in sola lettura (salvo il download degli allegati, AG-020) per Radar Gare IT: server MCP `radar-gare` con 7 strumenti sopra le API del
backend Monitoraggio_Gare_BE, ciclo dell'agente con modello sostituibile e test di regressione. Stato e fasi nel [README](README.md), decisioni in [docs/DECISIONS.md](docs/DECISIONS.md).

## Prima di iniziare
1. Leggi README e `docs/DECISIONS.md`.
2. Prima di scrivere codice proponi un piano e attendi l'approvazione dell'utente.

## Comandi (PowerShell, dalla radice)
| Azione | Comando |
|---|---|
| Installazione | `.venv\Scripts\python.exe -m pip install -c constraints.txt -e ".[dev]"` |
| Test | `.venv\Scripts\python.exe -m pytest` |
| Prova sul backend reale | `.venv\Scripts\python.exe -m pytest -m live` (con `GARE_BACKEND_URL`) |
| Lint e formato | `.venv\Scripts\ruff.exe check .` e `.venv\Scripts\ruff.exe format .` |
| Server MCP | `.venv\Scripts\python.exe -m gare_agent.mcp_server` |
| Agente | `.venv\Scripts\gare-agent.exe ask "domanda" --details` |
| Test di regressione | `.venv\Scripts\python.exe -m evals.run --model <modello> [--limit N] [--prompt vN] [--no-grounding]` |
| Traccia di una domanda | `.venv\Scripts\gare-agent.exe trace <trace_id>` |

## Regole
- Sola lettura: il client del backend non deve mai avere metodi di scrittura (AG-002). Unica eccezione `POST /tenders/{id}/documents/download`, consentito dal controllo `_allowed_method` (AG-020). Motivo: sicurezza.
- Gli strumenti non accettano URL; l'indirizzo del backend viene solo dalla configurazione.
- Ogni testo che arriva dal backend passa da `clean_text` con un limite di lunghezza.
- Errori verso il modello: solo `BackendError` con messaggio in italiano, mai dettagli interni.
- `tools.py` non importa MCP né librerie di modelli (AG-004).
- Ogni chiamata nuova al backend deve esistere in `tests/contract/API_CONTRACT.yaml` o in `FRONTEND_ENDPOINTS` di `tests/test_contract.py`.
- I test non usano la rete; ogni strumento ha test per risposta corretta, errori e input non validi.
- Il ciclo esegue solo gli strumenti elencati dal server `radar-gare`; i limiti stanno in `Limits` (AG-011).
- Il prompt di sistema non si modifica: si crea una nuova versione in `agent/prompts/` (AG-010).
- Ogni nuovo passo del ciclo emette un evento di traccia; ogni `tool_call` ha il suo `tool_result` (AG-014).
- Il controllo delle fonti resta attivo nell'agente; `grounding=False` solo nei test di regressione (AG-015).
- Ogni cambio di modello, prompt o strumenti passa dai test di regressione in `evals/`; con Claude costano: misurare prima con `--limit` e chiedere l'accordo dell'utente.
- I casi di regressione usano solo le gare di `evals/data/tenders.json`.
- `anthropic` si importa solo dentro `anthropic_model.py`, caricato quando serve: l'import è lento.
- Nuove dipendenze solo con l'accordo dell'utente, con versione esatta in `pyproject.toml` e `constraints.txt`.
- Codice e identificatori in inglese, documentazione in italiano; nessun commento esplicativo nel codice.
- Non leggere né scrivere `.env`; usa `.env.example`.
- Commit e push solo su richiesta dell'utente.
