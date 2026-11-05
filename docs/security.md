# Sicurezza e threat model

## Asset e confini

Asset principali: accesso alla shell dell'utente, sorgenti e segreti nei
workspace, input/output terminale, token e audit. I confini sono browser ↔
FastAPI, FastAPI ↔ tmux e host ↔ rete Tailscale.

## Minacce principali e controlli

| Minaccia | Controllo presente / previsto |
|---|---|
| Esposizione Internet | bind `127.0.0.1` o IP 100.x esplicito; porta host 8081; firewall |
| Accesso non autorizzato | password runtime, sessione firmata HttpOnly con scadenza |
| CSRF / furto token | SameSite strict, CSRF in memoria e Origin check |
| Command injection | argv, `shell=False`, operazioni tipizzate, regex sessioni/pane |
| Input interpretato da tmux | `load-buffer -` + `paste-buffer`; tasti su endpoint separato |
| Path traversal | nessun path dal client nello slice; poi resolve + `is_relative_to` allowlist |
| Anteprime da path esterni | `MAC_PREVIEW_ROOTS` opt-in, mount read-only separato, risoluzione canonica e symlink confinati; nessuna directory/upload/download sulla root esterna |
| HTML malevolo in anteprima | mai servito inline same-origin; resa via `srcdoc` in iframe sandbox senza permessi, CSP `default-src 'none'`, niente referrer, form o base URL |
| Upload malevoli | nomi fisici UUID, tipi e signature allowlist, limite dimensione, nessuna estrazione archivi; anteprime immagine generate da Pillow in modo best-effort (eccezioni di decodifica non bloccano l'upload, semplicemente non producono thumbnail) |
| Abuso risorse | limiti payload; rate limit in memoria separati per login e mutazioni; quota aggregata di byte allegati per sessione oltre al limite per singolo file |
| WebSocket hijacking | cookie autenticato e Origin allowlist; nessun token nell'URL |
| Leakage | niente output/prompt nell'audit; notifiche senza contenuto di default |
| Audit sensibile o eccessivo | solo metadati tipizzati; esclusi body, query, IP, prompt, output, filename e operazioni terminali ad alta frequenza |
| Privilege escalation | servizio non-root, stesso utente proprietario del socket tmux |
| Confused deputy | ruoli ricontrollati dal database, permessi espliciti per operazioni mutative |
| Snapshot manipolati | file UUID mode 0600, schema validato, path nuovamente sottoposti ad allowlist e soli comandi resume costanti |
| Archivio manipolato | directory ricontrollata contro l'allowlist e profilo server-side prima del rilancio |
| Riepilogo archivio sensibile o malevolo | file riservato UTF-8 con limite stretto, non esposto tra gli artefatti; anteprima modificabile e conferma esplicita prima della persistenza |
| Database locale | path privato nel workspace, nessun prompt/output/segreto, migrazioni versionate |
| Backup manipolati | checksum archivio e file, manifest con path chiusi, restore offline e riservato all'operatore host |
| Quote provider sensibili | collector host-side, output JSON sanitizzato; credenziali e transcript non montati nel backend |
| Storico quote e consumo per sessione | JSONL append-only `0600` con ritenzione 14 giorni; solo l'aggiornamento forzato genera traffico verso il provider, dietro autenticazione admin e rate limit dedicato |
| Ricognizione host | collector one-shot via socket Unix 0660; nessun mount di `/proc`, `/sys` o Docker, nessuna porta TCP e nessuna API nello spike |
| Cronologia Claude | opt-in esplicito, derivato `0600`, soli messaggi testuali, limiti/staleness e endpoint autenticato |
| Classificazione agenti | sole ultime righe in memoria, risposta con stato tipizzato; nessun output persistito, restituito o inserito nell'audit |
| Password account | solo hash Argon2id nel database; secret usato esclusivamente per bootstrap iniziale |
| Web Push abusata | chiave privata VAPID `0600` generata/persistita lato server, mai esposta al client (solo la pubblica); payload push senza output/prompt, stesso invariante delle notifiche locali; subscription rimosse automaticamente se il push service segnala 404/410 |

I nomi sessione inseriti in creazione o rinomina sono normalizzati NFC e
limitati a lettere/numeri Unicode, `_`, `-` e spazi singoli. Anche quando
contengono caratteri non ASCII restano argomenti argv separati e dati di
display: tutte le operazioni su sessioni esistenti continuano a usare soltanto
l'id tmux numerico validato lato server.

## Rischi residui del vertical slice

L'account amministratore persistente resta single-user in questa fase; ruoli e
gestione account applicano `admin`, `operator` e `viewer`. Nessun segreto entra nel bundle o nelle immagini: Compose
monta file ignorati da Git. tmux eredita l'autorità dell'utente Linux, quindi la
compromissione del backend equivale alla compromissione di quell'utente.

## Deployment

Non eseguire come root e non fare bind su wildcard. Preferire:

```bash
tailscale serve --bg http://127.0.0.1:8081
```

La policy Tailscale deve limitare utenti/dispositivi; l'applicazione mantiene
comunque autenticazione propria. Verificare con `ss -ltnp` che la porta ascolti
solo su loopback o sull'IP Tailscale.

Con il bind diretto sull'IP Tailscale (alternativa sopra), nginx può
comunque terminare TLS con un certificato reale (`tailscale cert`) invece di
restare in `http://`: le API `Notification`/`ServiceWorker` del browser
richiedono un contesto sicuro indipendentemente dalla cifratura di trasporto
già fornita da Tailscale. Vedi ADR 008 e `deploy/tailscale/README.md`.

Per un repository pubblico: `.secrets/`, `.env`, immagini e log non devono mai
contenere credenziali. Usare secret scanning in CI e ruotare immediatamente
qualsiasi valore accidentalmente pubblicato; rimuoverlo dalla cronologia non è
sufficiente a renderlo nuovamente sicuro.

Gli snapshot di riavvio non contengono output del terminale, environment,
segreti, PID o comandi arbitrari. Nome e directory vengono ricontrollati al
ripristino; Codex e Claude sono rilanciati soltanto verso il picker di resume
con stringhe definite dal server. La directory `.agent-snapshots` deve restare
su storage persistente e non essere versionata.

La modalità host-tmux (ADR 005) amplia l'autorità del backend: il container
si collega al socket tmux di default dell'utente host, quindi una sua
compromissione permette di leggere e comandare **tutte** le sessioni tmux di
quell'utente — esecuzione arbitraria come l'utente host. Il rischio coincide
con quello residuo già dichiarato sopra, ma senza la mitigazione del socket
dedicato: è accettato deliberatamente per un deployment single-user su rete
Tailscale privata. Contromisure obbligatorie: attivazione solo tramite
opt-in esplicito (`COMPOSE_FILE` + `MAC_TMUX_SOCKET_FILE`, mai default
silenziosi), backend con lo stesso UID/GID dell'utente proprietario del
socket, verifica del socket e del server all'avvio (log + campo `tmux` in
`/health`), e divieto per il backend di avviare il server tmux (altrimenti
il server partirebbe dentro il container in modo silenzioso). I tre
controlli di autenticazione e il bind loopback/Tailscale restano invariati
e diventano più critici. Le user unit Compose non usano `PrivateTmp`, così
il socket host in `/tmp/tmux-$UID` resta quello reale dell'utente.

Le root esterne citate nei blocchi degli agenti non ampliano
`MAC_ALLOWED_ROOTS`: `MAC_PREVIEW_ROOTS` autorizza soltanto metadata e
anteprima dei media ammessi. La regex nel browser non è una capability: ogni
path viene ricontrollato dal backend. Una root configurata rende comunque
leggibili agli utenti autenticati tutti i file di tipo supportato al suo
interno; va quindi mantenuta minima, montata read-only e mai impostata a `/`
(ADR 014).

Il cookie v2 include l'username nel payload firmato. Ogni richiesta
ricontrolla nel database che l'account esista e sia attivo: disabilitare un
utente revoca quindi anche cookie già emessi. `viewer` può consultare output,
directory e download; `operator` aggiunge le mutazioni sulle sessioni;
`admin` gestisce gli account. L'ultimo amministratore attivo non può essere
disabilitato.

Creazione, elenco, download ed eliminazione dei backup sono riservati agli
amministratori e le mutazioni entrano nell'audit. I backup contengono hash
password e metadati applicativi: devono quindi restare con permessi `0600` e,
se copiati fuori dalla VPS, su storage cifrato. Il contenuto dei file allegati
(con TTL) non è incluso; i loro metadati (nome, tipo, dimensione, path) vivono
nel database insieme a utenti/archivi/audit e rientrano quindi nel backup del
database, con lo stesso TTL di scadenza dei file corrispondenti. Il restore
non è esposto via HTTP e deve essere eseguito con backend fermo.

Il collector quote invoca soltanto i due path di script fissati nella user unit,
con argv e timeout, senza `shell=True` e senza `--fresh`; prova prima la forma
strutturata `--json` e ricade sul parsing testuale storico quando lo script non
la offre. Nel file condiviso finiscono provider, percentuali, reset, timestamp
ed eventuali errori troncati: mai token, header HTTP o contenuti dei transcript.
Il file usa permessi `0600`. L'epoch di reset della fotografia istantanea è un
intero non negativo opzionale, nuovamente validato dal backend; non viene
ricavato dal testo libero `detail` né amplia il boundary già autorizzato per le
quote.

Lo stesso collector appende ogni campione a `provider-rate-limits-history.jsonl`
(ADR 010), con lo stesso timestamp/percentuali/reset del file di stato e una
marcatura `stale` quando la sorgente non è stata aggiornata di recente. Il file
è `0600`, non registra mai token o header, deduplica i campioni identici
consecutivi (una sorgente ferma non produce righe) e ruota mantenendo una
ritenzione di 14 giorni. Il backend lo legge in sola lettura, esattamente come
lo snapshot istantaneo. L'unica operazione che genera traffico verso il
provider è l'aggiornamento forzato (`POST /api/v1/provider-rate-limits/refresh`):
è opt-in (`404` se disattivato), riservata agli amministratori e protetta da un
rate limit dedicato distinto da quello di login/mutazioni, con `429` oltre
soglia e `503`/`504` per collector non disponibile o in timeout, senza mai
propagare dettagli grezzi del collector nella risposta.

Il boundary di osservabilità host (ADR 009) è opt-in e usa socket activation
systemd con `Accept=yes`: ogni richiesta crea un processo one-shot confinato a
`AF_UNIX`. La directory del socket è `0750`, il socket è `0660` e l'accesso del
backend usa ACL POSIX nominali per i soli UID host autorizzati, mai permessi
world-writable. Il gruppo proprietario non ha accesso effettivo. L'overlay
monta soltanto quella directory in read-only;
vietati `/proc`, `/sys` e `/var/run/docker.sock`. Il client impone timeout,
limite di risposta e JSON object envelope senza propagare errori grezzi. HO-02
raccoglie solo su richiesta. HO-03 espone la fotografia solo con feature flag
opt-in, tramite GET admin-only e rate limit in memoria separato: viewer e
operator ricevono `403`, socket/risposta invalida `503` e timeout `504` con
codici stabili che non includono dettagli del collector. Il payload viene
validato integralmente con il contratto v1 e non entra in log, audit, database,
`/health` o metriche. La vista HO-04 è montata soltanto per admin+flag, non
effettua polling, sospende i polling dashboard mentre è aperta e scarta
risposte obsolete o successive all'unmount; un errore di refresh conserva i
dati validi marcandoli stale. L'export della vista serializza esattamente quel
payload già validato e sanitizzato, senza fetch, arricchimenti o persistenza
aggiuntivi. La copia negli appunti o la selezione manuale sono azioni esplicite
dell'admin. Resta il rischio residuo di condividere volontariamente anche dati
operativi minimizzati con destinatari o applicazioni non fidati: la UI lo
descrive come snapshot sanitizzato, ma non può controllarne l'uso dopo la copia.
In rootless Docker o
con user namespace remapping l'UID host mappato viene rilevato con un file probe
isolato e salvato solo nell'environment privato; un mapping errato deve fallire
chiuso. Il gate verifica ACL e connect reale in ogni modalità.

La unit collector viene eseguita dal manager user, parte con capability
effettive/permesse/ambienti nulle e abilita filesystem/home protetti in
lettura, protezioni cgroup e tunable kernel, restrizioni namespace, realtime,
SUID/SGID e IPC, architettura syscall nativa, sola `AF_UNIX` e umask `0077`. Non usa
`ProtectProc`/`ProcSubset` perché il suo compito richiede le viste host
minimizzate di `/proc`; il backend continua a non montarle. Non vengono
impostate `CapabilityBoundingSet`, `AmbientCapabilities` o `IPAddressDeny`:
nei manager user rootless le prime possono fallire con `218/CAPABILITIES` e
l'ultima è ignorata. Per lo stesso motivo non vengono dichiarate
`PrivateDevices`, `ProtectClock`, `ProtectKernelLogs` o
`ProtectKernelModules`; `ProtectHostname` richiederebbe un namespace UTS che
il manager può ignorare. La prepare mantiene sola `AF_UNIX` e le restrizioni non
basate su mount namespace. Socket e directory usano `0660`/`0750`, massimo 16 connessioni
e trigger limitato; nessuna unit imposta o richiede root.

La oneshot che prepara le ACL usa `DefaultDependencies=no` per essere completata
prima del bind della user socket senza introdurre un ciclo attraverso
`basic.target`/`sockets.target`. Non applica un mount namespace filesystem:
nelle user unit questo renderebbe non rappresentabili gli UID subordinati e
farebbe fallire `setfacl`. Per lo stesso motivo non usa `PrivateTmp`. Il rischio
residuo è che la breve oneshot conservi la visibilità di filesystem e home
dell'utente; viene contenuto usando un path costante sotto `%t`, uno script di
installazione fidato, ACL dichiarative, timeout dei subprocess e un gate
runtime fail-closed. Restano `NoNewPrivileges`, `RestrictNamespaces`,
`RestrictSUIDSGID`, `RestrictAddressFamilies=AF_UNIX`, umask `0077` e nessuna
identità privilegiata. Collector e socket conservano l'hardening filesystem.

Il collector host observability legge soltanto `meminfo`, `loadavg`, `uptime`, statistiche e fd
dei processi, tabelle TCP e filesystem configurati. Non legge cmdline,
environment o working directory. IP e indirizzi diventano scope tipizzati;
path e nomi reali dei container restano nella configurazione privata `0600`.
Docker è opt-in e invocato con `/usr/bin/docker ps -a --format ...`, argv fisso,
`shell=False`, timeout due secondi, `stderr` scartato e output massimo 64 KiB
applicato mentre il subprocess è in esecuzione; record malformati falliscono
chiuso. Il timeout copre anche l'attesa dopo EOF di stdout: il processo viene
terminato e reaped, evitando sia attese fuori bound sia zombie. La configurazione è aperta componente per componente senza seguire
symlink, richiede mode esatto `0600` e viene letta dallo stesso file descriptor
con limite e confronto dei metadati pre/post per rilevare sostituzioni in race.
La risposta è limitata a 128 KiB e la unit a cinque secondi. Un errore parziale
produce `unknown` nel solo componente coinvolto e non viene trasformato in
`ok`; il contratto completo e i limiti sono in
`docs/contracts/host-observability-v1.md` e
`docs/contracts/host-observability-v2.md` e
`docs/contracts/host-observability-v3.md`. La v2 aggiunge un campione locale e
limitato dei contatori swap e policy private per porta/scope e aggregati
count/RSS. Il payload espone solo delta, esito policy e scope normalizzati:
nessuna soglia privata, attestazione firewall, raggiungibilità presunta, sonda
esterna, API cloud o credenziale attraversa il boundary. Backend e frontend
accettano v1/v2/v3 durante il rollout; versioni future, forme miste e campi extra
falliscono chiuso senza essere loggati.

La v3 riceve da un helper host i soli contatori aggregati degli scope tmux il
cui PID pane non compare più fra i pane attivi. Il file intermedio è `0600`,
atomico e soggetto a scadenza; UUID scope, nomi sessione, command line,
environment e cwd restano sull'host. La unit usa esclusivamente argv fissi con
`shell=False`, timeout e output limitato e non possiede alcuna azione di kill.

Il collector dello stato sessioni legge processi e transcript esclusivamente
sull'host. Il file atomico risultante contiene solo identificatore numerico
tmux, provider e modalità permessi normalizzata. Percorsi dei transcript,
prompt, risposte e argomenti dei processi non sono serializzati né esposti
dall'API; il backend non riceve accesso a `/proc`, `~/.codex` o `~/.claude`.
La cache context Claude contiene soltanto session UUID, percentuale, capienza,
timestamp e pane tmux; i file sono `0600`. Il collector pubblica al backend
soltanto la percentuale normalizzata `0..100`.

Il collector del consumo per sessione (ADR 010) enumera i transcript per tempo
di modifica, inclusi quelli dei subagent, e non parte dai pane tmux: è la
scelta che rende osservabile anche il consumo headless. Attraversano il
boundary soltanto identificativo di sessione del provider, id di sessione tmux
quando esiste una mappatura viva, nome del progetto come ultimo segmento del
percorso, modello, origine (`mac`/`headless`), marcatore di subagent e conteggi
di token aggregati per intervallo di cinque minuti. Non attraversano il
boundary, in nessuna forma: prompt, risposte, ragionamenti, nomi e argomenti
degli strumenti, percorsi dei transcript, PID, working directory completa,
hostname, username, credenziali o header HTTP. Il file dei cursori di lettura
incrementale (percorso, inode, offset) è stato interno del collector e non
viene mai pubblicato. Il file storico risultante,
`session-usage-history.jsonl`, è `0600` e letto dal backend in sola lettura
con la stessa validazione Pydantic degli altri file di stato; una riga
malformata viene scartata senza mai far fallire la lettura.

La cronologia Claude è una deliberata estensione del dato esposto: quando
abilitata, il collector host legge il transcript e copia nel workspace
persistente soltanto testo `user`/`assistant`, UUID e timestamp. Esclude
thinking, tool use/result, allegati, record meta e sidechain; limita la sorgente
a 16 MiB, ogni messaggio a 32 KiB, ogni sessione a 500 messaggi e il file
complessivo a 1,5 MiB. Il backend rifiuta file oltre 2 MiB, record non conformi
e raccolte più vecchie di 30 secondi. Il file e la scrittura temporanea sono
`0600`; prompt e risposte restano esclusi da log, audit e database.

Il default è `MAC_CLAUDE_HISTORY_ENABLED=false`. Spegnere il flag rimuove
l'endpoint e la UI ripiega sul live senza modificare WebSocket o tmux; fermare
il timer elimina inoltre nuove copie persistenti. Il file derivato esistente
va rimosso manualmente se si vuole cancellarne i contenuti.

Il collector dell'orchestratore usa URL, header e token configurati solo nel
file environment privato e li invia a un endpoint read-only. L'endpoint deve
usare HTTPS, salvo quando è strettamente su loopback. Il collector convalida e
riscrive il contratto prima della condivisione con il backend; il file
risultante contiene solo identificatori opachi, stato e metadati di scheduling.
URL, header, token, prompt, path, pane, checkpoint ed errori grezzi non sono
serializzati né montati.

L'endpoint degli stati agentici è autenticato e restituisce soltanto session id,
provider, stato e descrizione fissa. I frammenti di terminale usati dalle
euristiche non lasciano il backend e vengono sostituiti a ogni polling. I
pattern non devono mai essere inclusi nei log insieme alle righe corrispondenti.

Gli artefatti prodotti dall'agente sono serviti solo da dentro
`MAC_ARTIFACTS_ROOT/<session_id>/`: il backend non si fida di alcun path
stampato nel terminale né apre altre directory, e la lista/il download
rivalidano nome file e tipo by-signature (immagini, PDF, testo, MP4, MP3, M4A e WAV (firma RIFF/WAVE)) a
ogni accesso, indipendentemente da cosa sia stato scritto lì. Il
rischio residuo è che l'agente (se istruito, deliberatamente o per prompt
injection) copi lì un file non voluto — stesso modello di fiducia già accettato
per gli allegati M2A, qui invertito. La pulizia è legata al ciclo di vita della
sessione (archiviazione/terminazione), non a un TTL: la cartella si popola solo
per consegna deliberata, non per cattura automatica di tutto ciò che l'agente
tocca.

Quando il client specifica un pane, il backend accetta soltanto un id numerico
e verifica tramite tmux che appartenga alla sessione indicata prima di usarlo
per capture, input, tasti o resize. Questo impedisce di usare una sessione
autorizzata come tramite verso un pane arbitrario dello stesso server.

L'editor Markdown consente agli operatori/amministratori di sostituire file
`.md` e `.markdown` esistenti nelle sole `MAC_ALLOWED_ROOTS`, con CSRF e rate
limit delle mutazioni. Le root di anteprima esterne restano read-only. Il
contenuto UTF-8 (massimo 256 KiB, niente NUL) non entra nell'audit; si registra
solo la route e l'esito. Le directory canoniche e il file sono aperti tramite
descriptor senza seguire symlink dopo l'autorizzazione; file speciali e hard
link sono rifiutati. Il salvataggio sostituisce atomicamente un temporaneo
nella stessa directory, mantenendo i bit di accesso e senza file parziali.
Una revisione di contenuto e metadati, verificata anche prima del rename,
rifiuta modifiche concorrenti con HTTP 409; le scritture API sono serializzate.
Resta una piccola finestra tra l'ultima verifica e il rename per processi host
che non partecipano al lock. Il rename crea un nuovo inode di proprietà del
backend: ACL estese e attributi non sono conservati. Non è un editor per file
con ownership/ACL speciali. La bozza rimane solo in memoria nel browser;
chiusura con modifiche e abbandono della pagina chiedono conferma.

La cronologia Codex estende lo stesso boundary opt-in della cronologia Claude
(ADR 007): collector host, derivato `0600`, limiti di dimensione e freschezza,
endpoint autenticato e verifica del pane nella sessione. Espone soltanto i
messaggi testuali della conversazione; esclude ragionamenti, tool input/output,
istruzioni system/developer e contesto iniettato. I transcript originali e
`/proc` restano accessibili esclusivamente dal collector host. Il flag
`MAC_CODEX_HISTORY_ENABLED` è disattivato di default.

Gli allegati Opus (`.opus` e `.ogg`) sono ammessi solo con pagina iniziale Ogg
BOS e pacchetto `OpusHead` riconosciuti (RFC 7845); il MIME è normalizzato a
`audio/ogg`. L'estensione o il tipo dichiarato dal browser non bastano.
Le anteprime degli allegati audio sono autenticate, isolate per sessione,
ricontrollano la firma e supportano Range con `nosniff`. Anche directory e
artefatti usano lo stesso riconoscimento; altri codec Ogg restano esclusi.

Gli allegati M4A (`.m4a`, dichiarati `audio/mp4`, `audio/x-m4a` o `audio/m4a`)
richiedono un box `ftyp` con brand `M4A ` oppure uno dei brand MP4 generici
usati dai registratori Android (`isom`, `mp42`...); il MIME è normalizzato a
`audio/mp4`. MOV e altri container restano rifiutati. Per artefatti e
directory, dove manca un tipo dichiarato, vale solo il brand `M4A `.

La dettatura locale (ADR 017) richiede ruolo operator/admin e CSRF, limita
upload a 10 MiB, durata a 60 secondi più tolleranza encoder di un secondo e
frequenza a 6/minuto/client. Una sola trascrizione concorrente; worker
non-root, rete assente, filesystem read-only, tmpfs limitato e limiti CPU/RAM/PID.
FFmpeg e Whisper sono invocati con argv fissi, senza shell e con timeout;
l'audio non può scegliere path, modello o opzioni di esecuzione. Il worker
non monta workspace, tmux, credenziali o Docker. Audio e trascrizione non sono
registrati nel database, negli allegati o nei log. I temporanei sono rimossi
anche su errore. L'audio rimane nel browser fino a successo o annullamento;
un risultato tardivo non cambia la bozza di un'altra sessione. La risposta
è sempre testo semplice modificabile, mai input automatico al terminale.

Lo streaming di avanzamento della dettatura conserva autenticazione, CSRF e
limiti dell'endpoint binario. Sono inoltrati solo fase e percentuali intere
validate (0–100), oltre al risultato finale; stderr grezzo viene scartato.
Il protocollo Unix ammette al massimo 128 frame limitati; timeout globale e
lock rimangono attivi durante lo stream. La chiusura del generatore HTTP
chiude il socket, cancella il subprocess e libera il lock. Nessun identificatore
di job o endpoint di polling espone trascrizioni tra utenti.

Il collector CPU (ADR 018) legge soltanto `/proc/stat`: nessun PID, cmdline,
working directory o dato di sessione. Cursore e snapshot sono `0600`; soltanto
percentuale, numero di CPU logiche, timestamp e stato critico attraversano il
boundary. Il refresh CPU/disco è opt-in e passa da un socket Unix con le ACL di
ADR 009, separato dai collector già esistenti. Richiede operator/admin, CSRF e
6 richieste/minuto per client. Il bridge accetta esclusivamente `cpu` o `disk`,
invoca argv fissi con `shell=False`, timeout e stdout/stderr scartati; la
risposta contiene solo un esito booleano. Nessun comando, path o parametro di
soglia è controllabile dal browser. La unit non ha accesso alla rete.

L'arresto degli orfani (ADR 020) è un boundary separato e opt-in. Soltanto gli
admin, con CSRF e conferma esplicita, possono richiedere l'arresto di uno scope.
L'identità opaca lega unit e istante di attivazione e impedisce di riusare una
fotografia per un altro gruppo con lo stesso PID. Il controller risolve unit
canoniche soltanto sull'host, verifica età/stato/cgroup e protegge tutti i pane
vivi e il server tmux. Dati assenti o incoerenti bloccano l'azione. Il target di
`systemctl stop` è risolto server-side; il PID del browser non è mai passato a
`kill`. Nessun segnale, nome unit o comando è accettato dal client. Esito ed
endpoint sono auditati dal normale middleware; il body non viene registrato.
L’inventario spazio (ADR 019) non espone comandi né percorsi selezionabili. Il collector legge processi e directory solo sull’host, esportando nomi progetto e contatori minimizzati. Il backend riceve uno snapshot limitato a 1 MiB, validato con schema chiuso e riservato agli amministratori. Nessun mount aggiuntivo dei progetti o accesso ai database applicativi; assenza di evidenze di attività non equivale ad autorizzazione a cancellare.

Il registro `recoverable_sessions` amplia i metadati persistenti ai terminali
osservati, inclusi quelli creati esternamente: nome, directory, profilo,
identità tmux/data creazione, ultima presenza e UUID conversazione opzionale.
Questi dati entrano nei backup SQLite; nessun output o prompt viene copiato.
Lettura autenticata, ripresa/rimozione operator/admin con CSRF e conferma,
rate limit e audit ordinari. Il recupero riconvalida le root consentite e non
ripristina automaticamente profili con bypass dei permessi. Rimuovere una voce
non cancella la conversazione del provider né i file del progetto.
