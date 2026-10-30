# ADR 019 — Inventario spazio host e stato delle conservazioni applicative

## Decisione

MAC raccoglie e presenta lo spazio della macchina, il peso dei progetti e gli
esiti dei cicli di conservazione. Ogni applicazione rimane proprietaria dei
criteri di archiviazione, dei materiali protetti e del recupero. Il monitor non
implementa cancellazioni e non invoca manutenzioni dal browser.

Un collector host su timer legge una configurazione privata `0600` con root
dei progetti e rapporti applicativi esplicitamente autorizzati. Può associare
una user unit `.service` configurata, leggendo soltanto ActiveState e Result
con argv fissi: unit attive o fallite prevalgono sul vecchio rapporto. I dati privati
di deployment non appartengono al repository pubblico. Il collector può leggere
processi e directory per attribuire evidenze di attività; esporta solo nome
progetto, byte, byte delle dipendenze, data ultimo commit e un esito prudente.
Argomenti, PID, directory complete, secret, lockfile e comandi non sono pubblicati.
L'assenza di evidenze significa da riesaminare, non progetto eliminabile.

Gli esiti applicativi seguono uno schema normalizzato con timestamp, stato,
byte individuati e liberati e contatore errori. Non attraversano il boundary
messaggi grezzi, manifest di file o percorsi degli archivi. I collegamenti alle
applicazioni provengono soltanto dalla configurazione host fidata.

Il backend legge soltanto il JSON derivato nella directory persistente già
montata. `GET /api/v1/storage-inventory` è admin-only; non espone input di path,
comandi, refresh host o azioni distruttive. Limiti di dimensione e contratto
Pydantic rifiutano snapshot non validi; timestamp vecchi sono segnalati stale.
Il pannello richiede lo snapshot all'apertura o su Rileggi inventario, senza
polling dedicato. Il refresh rilegge il file, non avvia un nuovo inventario.

## Installazione opt-in

Configurare `MAC_STORAGE_INVENTORY_CONFIG_FILE` nell'environment privato delle
user unit. Esempio di contenuto del file, da adattare fuori dal repository:

```json
{
  "projects_root": "/srv/workspaces",
  "jobs": [
    {"label": "Conservazione materiali", "report": "/srv/state/materials-status.json", "url": "https://app.example.invalid/archive"}
  ]
}
```

Il rapporto applicativo è `schema_version=1`, `collected_at` ISO con timezone,
`state` fra ok/running/error/unknown, `eligible_bytes`, `removed_bytes` ed
`error_count` interi non negativi. Il collector considera unknown dati assenti,
non validi o più vecchi di 48 ore. Le applicazioni non devono importare MAC.

Installare le user unit storage-inventory e abilitare il timer. Nessun volume
host aggiuntivo, nessun accesso a `/proc` o database applicativi dal backend.
Se il collector manca, il pannello mostra esplicitamente dato non disponibile.


## Aggiornamento degli esiti

L’inventario dei progetti rimane giornaliero. Una seconda user unit storage-status legge ogni minuto soltanto i rapporti e gli esiti systemd configurati, senza scandire progetti o dipendenze. Aggiorna jobs nello stesso snapshot, preservando collected_at dell’inventario e i timestamp dei singoli esiti. Un lock comune serializza i due collector; scrittura atomica e mode 0600 restano invariati. Rileggi inventario continua a leggere la fotografia, senza eseguire comandi dall’API.
