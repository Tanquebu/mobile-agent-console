# ADR 022 — Registro persistente delle sessioni interrotte

## Stato

Accettata.

## Contesto

Una sessione tmux può scomparire dopo OOM, crash o uscita del CLI. L'archivio
richiede un'azione prima della terminazione e gli snapshot sono espliciti:
nessuno dei due conserva automaticamente il riferimento necessario al resume.

## Decisione

Persistiamo i metadati delle sessioni osservate in SQLite, con identità opaca
separata dalla coppia id tmux/data creazione. Un task del backend riconcilia
l'elenco ogni cinque secondi, indipendentemente dai browser connessi. La
scomparsa marca la voce come interrotta; soltanto chiusura/archiviazione da MAC,
ripresa riuscita o rimozione esplicita la eliminano. Le mutazioni del ciclo di
vita e le osservazioni condividono un lock nel singolo processo backend.

La ripresa usa esclusivamente i launcher e i controlli directory esistenti.
Codex e Claude ricevono l'UUID della conversazione quando già disponibile dal
collector opt-in; altrimenti si apre il selettore nativo. Gli altri profili
mantengono il comportamento di resume dell'archivio. Le varianti YOLO diventano
conservative. Nessun comando libero, output o prompt viene persistito.

## Conseguenze

Il registro sopravvive ai deploy e rientra nei backup SQLite. Le sessioni
esterne osservate sono incluse: non è possibile distinguere OOM da uscita
volontaria fuori da MAC. Non ricostruiamo processi, pane aggiuntivi o sessioni
mai osservate. I riferimenti alle conversazioni non sostituiscono la cronologia
nativa del provider. Un futuro backend con più processi richiederà un lock
condiviso o transazioni di prenotazione prima della creazione tmux.
