# CLAUDE.md – Monitoraggio_Gare_Agent

## Progetto
Agente in sola lettura per Radar Gare IT. Oggi: server MCP `radar-gare` con 5 strumenti sopra le API
del backend Monitoraggio_Gare_BE. Stato e fasi nel [README](README.md), decisioni in [docs/DECISIONS.md](docs/DECISIONS.md).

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

## Regole
- Sola lettura: il client del backend non deve mai avere metodi di scrittura (AG-002). Motivo: sicurezza.
- Gli strumenti non accettano URL; l'indirizzo del backend viene solo dalla configurazione.
- Ogni testo che arriva dal backend passa da `clean_text` con un limite di lunghezza.
- Errori verso il modello: solo `BackendError` con messaggio in italiano, mai dettagli interni.
- `tools.py` non importa MCP né librerie di modelli (AG-004).
- Ogni chiamata nuova al backend deve esistere in `tests/contract/API_CONTRACT.yaml` o in `FRONTEND_ENDPOINTS` di `tests/test_contract.py`.
- I test non usano la rete; ogni strumento ha test per risposta corretta, errori e input non validi.
- Nuove dipendenze solo con l'accordo dell'utente, con versione esatta in `pyproject.toml` e `constraints.txt`.
- Codice e identificatori in inglese, documentazione in italiano; nessun commento esplicativo nel codice.
- Non leggere né scrivere `.env`; usa `.env.example`.
- Commit e push solo su richiesta dell'utente.
