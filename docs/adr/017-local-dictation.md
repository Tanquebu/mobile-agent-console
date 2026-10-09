# ADR 017 — Dettatura locale separata dai provider

Stato: accettata. Data: 2026-10-09.

## Contesto

Serve dettare una bozza modificabile per qualsiasi sessione, senza inviare
messaggi vocali all'agente o dipendere dalla capacità audio del suo provider.
L'host può avere risorse contenute; il core deve restare agent-agnostic.

## Decisione

MediaRecorder cattura fino a 60 secondi nel browser. L'utente riascolta e
richiede la trascrizione. Un endpoint autenticato operator/admin inoltra
l'audio effimero a un worker Whisper.cpp opt-in tramite socket Unix. Il worker
non dispone di rete, credenziali, workspace o tmux. Un solo lavoro alla volta,
modello multilingue `base` quantizzato e processo CLI rilasciato a fine lavoro.
Il risultato viene aggiunto alla bozza; l'invio al terminale resta esplicito.

## Conseguenze

Nessun costo API o upload a terzi, nessun accoppiamento con OpenCode/Ollama.
Richiede modello locale e servizio opzionale; qualità e latenza dipendono da
modello, CPU, rumore e lessico. Non offre trascrizione live né correzione tramite
LLM. Timeout, limite durata/dimensione e revisione manuale contengono consumi ed
errori. Audio e testo non sono persistiti dal servizio di trascrizione.
Configurazione e dettagli operativi: [dettatura](../dictation.md).
