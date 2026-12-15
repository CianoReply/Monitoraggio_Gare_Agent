# Scegliere il modello locale

Guida per scegliere modello e impostazioni di Ollama in base al computer su cui gira l'agente. I
modelli candidati vanno sempre confermati con i test di regressione (`evals/`), che misurano qualità
e tempo sullo stesso insieme di domande.

## 1. Che computer è

In PowerShell:

```powershell
Get-CimInstance Win32_Processor | Select-Object Name, NumberOfCores, NumberOfLogicalProcessors
"{0:N0} GB di RAM" -f ((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB)
Get-CimInstance Win32_VideoController | Select-Object Name
ollama --version
```

Conta soprattutto la RAM: il modello deve starci tutto, con qualche GB libero per il sistema e per il
contesto.

## 2. Quale modello

Su CPU la velocità dipende da quanti parametri il modello usa per ogni token. I modelli "a esperti"
(MoE) ne hanno tanti in totale ma ne attivano pochi alla volta: occupano più RAM ma rispondono più in
fretta di un modello denso più piccolo, e di solito sono più bravi a usare gli strumenti.

| RAM | Modello da provare | Tag Ollama | Memoria | Parametri attivi | Note |
|---|---|---|---|---|---|
| 32 GB o più | Qwen3.6 35B-A3B | `qwen3.6:35b` | ~23 GB | ~3 miliardi | Il candidato migliore: più veloce e più preciso del 9B denso. Ragionamento da spegnere |
| 24 GB | Gemma 4 26B-A4B (QAT) | `gemma4:26b-a4b-it-qat` | ~15 GB | ~3,8 miliardi | Ragionamento spento di default |
| 16 GB | Qwen3.5-9B Q4 (attuale) | `hf.co/unsloth/Qwen3.5-9B-GGUF:UD-Q4_K_XL` | ~6 GB | 9 miliardi | Già validato: 33/33 con prompt v3. Tenere con le impostazioni del punto 3 |
| 16 GB, più veloce | Gemma 4 E4B | `gemma4:e4b` | ~7 GB | ~4,5 miliardi | Da provare: i modelli piccoli sbagliano più spesso le chiamate agli strumenti |

I tag e le dimensioni sono quelli pubblicati da Ollama a dicembre 2026: verificarli con `ollama pull`
prima del confronto.

### Con una scheda NVIDIA

Ollama usa da solo la scheda NVIDIA e mette sulla GPU tutti gli strati del modello che ci stanno; il
resto va sul processore. Su GPU la lettura del prompt, che su CPU è la parte più lenta, diventa decine
di volte più veloce, quindi conviene il modello più grande che entra **tutto** nella memoria video,
lasciando spazio al contesto.

| Memoria video | Modello | Tag Ollama | Dimensione | Note |
|---|---|---|---|---|
| 4 GB | Qwen3.5 4B | `qwen3.5:4b` | ~3,4 GB | Quasi tutto sulla GPU con 16384 token di contesto e cache `q8_0`. **Scelta per il portatile della demo** |
| 4 GB, prudente | Qwen3.5-9B Q4 | `hf.co/unsloth/Qwen3.5-9B-GGUF:UD-Q4_K_XL` | ~6 GB | Validato 33/33, ma per metà sul processore: più lento del 4B |
| 8 GB | Qwen3.5-9B Q4 | `qwen3.5:9b` | ~6,6 GB | Tutto sulla GPU con 16384 token |
| 16 GB o più | Qwen3.6 35B-A3B | `qwen3.6:35b` | ~23 GB | Parte su GPU, parte in RAM: veloce perché attiva circa 3 miliardi di parametri |

### Configurazione scelta per il portatile della demo

RTX 3050 Laptop da 4 GB, 16 GB di RAM (15 utilizzabili):

| Impostazione | Valore | Perché |
|---|---|---|
| Modello | `qwen3.5:4b` | Il più capace che entra quasi tutto nei 4 GB; il 9B starebbe per metà sul processore |
| Ragionamento | spento (`GARE_OLLAMA_THINK=false`) | Con il ragionamento il modello scrive centinaia di token prima di rispondere; spento è la scelta già misurata (P6) |
| Contesto | `16384` (`GARE_OLLAMA_NUM_CTX`) | I risultati di una ricerca da 20 gare con domanda, prompt e strumenti stanno sotto questo limite; Ollama taglia in silenzio quello che lo supera, quindi non scendere a 8192 |
| Cache del contesto | `q8_0` con Flash Attention | Metà memoria rispetto al predefinito: lascia più strati sulla GPU |
| Permanenza in memoria | `-1` (`GARE_OLLAMA_KEEP_ALIVE`) | Il modello resta caricato per tutta la sessione |
| Temperatura | `0` (fissa nell'adattatore) | Risposte ripetibili e chiamate agli strumenti più stabili |

Il 4B non è ancora passato dai test di regressione: prima di usarlo davanti ad altri si lancia il
confronto del punto 4 con il 9B. Se il 4B fa meno di 9 casi su 10 o inventa dati, si usa il 9B
(`.\scripts\avvia-assistente.ps1 -Model "hf.co/unsloth/Qwen3.5-9B-GGUF:UD-Q4_K_XL"`).

Per avviare il servizio con queste impostazioni:

```powershell
.\scripts\avvia-assistente.ps1
```

Con il portatile collegato alla corrente: a batteria la scheda video rallenta molto.

## 3. Impostazioni di Ollama per la CPU

Una volta sola, poi chiudere e riaprire Ollama dall'icona nella barra delle applicazioni:

```powershell
setx OLLAMA_FLASH_ATTENTION 1
setx OLLAMA_KV_CACHE_TYPE q8_0
setx OLLAMA_NUM_PARALLEL 1
```

- `OLLAMA_FLASH_ATTENTION` e `OLLAMA_KV_CACHE_TYPE=q8_0` dimezzano la memoria del contesto;
- `OLLAMA_NUM_PARALLEL=1` evita che Ollama riservi memoria per più domande insieme (il servizio ne
  gestisce una alla volta).

Con il modello caricato, `ollama ps` mostra nella colonna PROCESSOR dove gira: `100% GPU` è il caso
migliore; con `100% CPU` Ollama non vede la scheda video e va aggiornato il driver NVIDIA.

Per l'agente, nella stessa finestra in cui si avvia `serve`:

```powershell
$env:GARE_OLLAMA_THINK = "false"
$env:GARE_OLLAMA_KEEP_ALIVE = "-1"
$env:GARE_OLLAMA_NUM_CTX = "16384"
```

Il ragionamento spento è la scelta misurata per Qwen3.5-9B (P6): acceso, i tempi salivano a 86 s e
comparivano timeout. `16384` token bastano per i risultati degli strumenti; scendere a `8192` solo se
la RAM non basta, controllando nel pannello che i token letti restino sotto il limite.

## 4. Confrontare i candidati

Con il backend simulato dei test di regressione, sullo stesso computer e senza altri programmi
pesanti aperti:

```powershell
.\scripts\confronta-modelli.ps1 -Models "qwen3.6:35b", "hf.co/unsloth/Qwen3.5-9B-GGUF:UD-Q4_K_XL" -Limit 10
```

Lo script scarica i modelli che mancano, prepara ognuno con una domanda di prova e lancia i test di
regressione con il ragionamento spento. La tabella finale riporta casi superati, dati inventati e
tempo medio per domanda. `-Limit 10` dà un'idea in pochi minuti; prima di cambiare modello si fa il
giro completo (senza `-Limit`), come chiede la regola sui cambi di modello.

Durante l'uso, il pannello "Ragionamento dell'agente" mostra per ogni passaggio i token letti e scritti
con la velocità: se la lettura è lenta conviene un modello con meno parametri attivi, se è lenta la
scrittura conviene una quantizzazione più piccola.

## Fonti

- [Libreria Ollama, qwen3.6](https://ollama.com/library/qwen3.6)
- [Guida ai modelli Qwen 3.5](https://insiderllm.com/guides/qwen-3-5-local-guide/)
- [Guida a Gemma 4 in locale](https://rohitghumare.com/guides/gemma-4/)
- [Modelli locali su CPU nel 2026](https://www.popularai.org/p/best-cpu-only-local-llm-2026)
- [Modelli più veloci per PC senza GPU](https://www.promptquorum.com/local-llms/fastest-local-llms-low-end-pcs)
- [FAQ di Ollama](https://docs.ollama.com/faq)
