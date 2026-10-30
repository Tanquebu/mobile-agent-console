import { useEffect, useRef, useState } from "react";
import { fetchStorageInventory, StorageInventory } from "./api";

const size = (bytes: number) => `${(bytes / 2 ** 30).toLocaleString("it-IT", { maximumFractionDigits: 2 })} GiB`;
const states = { ok: "Concluso", running: "In corso", error: "Errore", unknown: "Non disponibile" };

export function StorageInventoryPanel({ onBack }: { onBack: () => void }) {
  const [state, setState] = useState<StorageInventory | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const generation = useRef(0);
  const refresh = async () => {
    const current = ++generation.current;
    setLoading(true);
    try {
      const result = await fetchStorageInventory();
      if (current !== generation.current) return;
      setState(result); setError("");
    } catch {
      if (current === generation.current) setError("Inventario non raggiungibile. I dati precedenti, se presenti, restano visibili.");
    } finally {
      if (current === generation.current) setLoading(false);
    }
  };
  useEffect(() => { void refresh(); return () => { generation.current++; }; }, []);
  return <main className="shell storage-inventory">
    <header className="topbar"><div><h1>Spazio e archiviazione</h1></div>
      <button type="button" onClick={onBack}>Torna alle sessioni</button></header>
    <button type="button" onClick={() => void refresh()} disabled={loading}>{loading ? "Caricamento…" : "Rileggi inventario"}</button>
    <p>Fotografia dell’host. Il monitor raccoglie gli esiti; conservazione e recupero dei materiali appartengono alle rispettive applicazioni.</p>
    {error && <p role="alert">{error}</p>}
    {!loading && !state && !error && <p>Inventario non disponibile: il collector host non ha ancora pubblicato una fotografia valida.</p>}
    {state && <>
      <section className="storage-section"><h2>{size(state.free_bytes)} liberi su {size(state.total_bytes)}</h2>
        <p>Raccolto il {new Date(state.collected_at).toLocaleString("it-IT")}{state.stale ? " · Dati non aggiornati" : ""}</p>
        {state.free_change_bytes !== null && <p>Variazione rispetto all’inventario precedente: {state.free_change_bytes >= 0 ? "+" : "−"}{size(Math.abs(state.free_change_bytes))}</p>}
        {state.free_bytes < 3 * 2 ** 30 && <p role="alert">Spazio critico: controllare gli esiti dei cicli prima di lavorazioni pesanti.</p>}
      </section>
      <section className="storage-section"><h2>Cicli di conservazione</h2>
        {state.jobs.length === 0 && <p>Nessun esito applicativo configurato.</p>}
        {state.jobs.map(job => <article key={job.label} className="storage-item">
          <h3>{job.label} · {states[job.state]}</h3>
          <p>Individuati {size(job.eligible_bytes)} · liberati {size(job.removed_bytes)}</p>
          {job.collected_at && <p>Esito del {new Date(job.collected_at).toLocaleString("it-IT")}</p>}
          {job.error_count > 0 && <p>Verificare {job.error_count} errori nell’applicazione.</p>}
          {job.url && <a href={job.url} target="_blank" rel="noopener noreferrer">Apri applicazione</a>}
        </article>)}
      </section>
      <section className="storage-section"><h2>Progetti</h2>
        <p>Le evidenze di attività aiutano la revisione. La loro assenza non autorizza la rimozione delle dipendenze.</p>
        {state.projects.map(project => <article key={project.name} className="storage-item">
          <h3>{project.name}</h3><p>{size(project.bytes)} · dipendenze {size(project.dependency_bytes)}</p>
          <p>{project.activity === "active_evidence" ? "Evidenze di attività" : "Da riesaminare"} · ultimo commit {project.last_commit || "non disponibile"}</p>
        </article>)}
      </section>
    </>}
  </main>;
}
