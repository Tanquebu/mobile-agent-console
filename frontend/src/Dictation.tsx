import { useEffect, useId, useRef, useState } from "react";
import { ApiError, fetchConfig, transcribeAudio, type DictationProgress } from "./api";

type Phase = "idle" | "permission" | "recording" | "ready" | "transcribing";
const MAX_SECONDS = 60;
const MAX_BYTES = 10 * 1024 * 1024;

/** Solo bozza: nessun accesso agli endpoint input/keys della sessione. */
export function Dictation({ disabled, onTranscript, onBusy, sentRevision }: {
  sentRevision: number;
  disabled: boolean;
  onTranscript: (text: string) => boolean;
  onBusy: (busy: boolean) => void;
}) {
  const panelId = useId();
  const [enabled, setEnabled] = useState(false);
  const [phase, setPhase] = useState<Phase>("idle");
  const [seconds, setSeconds] = useState(0);
  const [language, setLanguage] = useState("it");
  const [audio, setAudio] = useState<Blob | null>(null);
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [progress, setProgress] = useState<DictationProgress>({ phase: "uploading" });
  useEffect(() => { setNotice(""); }, [sentRevision]);
  const recorder = useRef<MediaRecorder | null>(null);
  const stream = useRef<MediaStream | null>(null);
  const timer = useRef<ReturnType<typeof setInterval> | undefined>(undefined);
  const request = useRef<AbortController | null>(null);
  const generation = useRef(0);
  const supported = Boolean(typeof navigator.mediaDevices?.getUserMedia === "function" && typeof MediaRecorder !== "undefined");

  function stopTracks() {
    clearInterval(timer.current);
    stream.current?.getTracks().forEach((track) => track.stop());
    stream.current = null;
  }
  function release() {
    generation.current += 1;
    request.current?.abort();
    request.current = null;
    if (recorder.current?.state === "recording") recorder.current.stop();
    recorder.current = null;
    stopTracks();
  }
  useEffect(() => {
    let active = true;
    void fetchConfig().then((config) => { if (active) setEnabled(config.dictation_enabled === true); }).catch(() => {});
    return () => { active = false; release(); };
  }, []);
  useEffect(() => {
    onBusy(phase !== "idle");
    return () => onBusy(false);
  }, [phase, onBusy]);
  useEffect(() => {
    if (!audio) { setUrl(""); return; }
    const next = URL.createObjectURL(audio);
    setUrl(next);
    return () => URL.revokeObjectURL(next);
  }, [audio]);

  function cancel() {
    release();
    setAudio(null);
    setPhase("idle");
    setError("");
    setNotice("");
  }
  function stop() {
    if (recorder.current?.state === "recording") recorder.current.stop();
    stopTracks();
  }
  async function start() {
    release();
    const current = generation.current;
    setError(""); setNotice(""); setAudio(null); setSeconds(0); setPhase("permission");
    try {
      const media = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (generation.current !== current) { media.getTracks().forEach((track) => track.stop()); return; }
      stream.current = media;
      const mimeType = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4"]
        .find((mime) => MediaRecorder.isTypeSupported(mime));
      if (!mimeType) throw new Error("Questo browser non supporta un formato di registrazione compatibile.");
      const recording = new MediaRecorder(media, { mimeType });
      recorder.current = recording;
      const chunks: Blob[] = [];
      let bytes = 0;
      recording.ondataavailable = (event) => {
        if (generation.current !== current) return;
        bytes += event.data.size;
        if (bytes > MAX_BYTES) {
          release(); setPhase("idle"); setError("Registrazione troppo grande. Prova con un messaggio più breve.");
        } else if (event.data.size) chunks.push(event.data);
      };
      recording.onerror = () => {
        if (generation.current !== current) return;
        release(); setPhase("idle"); setError("Registrazione interrotta. Controlla il microfono e riprova.");
      };
      recording.onstop = () => {
        if (generation.current !== current) return;
        stopTracks(); recorder.current = null;
        const blob = new Blob(chunks, { type: recording.mimeType || mimeType });
        if (!blob.size) { setPhase("idle"); setError("Registrazione vuota. Riprova."); return; }
        setAudio(blob); setPhase("ready");
      };
      recording.start(250);
      setPhase("recording");
      const started = Date.now();
      timer.current = setInterval(() => {
        const elapsed = Math.floor((Date.now() - started) / 1000);
        setSeconds(Math.min(elapsed, MAX_SECONDS));
        if (elapsed >= MAX_SECONDS) stop();
      }, 200);
    } catch (cause) {
      if (generation.current !== current) return;
      release(); setPhase("idle");
      setError(cause instanceof DOMException && cause.name === "NotAllowedError"
        ? "Accesso al microfono negato. Abilitalo nelle impostazioni del browser."
        : cause instanceof Error ? cause.message : "Microfono non disponibile.");
    }
  }
  async function transcribe() {
    if (!audio) return;
    const current = generation.current;
    const controller = new AbortController();
    request.current = controller;
    setPhase("transcribing"); setError("");
    try {
      const { text } = await transcribeAudio(audio, language, controller.signal, (next) => {
        if (generation.current === current) setProgress(next);
      });
      if (generation.current !== current) return;
      if (!onTranscript(text)) {
        setError("La bozza supera il limite di testo. Accorciala e riprova la trascrizione.");
        setPhase("ready"); return;
      }
      setAudio(null); setPhase("idle");
      setNotice("Trascrizione aggiunta alla bozza. Controllala prima di inviare.");
    } catch (cause) {
      if (generation.current !== current) return;
      setError(cause instanceof ApiError ? cause.message : "Trascrizione non riuscita. Puoi riprovare o annullare.");
      setPhase("ready");
    } finally {
      if (generation.current === current) request.current = null;
    }
  }

  if (!enabled) return null;
  const panelOpen = phase !== "idle" || !supported || Boolean(error || notice);
  return <>
    <button
      type="button"
      className="secondary dictation-toggle"
      aria-label="Detta messaggio"
      title="Detta messaggio"
      aria-controls={panelId}
      aria-expanded={panelOpen}
      disabled={disabled || !supported || phase !== "idle"}
      onClick={() => void start()}
    >
      <svg className="action-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        <rect x="9" y="2" width="6" height="13" rx="3" />
        <path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3m-4 0h8" />
      </svg>
    </button>
    <div id={panelId} className="dictation" aria-label="Dettatura del messaggio" hidden={!panelOpen}>
      {phase !== "idle" && <>
        <span role="status">{phase === "permission" ? "Attendo il microfono…" : phase === "recording"
          ? `Registrazione ${seconds}/${MAX_SECONDS} s` : phase === "transcribing" ? (progress.phase === "uploading" ? "Caricamento audio…"
            : progress.phase === "preparing" ? "Preparazione audio…"
            : progress.percent == null ? "Trascrizione locale in corso…" : `Trascrizione: ${progress.percent}%`) : "Registrazione pronta"}</span>
        {phase === "transcribing" && <progress
          className="dictation-progress" aria-label="Avanzamento trascrizione" max={100}
          value={progress.phase === "transcribing" ? progress.percent ?? undefined : undefined}
        />}
        {phase === "recording" && <button type="button" onClick={stop}>Ferma registrazione</button>}
        {phase === "ready" && <>
          {url && <audio controls src={url} aria-label="Riascolta la dettatura" />}
          <label>Lingua <select value={language} onChange={(event) => setLanguage(event.target.value)}>
            <option value="it">Italiano</option><option value="en">English</option><option value="auto">Automatica</option>
          </select></label>
          <button type="button" disabled={disabled} onClick={() => void transcribe()}>Trascrivi nella bozza</button>
        </>}
        <button type="button" className="secondary" onClick={cancel}>Annulla dettatura</button>
      </>}
      {!supported && <small>Il microfono richiede HTTPS e un browser con registrazione audio.</small>}
      {error && <small className="attachment-error" role="alert">{error}</small>}
      {notice && <small role="status">{notice}</small>}
    </div>
  </>;
}
