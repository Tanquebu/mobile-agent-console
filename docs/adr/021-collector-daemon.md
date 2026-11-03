# ADR 021 — Demone unico per i collector ad alta frequenza

## Stato

Accettata.

## Contesto

I collector host-side girano come unit `Type=oneshot` lanciate da timer. Tre di
loro (`claude-history`, `codex-history`, `provider-session-states`) ripartono
ogni cinque secondi, circa 15.000 volte al giorno ciascuno. Ogni avvio paga
l'interprete, gli import e la unit systemd, poi ricostruisce tutto da zero:
`claude-history` rilegge fino a 16 MiB di coda e decodifica ogni riga JSON di
ogni transcript associato, quasi sempre per scoprire che non è cambiato nulla.
Sull'host di riferimento (2 vCPU) i tre costavano circa 1,3 s di CPU ogni
cinque secondi e producevano, con gli altri timer, circa 150.000 righe di
journal al giorno (`PERF-COLL-01` in `docs/backlog.md`).

## Decisione

1. **Un processo persistente** (`deploy/collector-daemon.py`, unit
   `mobile-agent-console-collector-daemon.service`) ospita i tre collector,
   ciascuno in un proprio thread con ciclo a 5 s. Il demone chiama le stesse
   funzioni `collect()` e di scrittura degli script oneshot, che restano
   utilizzabili da soli: **il contratto dei file non cambia** (stessi path,
   campi, `collected_at`, scrittura atomica e modo `0600`).
2. **Lettura incrementale.** I normalizzatori dei transcript sono divisi in
   `parse_line` (una riga, nessuna dipendenza dalle altre) e `assemble`
   (finestra, limiti, `pending`). `IncrementalTranscriptCache` ricorda per
   ogni file inode, dimensione, `mtime_ns` e le voci compatte delle righe già
   lette: su un append analizza solo i byte nuovi, su riscrittura, troncamento
   o cambio di inode ricostruisce. La finestra degli ultimi 16 MiB e il
   comportamento su righe parziali e separatori Unicode restano identici a
   `normalize_transcript`. File piccoli (cache del contesto, coda dei
   transcript per lo stato permessi) passano da una `StatCache` per
   `(dispositivo, inode, dimensione, mtime_ns)`. Le cache non sono condivise
   fra thread e hanno un tetto LRU.
3. **Scrittura solo se serve:** il file si riscrive quando il contenuto (senza
   `collected_at`) cambia, oppure ogni 10 s, così la cronologia resta entro i
   30 s di freschezza richiesti dal backend.
4. **Isolamento dei guasti e liveness.** Un'eccezione in un collector non
   ferma gli altri; un giro oltre 60 s è segnalato una volta, oltre 300 s il
   demone esce e systemd lo riavvia. La unit è `Type=notify` con
   `WatchdogSec=60`: `READY=1` dopo il primo giro di ogni collector,
   `WATCHDOG=1` e uno `STATUS=` sintetico dal thread principale. Un blocco del
   processo intero viene quindi rilevato anche senza uscita; `faulthandler`
   scrive nel journal gli stack dei thread quando il watchdog interviene.
5. **Journal solo per eventi:** avvio, uscita, cambi di stato ok/errore e giri
   bloccati; mai una riga per giro riuscito. I messaggi contengono il tipo di
   eccezione e un testo breve, mai contenuti dei transcript. Le unit a timer
   che restano usano `LogLevelMax=notice` e `SyslogLevel=warning`: spariscono
   `Starting`/`Finished`/`Consumed`, restano i fallimenti e lo stderr.
6. **Priorità bassa:** `Nice=15`, `CPUWeight=20`, `IOWeight=20`,
   `MemoryHigh=192M`, `MemoryMax=256M`, oltre a `UMask=0077` e
   `NoNewPrivileges=yes` come le unit oneshot. Niente `PrivateTmp`: il socket
   tmux dell'utente è in `/tmp`.

## Confine di sicurezza

Invariato. Il demone legge gli stessi file e lo stesso `/proc` dei collector
che sostituisce, con lo stesso utente; il backend continua a leggere solo i
derivati. Nessun socket, porta o comando nuovo è esposto. La cache in memoria
contiene la stessa vista minimizzata già scritta nei derivati (ADR 007).

## Passaggio e rollback

Il demone gira prima in una directory ombra accanto ai timer; si confrontano
gli output, poi si fermano e disabilitano i tre timer e il demone passa ai path
reali. Rollback: `systemctl --user disable --now
mobile-agent-console-collector-daemon.service` e riabilitare i tre timer. Le
sessioni tmux non vengono toccate.

## Conseguenze

Misura in prova (180 s sull'host di riferimento): 2,8 s di CPU contro circa
47 s dei tre oneshot nello stesso intervallo, con output identico. Il costo
residuo è dominato da `tmux list-panes`, dalla scansione di `/proc` e dalle
riscritture del heartbeat. Una riscrittura sul posto che lasci invariati
dimensione e `mtime_ns`, o che faccia crescere il file senza cambiare inode,
non viene distinta da "nessun cambio"/"append": i transcript dei provider sono
append-only, quindi il rischio è accettato. Le unit a 30 s potranno entrare nel
demone in un secondo passo.
