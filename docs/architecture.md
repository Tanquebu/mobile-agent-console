# Architettura

## Decisione

Monolite modulare containerizzato su singolo host: Nginx serve React e inoltra
API/WebSocket same-origin; FastAPI espone il dominio; un container runtime
separato possiede tmux. SQLite conserva i metadati applicativi tramite
SQLAlchemy e migrazioni Alembic (ADR 006).

```text
React PWA ── Nginx same-origin ── FastAPI
                                      │
                              session/stream services
                                      │
                              TmuxService (argv only)
                                      │
                         volume socket condiviso
                                      │
                             tmux-runtime
```

## Moduli

- `config`: ambiente validato e default sicuri.
- `security`: autenticazione e, successivamente, CSRF/rate limit.
- `tmux_service`: elenco, capture, buffer/paste e tasti; nessuna policy HTTP.
- `api`: validazione trasporto e mapping errori.
- `websocket`: snapshot polling, sequence monotona per connessione e heartbeat.
- frontend `api/hooks/pages`: trasporto separato dalla presentazione.

Il browser non conosce comandi shell. Gli endpoint ricevono identificatori e
operazioni tipizzate; directory e profili vengono risolti/validati server-side.
L’endpoint di creazione espone i profili `shell`, `codex`, `claude`,
`antigravity`, `antigravity_yolo`, `opencode` e `opencode_yolo`, risolti
in argv costanti server-side.

### OpenCode (profilo TUI)

Il profilo `opencode` avvia il CLI in una login shell (`bash -l -c ...`), come
gli altri profili agentici: nessun flag lato client entra nell'argv. La
sessione riceve la policy dei permessi conservativa
`{"permission":{"bash":"ask","edit":"ask"}}` (letture libere, conferma per
shell ed edit) come variabile d'ambiente tmux (`OPENCODE_CONFIG_CONTENT`,
passata via `tmux new-session -e`, mai un file montato sull'host). Questo
meccanismo non è documentato da OpenCode: un upgrade potrebbe rimuoverlo senza
preavviso, applicando la policy in silenzio in modo scorretto; è sorvegliato
da un test automatico dedicato
(`test_opencode_profile_ships_conservative_permission_policy` in
`backend/tests/test_tmux_service.py`) che fallisce se la variabile smette di
essere passata alla sessione. Il profilo di ripresa avvia OpenCode
normalmente, senza `--continue`: lo store delle conversazioni è globale per
utente (non per progetto), e `--continue` può agganciare la conversazione di
un altro progetto (vedi `docs/backlog.md`, `IMP-OC-00`).

**Interruzione.** OpenCode usa il doppio `Escape` per interrompere un turno in
corso. `C-c` resta nell'allowlist dei tasti come per ogni altro profilo (ADR
002, terminale generico) e non viene intercettato, ma per questo profilo
termina l'intero processo OpenCode — e con esso la sessione tmux, perché il
comando del pane è un `exec` — perdendo la conversazione in corso: un utente
che vuole solo fermare il turno deve usare il doppio `Escape`, non `C-c`.

**Prerequisito host e binario mancante.** Il binario `opencode` deve essere
installato e risolvibile nel `PATH` della login shell usata da tmux — non
necessariamente quello di una shell interattiva, che può differire (vedi
`docs/backlog.md`, `IMP-OC-00`, per la procedura di installazione verificata
e pinnata). Senza questa verifica, un binario assente farebbe terminare
l'unico processo del pane subito dopo l'avvio: la creazione risulterebbe
comunque riuscita (`201`) e l'unica conseguenza visibile sarebbe la sessione
che scompare dall'elenco pochi istanti dopo, senza alcun messaggio — il modo
più probabile in cui questo profilo si rompe su un'installazione diversa da
quella verificata. L'argv del profilo verifica quindi la risoluzione con
`command -v` prima di eseguire OpenCode; se il binario manca, stampa un
messaggio comprensibile nel pane e lascia la sessione viva in una shell di
login invece di farla sparire.

**Storico conversazioni e vista Blocchi.** La TUI OpenCode gira in *alternate
screen buffer* di tmux, rendendo parziale il testo catturato via `capture-pane`.
Quando `MAC_OPENCODE_HISTORY_ENABLED=true`, `OpencodeService` legge in sola
lettura il database locale di OpenCode (`opencode.db`) tramite bind-mount `:ro`.
La correlazione corretta è garantita dal matching del percorso del repository e
dal vincolo temporale sulla creazione della sessione tmux (`created_at`),
evitando che sessioni passate compaiano in nuove sessioni vuote. Nel frontend,
i messaggi utente e assistente vengono renderizzati con formattazione Markdown
e blocchi collassabili oltre i 500 caratteri.

### Antigravity YOLO (`antigravity_yolo`)

Il profilo `antigravity_yolo` è identico ad `antigravity`, ma lancia `agy`
con `--dangerously-skip-permissions`: come ogni altro profilo, è un argv
costante server-side scelto dal client solo tramite l'enum del profilo,
mai un flag libero. È una scelta di postura di sicurezza deliberata —
l'agente non chiede conferma per modifiche o comandi — e va usato
consapevolmente. Non viene mai persistito in modalità "yolo": archiviazione
e snapshot inferiscono il profilo dal nome del processo osservato nel pane
(`agy`), identico per `antigravity` e `antigravity_yolo`, quindi al
ripristino la sessione torna sempre al profilo `antigravity` conservativo —
un riavvio dell'host o un ripristino non può resuscitare in silenzio una
sessione con permessi bypassati.

### OpenCode YOLO (`opencode_yolo`)

Il profilo `opencode_yolo` è identico a `opencode`, ma lancia
`opencode --auto`: il flag approva automaticamente le richieste di permesso
non esplicitamente negate, la controparte di `agy
--dangerously-skip-permissions`. Come per ogni altro profilo, è un argv
costante server-side scelto dal client solo tramite l'enum del profilo; il
bypass è una scelta di postura deliberata e opt-in, mai il default del
profilo `opencode` (`docs/opencode-integration.md`). A differenza del
profilo conservativo, `opencode_yolo` non riceve la policy
`OPENCODE_CONFIG_CONTENT`: il `--auto` è un flag documentato di OpenCode, e
non deve dipendere da una variabile non documentata. Le `deny` esplicite
configurate (per esempio quelle globali dell'utente host) restano attive.
Non viene mai persistito in modalità "yolo": archiviazione e snapshot
inferiscono il profilo dal nome del processo osservato nel pane
(`opencode`), identico per `opencode` e `opencode_yolo`, quindi al ripristino
la sessione torna sempre al profilo `opencode` conservativo.

## Container e persistenza

`web` e `backend` sono stateless e aggiornabili. `tmux-runtime` è un boundary
separato, non privilegiato, con socket su volume condiviso e workspace montato
da una root esplicita. La sua ricreazione termina i processi: deploy e rollback
devono ricreare soltanto web/backend. Prima di dichiarare l'HA del runtime sarà
necessaria una decisione dedicata tra tmux host-systemd e supervisor container.

Gli snapshot di riavvio non conservano processi o memoria: il backend stateless
scrive metadati JSON atomici in `.agent-snapshots` sotto il workspace
persistente. Il ripristino ricrea shell con nome e directory salvati. I profili
Codex e Claude possono soltanto aprire i rispettivi selettori nativi di resume
tramite comandi costanti server-side. Antigravity viene riavviato con il suo
launcher costante `agy` e conserva la propria cronologia nel CLI; OpenCode
viene riavviato normalmente (senza `--continue`) e la ripresa della
conversazione giusta resta manuale tramite il suo selettore nativo
`/sessions` — nessun comando client arbitrario viene persistito o eseguito
per nessun profilo.

Il registro automatico di recupero può saltare le nuove sessioni di servizio
tramite `MAC_RECOVERY_SERVICE_COMMAND_PATTERN`. È un'espressione regolare
estesa POSIX, con valore predefinito vuoto, valutata da tmux sui comandi di
avvio dei pane. Evitare virgole, parentesi graffe e `#`, riservati al formato
tmux. L'esclusione si applica quando tutti i pane corrispondono. Le sessioni
miste restano recuperabili e le voci già registrate conservano il loro stato.
Il backend riceve soltanto il risultato del confronto per ciascun pane.

Il database SQLite vive in `.mobile-agent-console/app.db` nella root
persistente del workspace. L'avvio applica le migrazioni prima di esporre il
backend. tmux resta autorevole per le sessioni vive; output, prompt, file e
segreti non sono salvati nel database. Fa eccezione soltanto il breve riepilogo
di archivio revisionato esplicitamente dall'utente, che è un metadato e non una
trascrizione.

I backup amministrativi sono archivi ZIP locali sotto
`.mobile-agent-console/backups`. Una copia consistente di SQLite viene creata
con la backup API nativa e affiancata agli snapshot JSON. Il manifest contiene
dimensioni e SHA-256 dei singoli file; un checksum dell'intero archivio viene
salvato separatamente e verificato prima del download. La retention predefinita
mantiene gli ultimi dieci backup. Il restore è esclusivamente offline.

L'archivio conserva nome tmux, directory, profilo, autore, data e, se forniti,
nome della conversazione agentica e breve riepilogo. Il riepilogo può essere
preparato dall'agente nel file riservato `archive-summary.md` della propria
cartella artefatti: non appare tra le consegne e viene soltanto usato per
precompilare una textarea modificabile. Il valore definitivo è quello
revisionato e confermato dall'utente. Archiviare scrive questi metadati prima
di terminare la sessione tmux e ripulire gli artefatti; il rilancio usa
esclusivamente un profilo server-side e rimuove la voce dall'archivio dopo la
creazione riuscita.
Per i profili Codex e Claude il rilancio apre il selettore nativo di resume
tramite comandi costanti server-side; Antigravity rilancia `agy` e OpenCode
riavvia normalmente (senza `--continue`, per lo stesso motivo del profilo di
ripresa) — in entrambi i casi la shell viene ricreata senza un comando di
resume dedicato.

Nascondere una sessione è distinto dall'archiviazione: conserva la sessione
tmux in esecuzione e memorizza solamente il suo identificatore numerico nella
tabella `hidden_sessions`. L'elenco API continua a riportarla con il flag
`hidden`, così il client la esclude dalla dashboard ma può riaprirla o
renderla di nuovo visibile senza interrompere il processo.

L'audit append-only registra attore, operazione tipizzata, target, esito HTTP e
timestamp delle mutazioni significative. Non registra body, query string, IP,
prompt, output, nomi file o segreti; input, tasti e resize ad alta frequenza
sono esclusi. La lettura è riservata agli amministratori.

L'autenticazione usa la tabella `users`: il primo avvio crea l'amministratore
dal secret di bootstrap e salva soltanto un hash Argon2id. I successivi login
interrogano il database, non confrontano la password con il secret runtime.
Il cookie firmato identifica l'username; autorizzazione e stato attivo sono
ricontrollati nel database a ogni richiesta e durante l'upgrade WebSocket.

## Streaming

Ogni connessione riceve uno snapshot, poi il backend cattura il pane ogni 500
ms mentre cambia e rallenta fino a 2 s in inattività. Gli aggiornamenti
successivi sono delta per righe con `base_sequence_id`: questa granularità
preserva Unicode e sequenze escape senza condividere indici di carattere tra
Python e JavaScript. Se il client rileva una base inattesa, riconnette e riceve
un nuovo snapshot autorevole; non serve riprodurre eventi persi.

`capture-pane` guadagna un flag `-e` opt-in (sequenze ANSI incluse), richiesto
dal client solo per la vista Terminale (`?ansi=true` sul WebSocket) e mai dagli
altri consumatori di `capture_output` (euristiche di attenzione, fetch
iniziale, check di stato) — cambia solo il contenuto catturato, non il
protocollo: stesso modello snapshot/delta, stessa semantica di riconnessione.
La vista Terminale renderizza lo snapshot con xterm.js in sola visualizzazione
(`disableStdin`): a ogni aggiornamento il buffer viene azzerato e riscritto da
zero, coerente con "riconnessione/aggiornamento = stato autorevole", non un
byte-stream incrementale. Il ridisegno conserva la riga del viewport quando l'utente sta leggendo
lo storico; gli eventi di scroll generati dal reset non attivano il caricamento
di altre righe. Il load-more continua a ripristinare la posizione rispetto alle
righe aggiunte.

La vista Testo mostra lo snapshot live senza parser dei blocchi e senza ANSI,
con testo a capo e scroll nativo. È accessibile anche dalle card di autorizzazione
in Blocchi/Cronologia: i transcript nativi non contengono il dialogo della TUI
e il riepilogo dello stato è abbreviato. In Testo il pane viene ridimensionato
a 120 colonne e 100 righe, così il CLI ha più spazio per disegnare il dialogo
rispetto al viewport mobile. Tornando a Blocchi o Terminale si applicano le
rispettive dimensioni. Il gateway ridimensiona anche la finestra tmux quando
contiene un unico pane: `resize-pane` da solo non ne può aumentare la dimensione.
Nelle finestre divise resta il solo `resize-pane`, per preservare gli altri pane;
in quel caso lo spazio ottenibile dipende dal layout esistente.
È sempre una cattura del terminale: parti che il CLI
omette anche a queste dimensioni non vengono ricostruite. La lettura non invia
tasti né approva richieste.

Il modello di input non cambia: il testo libero passa
sempre da `load-buffer`/`paste-buffer`, mai da input diretto verso il widget.

Il `paste-buffer` va invocato con **`-r`**, e la ragione è di sicurezza, non
di formattazione: senza quel flag tmux sostituisce ogni LF del buffer con un
CR, cioè con un Invio, e il testo multilinea non arriva mai come testo — la
prima riga viene inviata da sola prima che l'utente possa rileggerla. Poiché
l'invio di Enter è deliberatamente un'operazione distinta
(`POST /api/v1/sessions/{id}/keys`), omettere `-r` aggira quella separazione
proprio nel caso in cui serve di più. Vedi `INC-PASTE-01` in
`docs/backlog.md`.

## Evoluzione

Interfacce `TmuxService`/fake consentono test e futuri adapter. Profili,
attenzione e audit consumano eventi generici senza entrare nel runtime tmux.
API e protocollo versionati permettono il futuro client Android.

Il servizio tmux resta indipendente dal runtime: in modalità Docker usa il
volume `/tmux`, in modalità host si collega al socket tmux di default
dell'utente host (ADR 005), eseguendo con lo stesso UID/GID e con la
directory del socket montata via `compose.host.yaml`. Il contratto
API/WebSocket non cambia tra le due modalità. L'identificatore canonico di
una sessione nell'API è il session id tmux (`$N`, esposto come stringa
numerica senza `$`): i nomi — anche quelli arbitrari delle sessioni host
preesistenti — servono solo per il display e per la creazione. Capture e
input hanno come target il pane attivo della sessione, non `0.0`.

I path assoluti di media e Markdown rilevati nei blocchi usano lo stesso
`PreviewModal` delle viste Directory e Artefatti. Il backend li autorizza
contro `MAC_ALLOWED_ROOTS` oppure contro la allowlist di sola anteprima
`MAC_PREVIEW_ROOTS`; in container le root esterne sono montate read-only sotto
`MAC_PREVIEW_MOUNT_ROOT` senza diventare directory navigabili (ADR 014).
I file HTML UTF-8 condividono la stessa anteprima nelle viste Directory e
Artefatti: il sorgente e' letto come testo e la resa formattata avviene via
`srcdoc` in un iframe senza permessi sandbox. Una CSP incorporata blocca rete,
script, form e base URL; sono consentiti soltanto stili inline e immagini/font
`data:`. Il backend non serve mai questi file inline dalla stessa origine.

L'osservabilità host usa un boundary separato descritto in ADR 009. Una user
socket unit systemd `AF_UNIX` attiva un collector one-shot soltanto quando il
backend si collega; non esiste un listener TCP né un demone residente. Il
backend monta in sola lettura esclusivamente la directory del socket e non
riceve `/proc`, `/sys` o il socket Docker. Una unit preparatoria applica ACL
POSIX ristrette all'UID host effettivo del backend: `10001` in Docker rootful o
l'UID mappato esplicitamente in rootless/`userns-remap`; la modalità host usa
invece l'owner. Le ACL predefinite sulla directory vengono ereditate dal socket
ricreato da systemd, senza ricorrere a permessi world-writable. Il collector
HO-02 legge `/proc` e filesystem esclusivamente sull'host e restituisce il
contratto v1 limitato; Docker è opzionale e usa un solo comando ad argv fisso.
Il contratto v2 mantiene la lettura della configurazione v1 legacy ma aggiunge
policy locali per listener e gruppi processo e un campione swap limitato. Il
payload separa `bind_scope` da `external_reachability=not_assessed` e non espone
le soglie private. Backend e frontend accettano entrambe le versioni durante il
rollout e rifiutano versioni future o payload misti; non vengono introdotte
sonde o dipendenze di rete. Path, inventario e soglie restano nella
configurazione host privata. API e UI
sono separate: HO-03 aggiunge un `GET /api/v1/host-observability` opt-in,
riservato agli admin e con rate limit dedicato; HO-04 aggiunge la vista mobile
separata. Il backend valida nuovamente l'intero contratto Pydantic e non persiste,
audita o logga la fotografia. Il client config espone il flag soltanto agli
admin, così i ruoli non autorizzati non preparano la futura vista.

Il contratto v3 aggiunge il rilevamento degli scope tmux sopravvissuti al pane
che li ha originati (ADR 013). Un helper host su timer confronta PID pane e
scope systemd e scrive un file atomico `0600`; il collector on-demand conserva
il proprio hardening e legge soltanto questa evidenza a vita breve. Attraversano
il boundary PID pane, età e contatori cgroup aggregati, mai nomi di sessione,
UUID scope, command line o cwd. Il monitor non termina processi.

HO-04 consuma l'endpoint in una vista mobile separata, montata soltanto quando
ruolo e flag sono entrambi validi. La fotografia viene richiesta una volta
all'apertura e soltanto con refresh manuale; mentre la vista è aperta vengono
sospesi anche i polling della dashboard. Un contatore di richiesta e un guard
di mount scartano risposte concorrenti obsolete o successive all'unmount. Un
refresh fallito conserva l'ultima fotografia valida e ne segnala esplicitamente
lo stato stale, senza nascondere componenti validi per un errore parziale.
L'export JSON è una vista derivata con `JSON.stringify(snapshot, null, 2)` dallo
stesso ultimo snapshot valido: non richiama nuovamente l'API, non introduce un
wrapper o metadati UI e cambia soltanto dopo un refresh riuscito. Il fallback
clipboard seleziona la `textarea` read-only per una copia manuale, senza
`execCommand` o trasformazioni del contenuto.

Durante il rollout la vista distingue esplicitamente i fatti osservati dalla
valutazione prodotta da soglie e policy. Con il contratto v2 mostra tutti i
listener locali, il relativo esito di policy e
`external_reachability=not_assessed` come dato non accertato: uno scope di bind
non viene mai presentato come prova che una porta sia sicura, chiusa o
raggiungibile dall'esterno. Il fallback v1 continua a mostrare le sole porte
inattese e dichiara che policy e raggiungibilità non sono disponibili.

Le unit systemd sono user unit separate per modalità Docker e host. Entrambe
delegano l'avvio a Compose; allo stop e al reload agiscono soltanto su `backend`
e `web`, preservando il runtime tmux. In modalità host la unit applicativa
ordina il keepalive prima di Compose e non usa `PrivateTmp`.

Un timer systemd host-side esegue ogni minuto gli script locali di controllo
quote Codex e Claude senza modalità `--fresh`, provando prima la forma
strutturata `--json` e ricadendo sul parsing testuale storico quando lo script
non la offre. Il collector scrive soltanto un JSON sanitizzato in
`.mobile-agent-console/provider-rate-limits.json`; il backend legge quel file
e non riceve accesso a credenziali Claude o transcript Codex. Ogni finestra
istantanea conserva anche l'epoch opzionale `resets_at`, validato nuovamente
dal backend e formattato dal client: la UI non deduce più il reset dal campo
testuale libero `detail`. L'assenza o l'errore di un provider non influenza il
runtime tmux.

ADR 010 aggiunge a questo stesso collector uno storico append-only,
`.mobile-agent-console/provider-rate-limits-history.jsonl`: ogni campione porta
provider, percentuali per finestra, epoch di reset, l'istante di raccolta e
quello dichiarato dalla sorgente, più una marcatura `stale` quando i due
divergono oltre soglia. Campioni identici consecutivi non vengono appesi, il
file ruota e la ritenzione predefinita è 14 giorni. Il backend continua
soltanto a leggere: `RateLimitHistoryService` valida ogni riga con Pydantic e
scarta quelle non conformi senza fallire, esposte in sola lettura da
`GET /api/v1/provider-rate-limits/history`. L'unica scrittura remota resta
l'aggiornamento forzato: un collector one-shot attivato dallo stesso
meccanismo di ADR 009 (socket Unix, socket activation, nessun demone) invocato
da `POST /api/v1/provider-rate-limits/refresh`, admin-only, dietro rate limit
dedicato e con errori tipizzati `429`/`503`/`504`. La persistenza temporale è
quindi ammessa per le quote provider — il cui valore è nella differenza fra
due istanti — e resta invece esclusa per l'osservabilità host (ADR 009), dove
il valore è quasi interamente nel presente: vedi ADR 010 per la motivazione
completa di questa asimmetria.

Un secondo collector host-side, indipendente dal precedente, attribuisce il
consumo di token per sessione scoprendo i transcript per tempo di modifica
invece che a partire dai pane tmux — l'unico modo per rendere visibile anche
il consumo headless (run senza pane, es. orchestratori esterni). Legge in
modo incrementale con cursori per percorso/inode/offset, deduplica le risposte
per identificativo di richiesta (le partial di streaming altrimenti
moltiplicherebbero il consumo) e arrotola i subagent sotto il
`session_uuid` della sessione madre. Scrive
`.mobile-agent-console/session-usage-history.jsonl` (righe per intervallo di
cinque minuti, sessione, modello e natura subagent), letto dal backend in
sola lettura e validato riga per riga. L'origine è `mac` quando l'id di
sessione tmux mappa un pane vivo, altrimenti `headless`; la differenza fra la
crescita della quota globale e la somma attribuita è pubblicata come residuo,
non nascosta. Il contratto completo di entrambi i file è in
`docs/contracts/budget-history-v1.md`. Questa fase è in corso: lo stato di
avanzamento di collector ed endpoint è tracciato in `docs/backlog.md`
(`BH-02`).

Un secondo collector host-side correla i PID dei pane con i transcript JSONL
aperti da Codex o aggiornati da Claude. Ogni cinque secondi pubblica soltanto
session id, provider e livello permessi normalizzato in
`.mobile-agent-console/provider-session-states.json`. Il backend non monta
`/proc`, `~/.codex` o `~/.claude`.
Lo stesso file può includere la percentuale della finestra di contesto: Codex
la espone nei propri eventi `token_count`; Claude la consegna allo statusline,
che salva una cache per sessione associata direttamente al pane tmux.
Questo collector e quelli della cronologia Claude e Codex girano in un unico
demone persistente con lettura incrementale dei transcript, invece che come tre
timer oneshot a cinque secondi; il contratto dei file è invariato
([ADR 021](adr/021-collector-daemon.md)).

La dashboard interroga ogni tre secondi uno stato agentico aggregato. Il
backend considera soltanto pane con comando corrente `codex` o `claude`,
acquisisce le ultime 80 righe e applica classificatori separati con precedenza
ad autorizzazione, richiesta di feedback, marker attivi, variazione recente
dell'output e prompt inattivo. Gli stati sono euristici e includono sempre un
fallback `unknown`; l'output osservato resta esclusivamente in memoria.
Il livello permessi strutturato del collector viene normalizzato in
`restricted`, `standard`, `elevated`, `bypass`, `plan` o `unknown`; il testo
del TUI resta un fallback quando il collector non dispone di un'associazione.

La vista Chat blocks è una trasformazione esclusivamente client-side dello
snapshot tmux autorevole. Riconosce marker di prompt, risposta e attività per
Codex/Claude, non persiste contenuti e permette sempre il ritorno immediato
alla resa terminale integrale.

La cronologia Claude è invece un adapter opzionale e separato (ADR 007). Un
collector host-side associa pane e sessione Claude tramite la cache context,
normalizza il transcript e scrive atomicamente un file derivato privato. Il
backend lo espone con un endpoint read-only solo quando il feature flag è
attivo. WebSocket, capture tmux e Chat blocks live non dipendono dal collector:
assenza, ritardo, errore o rollback della cronologia lasciano invariato il
flusso terminale.

Lo stato dei task schedulati dell'orchestratore è raccolto da un terzo
collector host-side: interroga un endpoint read-only configurato nel file
environment privato, convalida nuovamente il payload e pubblica un file JSON
derivato. Il backend
riceve solo provider, quote, stato, prossimo tentativo, fallback e metadati di
fase; prompt, path, pane, checkpoint e messaggi d'errore restano fuori dal
container.

Il download degli artefatti prodotti dall'agente (verso opposto di M2A) non
usa un adapter provider-specifico: alla creazione di ogni sessione il backend
crea una cartella di consegna dedicata (stesso pattern di storage/validazione
by-signature di M2A, invertito). Il percorso di consegna non viene mai inviato
automaticamente al CLI: l'operatore lo invia esplicitamente dal menu Funzioni,
via lo stesso meccanismo `load-buffer`/`paste-buffer` usato per l'input libero.
Questo preserva i flussi di onboarding, consenso e login del CLI — nessuna
modifica ai CLAUDE.md di progetto, nessun collector host-side, nessun parsing
di transcript. Qualunque file consentito che l'agente (o l'utente) copia in
quella cartella diventa un artefatto scaricabile; gli MP3 sono riconosciuti
tramite firma ID3 o frame MPEG e il backend non si fida di
alcun path stampato nel terminale e non apre altre directory. La pulizia è
legata al ciclo di vita della sessione, come per gli allegati M2A.

L'editor Markdown è una finestra indipendente dalle anteprime, per mantenere
la bozza anche quando le finestre sottostanti cambiano layout. Riusando il
renderer Markdown esistente permette di alternare sorgente e anteprima,
salvare esplicitamente e aggiornare le anteprime aperte. Il servizio backend
`markdown_service` gestisce lettura limitata, revisione e sostituzione atomica;
le route continuano ad applicare allowlist, autenticazione e ruoli.

### Cronologia Codex

La vista Blocchi può usare il rollout nativo tramite un collector host opt-in
(`MAC_CODEX_HISTORY_ENABLED`, ADR 007), con correlazione processo/pane e file
normalizzato separato. API e UI riusano il contratto testuale della cronologia
Claude, mantenendo provider, file e flag distinti. Il WebSocket resta tmux.

## Dettatura locale (ADR 017)

La funzione opt-in `compose.dictation.yaml` aggiunge un worker Whisper.cpp
senza rete, raggiunto dal backend tramite socket Unix su volume dedicato.
L'audio effimero viene convertito in testo e aggiunto alla bozza frontend;
non attraversa i provider agentici né modifica le sessioni. Vedere
[dettatura](dictation.md) per installazione, limiti e protocollo pubblico.

L'avviso CPU segue ADR 018: un timer host campiona ogni 30 secondi i soli
contatori CPU aggregati, pubblicando percentuale e saturazione prolungata in un
JSON privato validato dal backend. La UI mostra il banner soltanto in fase
critica. CPU e disco possono essere rimisurati tramite un socket Unix dedicato
opt-in: le POST richiedono ruolo operator/admin, CSRF e rate limit. Il bridge
esegue solo collector fissati server-side, senza shell o comandi client; non
amplia i mount del backend a `/proc` o Docker.

ADR 020 aggiunge un'azione amministrativa distinta dal monitor degli orfani:
un'identità opaca opzionale nel contratto v3 lega lo scope osservato alla sua
attivazione. Il socket di controllo rivalida live tmux/systemd prima di un
arresto di gruppo esplicito; il backend rimane senza accesso al bus systemd o
`/proc`. Il monitor non esegue pulizia automatica. La UI richiede conferma e
mostra “arresto richiesto” fino alla verifica della fotografia successiva.
## Inventario spazio e conservazione

La vista amministrativa Spazio e archiviazione segue [ADR 019](adr/019-storage-inventory.md): collector host e snapshot sanitizzato, backend in sola lettura, regole e recupero dei materiali nelle applicazioni proprietarie.

### Registro delle sessioni da recuperare

`recoverable_sessions` conserva le sessioni osservate fino a chiusura o
archiviazione esplicita da MAC, ripresa riuscita o rimozione del riferimento.
Un task del backend osserva tmux ogni cinque secondi anche senza browser aperti;
creazione, ripresa e rinomina aggiornano subito il registro. Il menu distingue
le sessioni attive dalle interrotte. La coppia id tmux/data di creazione separa
le incarnazioni quando il server riutilizza gli id numerici.

Sono persistiti soltanto nome, directory, profilo conservativo, ultima presenza
e UUID della conversazione Codex/Claude quando disponibile dal collector già
abilitato. L'UUID conosciuto resta valido se una raccolta successiva non lo
contiene. Una scomparsa non dimostra OOM: anche uscita dal CLI o chiusura esterna
restano recuperabili. Non è possibile ricostruire sessioni già scomparse prima
dell'attivazione del registro o mai osservate dal backend.

Osservazioni e mutazioni del ciclo di vita sono serializzate nel processo del
backend. Il recupero ricontrolla presenza, allowlist directory e profilo e usa
lo stesso launcher server-side dell'archivio. Le voci attive non possono essere
riprese o rimosse. Un lancio rifiutato conserva il riferimento; il successo
crea una nuova sessione e sostituisce la vecchia voce. Come per l'archivio, il
successo del launcher non garantisce che il CLI resti vivo: il monitor registra
anche l'eventuale nuova interruzione. Le conversazioni e i processi non vengono
salvati dal registro. Il recupero ricrea il pane principale; non ricostruisce
layout, pane aggiuntivi o processi in memoria.
