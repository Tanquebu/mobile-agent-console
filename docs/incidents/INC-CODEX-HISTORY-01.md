# INC-CODEX-HISTORY-01 — Cronologia intermittente nelle sessioni Codex

**Stato:** aperto, da riprendere in una sessione dedicata. Solo diagnosi e
annotazione; nessuna correzione funzionale o modifica al deployment.
**Segnalazione:** 14 novembre 2026, uso da mobile.
**Riferimento visivo:** screenshot `Screenshot_20261114-210427.png` allegato
alla conversazione di segnalazione; non incluso nel repository pubblico.

## Sintomo e impatto

Nella vista Blocchi compare spesso:

> Cronologia temporaneamente non disponibile. Nuovo tentativo automatico…

La vista mostra frammenti del terminale, inclusi il prompt «Ask Codex to do
anything» e gli indicatori di attività, al posto della conversazione
strutturata. Il frontend riprova ogni cinque secondi. L'utente riferisce il
problema soprattutto con Codex. La perdita dell'associazione temporanea non
attesta cancellazione dei transcript; al momento della diagnosi la cronologia
strutturata era nuovamente disponibile.

## Evidenze raccolte

- In `frontend/src/App.tsx`, l'effetto che aggiorna la cronologia nelle viste
  `history`/`blocks` mostra quel messaggio su risposta HTTP **404**. Altri
  errori passano da `errorMessage`. Il 404 comprende diverse condizioni:
  il solo banner non identifica la causa specifica.
- `GET /api/v1/sessions/{id}/codex-history?pane_id=N`, in
  `backend/app/main.py`, controlla sessione/pane/provider e disponibilità del
  derivato. Anche un derivato assente, scaduto o senza entry per il pane
  produce 404 (`backend/app/services/claude_history_service.py`).
- Il collector `deploy/codex-history-collector.py` tenta prima
  `open_transcript()`: file JSONL aperto dal PID del pane, senza risalire ai
  discendenti che potrebbero essere subagent.
- Nella sessione osservata **il binding diretto mancava**. Era usato il
  fallback `visible_transcript()`, con confronto fra lo schermo tmux e i
  messaggi normalizzati dei rollout indicizzati per la stessa directory.
- Il fallback considera soltanto righe di almeno **60 caratteri** e accetta
  esattamente un rollout corrispondente. Nella rilevazione c'erano **88
  candidati**, quattro righe idonee e una corrispondenza valida. Sono misure
  puntuali, non caratteristiche universali di Codex.
- A ogni raccolta si ricostruisce l'elenco delle sessioni: senza corrispondenza
  il pane viene omesso dal derivato. Non viene conservato un binding
  persistente. Il frontend, ricevendo 404, azzera la cronologia caricata e
  torna al live tmux.

**Limite della diagnosi:** non è stata catturata la condizione interna esatta
all'istante dello screenshot. Il percorso fragile è confermato, ma l'episodio
non è stato attribuito con certezza a mancanza di righe lunghe, ambiguità,
staleness o altra condizione di 404. Queste restano cause da distinguere.

## Ipotesi da verificare

1. Durante lavoro, fine risposta, ridisegno o resize del terminale, rimangono
   soltanto righe brevi, footer o testo non presente nei messaggi normalizzati.
2. Una frase compare in più rollout della stessa directory: il matching
   conservativo rinuncia all'associazione.
3. Ritardi/errori nella raccolta fanno superare il TTL del derivato. Misurare
   anche più sessioni contemporanee e il limite di 256 candidati; non è stato
   dimostrato un timeout nell'episodio segnalato.

## Punto di ripresa e criteri di accettazione

- Riprodurre la perdita mentre la TUI cambia schermata, resta inattiva,
  termina un turno, viene ridimensionata o usa `/new` e `/resume`.
- Distinguere i motivi del mancato binding e dei 404 con diagnostica
  sanitizzata, senza testo dei messaggi, percorsi privati, credenziali o
  ragionamenti nei log.
- Controllare il runtime realmente attivo: `deploy/collector-daemon.py`
  richiama lo stesso collector, con normalizzazione incrementale. Il backlog
  PERF-COLL-01 documenta il passaggio dai timer al demone; lo stato o il
  journal della sola vecchia unit oneshot non bastano a valutarne la salute.
- Valutare un'identità della conversazione più stabile del testo a schermo.
  Se si introduce una cache/binding, definire invalidazione per cambio
  conversazione, pane, processo e ripresa prima di riutilizzarla.
- Valutare come evitare che un'assenza momentanea faccia sparire tutta la
  cronologia già caricata, distinguendo chiaramente dato precedente e stato
  corrente. Non mantenere dati dopo un cambio di conversazione non verificato.
- Preservare il comportamento fail-closed: mai selezionare l'ultimo rollout
  per directory, né usare quello di un subagent per il pane principale.
- Coprire righe brevi, corrispondenza assente/ambigua, più pane/sessioni,
  derivato scaduto e cambio conversazione. Estendere i test esistenti in
  `backend/tests/test_codex_history.py` e quelli frontend della console.
- Completare con deploy mirato e verifica mobile sull'istanza pubblicata,
  preservando le sessioni tmux attive, come richiesto da `AGENTS.md`.

## Documenti e codice collegati

- [ADR 007 — addendum cronologia Codex](../adr/007-claude-history-adapter.md#addendum-cronologia-codex-nei-blocchi).
- [Backlog](../backlog.md), voce INC-CODEX-HISTORY-01 e PERF-COLL-01.
- `deploy/codex-history-collector.py`: `open_transcript`, `visible_transcript`, `collect`.
- `deploy/collector-daemon.py`: caricamento del collector e normalizzazione incrementale.
- `frontend/src/App.tsx`: effetto di caricamento cronologia e rendering del fallback.
- `backend/app/main.py`: endpoint `get_codex_history`.
- `backend/app/services/claude_history_service.py`: freschezza e validazione del derivato.
