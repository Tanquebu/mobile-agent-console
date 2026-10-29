# ADR 019 — Arresto esplicito degli scope tmux orfani

## Stato

Accettata.

## Contesto

ADR 013 rileva gli scope sopravvissuti al pane, ma non offre azioni. La vista
Host deve permettere all'amministratore di fermare un gruppo confermato orfano.
Un PID mostrato in una fotografia può essere riutilizzato: non è sufficiente
per autorizzare un `kill`, né deve diventare un target di segnale diretto.

## Decisione

Il monitor conserva il proprio ruolo osservativo. Un controllo separato,
opt-in con `compose.orphan-control.yaml`, usa un socket Unix e una user unit
dedicati. Il backend non riceve `/proc`, bus systemd o nuovi comandi tmux.

Il derivato del monitor aggiunge, solo con `MAC_ORPHAN_CONTROL_ENABLED=true`
nell'environment host, `control_id`: SHA-256 dell'identificativo completo dello
scope e del suo timestamp monotono di attivazione. È un'identità opaca, non una
capability. UUID/nome dell'unit e path cgroup non attraversano il boundary.
Il campo è opzionale nel contratto v3; snapshot precedenti restano leggibili,
ma non permettono la terminazione. Il backend aggiornato va pubblicato prima
di abilitare questo campo nel collector host.

La POST admin-only richiede CSRF, identità e `confirmed=true`, con limite di
3 richieste/minuto/client. Il browser chiede conferma esplicita indicando pane
PID e ultimo numero di processi; l'azione riguarda l'intero gruppo. La
richiesta non contiene mai nomi unit, segnali o comandi.

Il controller host risolve di nuovo lo scope tra i soli `tmux-spawn-UUID.scope`,
verificando descrizione canonica, identità, stato attivo, cgroup coerente e
almeno 300 secondi di età. Rifiuta candidati duplicati o non verificabili.
Interroga live tmux: rifiuta il PID originario ancora presente e qualsiasi
scope contenente un pane attivo, il server tmux o il controller stesso, anche
in un cgroup discendente. Letture `/proc` non disponibili falliscono chiuse.
Subito prima dell'azione ricontrolla identità e cgroup della singola unit.

L'unica mutazione è `systemctl --user --no-block stop -- <unit-risolta>`, ad
argv, `shell=False`: systemd gestisce tutti i processi e i tempi di arresto
dello scope. Non esiste un'API di kill generica. L'esito positivo significa
**arresto richiesto**, non gruppo già scomparso. Il derivato viene aggiornato e
la UI rilegge Host; un gruppo in arresto può restare visibile fino al controllo
successivo. Non è prevista pulizia automatica, né terminazione di tutte le
righe con un singolo pulsante.

La unit di controllo omette i mount namespace per lo stesso limite AppArmor
che interessa l'helper ADR 013: deve collegarsi a tmux e al bus systemd utente.
Conserva utente non-root, AF_UNIX, NoNewPrivileges, restrizioni namespace,
timeout e limiti socket. Il collector on-demand mantiene il proprio hardening.

## Limiti e rollback

Il controllo riduce il rischio di fotografia obsoleta/PID riutilizzato, ma tmux
e systemd non offrono una transazione atomica condivisa: resta una piccola
finestra tra verifica live e arresto. Processi sopravvissuti possono conservare
lavoro utile: per questo la conferma riguarda tutti i discendenti ed è manuale.

Per disabilitare: spegnere il socket, rimuovere l'overlay e il flag host.
Prima di ripristinare un backend precedente disabilitare il campo opaco nel
monitor e rigenerare il derivato. Il monitor continua a funzionare in sola
lettura; nessun runtime tmux va ricreato durante il deploy.
