import { useCallback, useEffect, useRef, useState } from "react";
import type { AgentStatus } from "./api";

const STORAGE_KEY = "mac-authorization-sound";

export function useAuthorizationSound(authenticated: boolean) {
  const [enabled, setEnabled] = useState(() => window.localStorage.getItem(STORAGE_KEY) === "on");
  const audioRef = useRef<AudioContext | null>(null);
  const previousPending = useRef<Set<string> | null>(null);
  const supported = typeof AudioContext !== "undefined";

  const unlock = useCallback(() => {
    if (!supported) return;
    try {
      const audio = audioRef.current ??= new AudioContext();
      if (audio.state !== "running") void audio.resume().catch(() => {});
    } catch {
      // L'audio può essere indisponibile anche se il browser espone l'API.
    }
  }, [supported]);

  const closeAudio = useCallback(() => {
    const audio = audioRef.current;
    audioRef.current = null;
    if (audio) void audio.close().catch(() => {});
  }, []);

  function changeEnabled(next: boolean) {
    setEnabled(next);
    window.localStorage.setItem(STORAGE_KEY, next ? "on" : "off");
    if (next) unlock();
    else closeAudio();
  }

  useEffect(() => {
    if (!authenticated) {
      previousPending.current = null;
      closeAudio();
      return;
    }
    const resetPending = () => { previousPending.current = null; };
    document.addEventListener("visibilitychange", resetPending);
    return () => document.removeEventListener("visibilitychange", resetPending);
  }, [authenticated, closeAudio]);

  // Dopo un ricaricamento l'audio deve essere sbloccato di nuovo da un gesto.
  useEffect(() => {
    if (!authenticated || !enabled || !supported) return;
    document.addEventListener("pointerup", unlock);
    document.addEventListener("keydown", unlock);
    return () => {
      document.removeEventListener("pointerup", unlock);
      document.removeEventListener("keydown", unlock);
    };
  }, [authenticated, enabled, supported, unlock]);

  useEffect(() => closeAudio, [closeAudio]);

  const observe = useCallback((statuses: AgentStatus[]) => {
    if (document.visibilityState !== "visible") return;
    const pending = new Set(
      statuses.filter((status) => status.state === "waiting_authorization").map((status) => status.session_id),
    );
    const previous = previousPending.current;
    previousPending.current = pending;
    const audio = audioRef.current;
    if (!previous || !audio || audio.state !== "running" || ![...pending].some((id) => !previous.has(id))) return;

    const tone = audio.createOscillator();
    const volume = audio.createGain();
    const start = audio.currentTime;
    tone.frequency.value = 784;
    volume.gain.setValueAtTime(0, start);
    volume.gain.linearRampToValueAtTime(0.12, start + 0.02);
    volume.gain.exponentialRampToValueAtTime(0.001, start + 0.22);
    tone.connect(volume);
    volume.connect(audio.destination);
    tone.start(start);
    tone.stop(start + 0.23);
    tone.onended = () => {
      tone.disconnect();
      volume.disconnect();
    };
  }, []);

  return { enabled, changeEnabled, supported, observe };
}
