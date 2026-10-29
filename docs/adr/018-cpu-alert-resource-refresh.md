# ADR 018 — Avviso CPU e aggiornamento manuale delle risorse

## Stato

Accettata.

## Decisione

Un timer host ogni 30 secondi legge soltanto i contatori aggregati di
`/proc/stat`. L'utilizzo è la differenza dei contatori occupati rispetto al
totale: idle e iowait sono esclusi, guest non è contato due volte. Non è la
load average, che può aumentare anche per attese I/O.

Il collector conserva un cursore privato `0600` e scrive atomicamente
`.mobile-agent-console/cpu-load.json`, anch'esso `0600`. Il banner si attiva
quando le medie degli intervalli consecutivi restano almeno al 90% per 60
secondi; si disattiva all'80% o meno. Le impostazioni host
`MAC_CPU_LOAD_CRITICAL_PERCENT`, `MAC_CPU_LOAD_RECOVERY_PERCENT` e
`MAC_CPU_LOAD_CRITICAL_SECONDS` consentono di modificare queste soglie.
Intervalli superiori a 90 secondi, reset dei contatori e variazioni del numero
di CPU azzerano la continuità. Non si ricostruiscono periodi non osservati.

Il backend legge solo il derivato validato da `GET /api/v1/cpu-load`:
percentuale complessiva, numero CPU logiche, timestamp e flag dell'alert.
Nessun processo, percorso o comando. Un file assente, non valido, troppo grande,
scaduto oltre 120 secondi o oltre 30 secondi nel futuro produce `null`.
La PWA legge ogni 30 secondi, sospendendo il polling della dashboard nelle
viste Host/Budget, come per il disco. In condizioni normali o non accertate il
banner CPU è assente; l'assenza non certifica che il monitor sia funzionante.

Entrambi i banner offrono un refresh esplicito a operator/admin quando è
abilitato l'overlay `compose.resource-alerts.yaml`. Le POST autenticate con CSRF
usano un socket Unix dedicato con protocollo chiuso `cpu`/`disk`, riusando la
preparazione ACL di ADR 009. Il bridge host invoca solo i due collector tramite
argv fissi, senza shell, senza rete, con timeout; nessun path o comando proviene
dal client. La CPU usa un lock condiviso con il timer per proteggere il cursore;
il disco scrive su temporanei univoci per evitare collisioni con il timer orario.
Il backend non riceve `/proc`, socket Docker o credenziali host.

Il refresh CPU produce una misura disponibile (campione di un secondo quando
manca un intervallo valido), mantenendo comunque l'accumulo richiesto per
l'alert: il pulsante non converte un picco isolato in saturazione prolungata.
Ogni client ha un limite condiviso di 6 refresh al minuto; il socket limita
anche concorrenza e burst globali. Errore o timeout producono 503/504 senza
dettagli host; la UI mantiene il dato precedente e mostra l'errore. Il risultato
della POST aggiorna direttamente il banner, scartando GET precedenti.

## Installazione e rollback

Installare le unit `mobile-agent-console-cpu-load.{service,timer}` e
`mobile-agent-console-resource-refresh.{socket,@.service}` nel manager systemd
utente. Il file environment usa gli stessi `MAC_INSTALL_DIR` e
`MAC_WORKSPACE_ROOT` del timer disco. Abilitare il timer CPU e il socket refresh;
aggiungere l'overlay Compose e ricreare solo backend/web dalla directory stabile
del repository. Non ricreare il runtime tmux.

Disabilitare timer/socket e rimuovere l'overlay arresta raccolta e refresh.
Un backend aggiornato senza collector restituisce `null` e non mostra alert CPU;
il controllo disco orario resta indipendente. Non sono previste notifiche push.
