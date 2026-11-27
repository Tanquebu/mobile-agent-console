# Dettatura locale

L'icona del microfono **Detta messaggio** nella barra in basso avvia la
dettatura. **Ferma registrazione** permette di riascoltare l'audio e scegliere Italiano,
English o riconoscimento automatico; **Trascrivi nella bozza** aggiunge il
testo alla bozza corrente senza sostituirla. L'invio alla sessione rimane
manuale. La registrazione termina automaticamente dopo 60 secondi.

La dettatura è indipendente da Codex, Claude, OpenCode e Ollama. Whisper.cpp
esegue solo il riconoscimento vocale, senza riscritture tramite LLM. Il
modello iniziale è `base` multilingue quantizzato Q5_1: leggero, ma nomi propri,
termini tecnici e audio rumoroso possono richiedere correzioni nella bozza.
Non è una trascrizione in streaming: il testo arriva dopo la registrazione.

Serve HTTPS (oppure localhost), accesso al microfono e MediaRecorder. Si
negoziano WebM/Opus, Ogg/Opus o MP4 secondo il browser. Nessun microfono viene
attivato al caricamento della pagina. Annullamento, cambio sessione e uscita
dalla console fermano le tracce e impediscono inserimenti tardivi. Gli errori
di trascrizione mantengono la registrazione in memoria per un nuovo tentativo.

## Attivazione

Dalla directory stabile del repository:

```sh
sh deploy/dictation/download-model.sh
```

Il download è fissato a una revisione del repository ufficiale del modello e
verificato con SHA-256. Il modello pubblico è leggibile dal container non-root;
non contiene dati utente. Il file rimane in `.models/dictation/`, ignorato da Git.
Aggiungere `compose.dictation.yaml` alla fine del `COMPOSE_FILE` in `.env`
(preservando gli override esistenti), ad esempio per Docker:

```dotenv
COMPOSE_FILE=compose.yaml:compose.dictation.yaml
```

Per host aggiungerlo dopo `compose.host.yaml` e gli altri override. Verificare
che il modello sia presente **prima** di avviare i servizi; il bind non crea
silenziosamente una directory mancante.

```sh
docker compose config --quiet
docker compose build dictation backend web
docker compose up -d --wait --no-deps dictation
docker compose up -d --no-deps backend web
```

Seguire AGENTS.md per il contesto di build isolato quando il checkout è sporco.
Creare sempre i container dalla directory stabile del repository. Non ricreare
tmux-runtime. Il volume socket viene inizializzato dal servizio `dictation`
prima del backend. Entrambi accedono al socket tramite GID 10001; funziona anche
con backend host-mode e Docker rootless. Nessuna porta viene pubblicata.

Override opzionali: `MAC_DICTATION_MODEL_DIR` indica una directory stabile;
`MAC_DICTATION_MODEL` un modello Whisper.cpp GGML compatibile dentro tale
directory. Il limite predefinito di 768 MiB e il timeout di 90 secondi sono
pensati per `base`: cambiare modello richiede prima un benchmark e una
revisione dei limiti. Il processo del modello termina dopo ogni richiesta e
libera la memoria. Il servizio usa al massimo una CPU e una trascrizione
alla volta; l'attesa dipende dalla durata dell'audio e dal carico host.

Per disabilitare, rimuovere l'override da `COMPOSE_FILE`, ricreare soltanto
backend/web e fermare `dictation` con l'override ancora esplicitamente incluso
nel comando Compose. La UI scompare con `MAC_DICTATION_ENABLED=false` (default).
Non usare `down`, che interromperebbe gli altri servizi.

## Contratto e verifiche

`GET /api/v1/config` espone `dictation_enabled` (false per viewer).
`POST /api/v1/dictation?language=it|en|auto` riceve il body audio binario, cookie
e `X-CSRF-Token`. Risponde con `{"text":"…"}` e non interagisce con tmux.
Massimo 10 MiB, 60 secondi (un secondo di tolleranza encoder), 6 richieste al
minuto per client; viewer esclusi. Errori: 404 disabilitato, 409 occupato,
413 dimensione, 415 MIME, 422 audio/voce assente, 429 rate limit, 503 worker
non disponibile, 504 timeout. Le risposte non vanno memorizzate in cache.

Il worker verifica la decodifica con FFmpeg, limita durata PCM e timeout,
scarta il silenzio e invoca `whisper-cli` con argv fissi. Nessun file entra
negli allegati, nel database, nell'audit o nei log. Temporanei in tmpfs
privato, rimossi anche su errore/cancellazione; limiti CPU/RAM/PID e rete
completamente disabilitata. Una disconnessione dal backend cancella il processo;
l'annullamento browser scarta sempre il risultato e il lavoro eventualmente
già inoltrato rimane comunque limitato dal timeout.

Test: `backend/tests/test_dictation.py`, `frontend/tests/dictation-browser.mjs`.
La verifica pubblicata deve usare audio di prova, controllare che il testo
rimanga in bozza e confrontare i pane tmux prima/dopo senza inviare testo.

Fonti del runtime e modello:
[Whisper.cpp v1.9.5](https://github.com/ggml-org/whisper.cpp/releases/tag/v1.9.5),
[modelli GGML ufficiali](https://huggingface.co/ggerganov/whisper.cpp).

## Validazione del rilascio (2026-10-09)

Verificati sul deployment: registrazione MediaRecorder WebM/Opus con input
sintetico italiano, riascolto nel browser, trascrizione nella bozza esistente,
nessuna chiamata input/keys a tmux. HTTP 422 per file non audio, silenzio e
registrazioni oltre il limite. Tmpfs vuoto al termine; pane e PID tmux invariati.

Con il limite di una CPU e modello base Q5_1: campione ufficiale `samples/jfk.wav`
trascritto in 19,4 secondi; frase sintetica italiana di circa 7,7 secondi in
16,1 secondi. Registrazione browser di circa 8 secondi: circa 20 secondi
compreso upload. Sono misure indicative sul deployment, non un tempo garantito;
l'audio sintetico italiano presenta errori di segmentazione/ortografia, quindi
la revisione della bozza è necessaria. Memoria osservata durante il lavoro
circa 275 MiB, rilasciata in gran parte a fine subprocess.

Suite backend: 556 test passati, poi 12 test mirati (inclusi quattro nuovi su
ruoli e rate limit). Ruff, build TypeScript/Vite e test UI passati; test browser
coprono modifica concorrente della bozza, CSRF, anteprima, errori, rifiuto del
microfono, annullamento e cambio sessione.

## Avanzamento della trascrizione

Il client richiede `POST /api/v1/dictation?stream=true`: la risposta è NDJSON
senza buffering/cache, con eventi `phase` (`preparing`, `transcribing`),
`percent` opzionale e un evento finale `text` oppure `error`/`status`. Senza
`stream=true` resta disponibile la risposta JSON precedente. Cookie, CSRF,
ruoli, limiti e singola trascrizione concorrente restano applicati.

Caricamento e preparazione usano una barra indeterminata. Durante Whisper
vengono mostrate solo le percentuali reali del callback `-pp`, che possono
arrivare a scatti. Gli audio brevi possono terminare senza percentuali
intermedie: in quel caso la barra resta indeterminata fino al risultato.
Non è una stima dei secondi restanti. Le altre righe stderr vengono scartate in memoria e non inoltrate
al browser o ai log. Il testo resta disponibile soltanto a trascrizione finita.
L'annullamento dello stream chiude il socket e interrompe il subprocess.

La conferma «Trascrizione aggiunta alla bozza» viene rimossa dopo **Invia testo**
riuscito. Se l'invio fallisce, bozza e conferma rimangono disponibili per riprovare.
