import assert from "node:assert/strict";
import { chromium } from "playwright";

const browser = await chromium.launch({ executablePath: process.env.MAC_BROWSER_EXECUTABLE || undefined });
const base = process.env.MAC_BROWSER_BASE_URL || "http://127.0.0.1:4175";
try {
  const context = await browser.newContext({ locale: "it-IT", viewport: { width: 320, height: 844 } });
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  await page.addInitScript(() => {
    // Fragmenta una vera risposta mock NDJSON e trattiene il risultato finale.
    const nativeFetch = window.fetch;
    window.fetch = async (...args) => {
      const response = await nativeFetch(...args);
      if (!String(args[0]).includes("/dictation") || !response.headers.get("content-type")?.includes("ndjson")) return response;
      const body = await response.text();
      return new Response(new ReadableStream({ start(controller) {
        const encoder = new TextEncoder();
        controller.enqueue(encoder.encode('{"phase":"transcribing","per'));
        controller.enqueue(encoder.encode('cent":42}\n'));
        window.finishDictation = () => { controller.enqueue(encoder.encode(body)); controller.close(); };
      } }), { headers: { "Content-Type": "application/x-ndjson" } });
    };
    window.tracksStopped = 0;
    window.denyMicrophone = false;
    Object.defineProperty(navigator.mediaDevices, "getUserMedia", { value: async () => {
      if (window.denyMicrophone) throw new DOMException("Denied", "NotAllowedError");
      return { getTracks: () => [{ stop: () => { window.tracksStopped++; } }] };
    } });
    class Recorder {
      static isTypeSupported() { return true; }
      state = "inactive";
      mimeType = "audio/webm;codecs=opus";
      start() { this.state = "recording"; }
      stop() {
        this.state = "inactive";
        setTimeout(() => {
          this.ondataavailable?.({ data: new Blob(["audio"], { type: this.mimeType }) });
          this.onstop?.();
        }, 0);
      }
    }
    window.MediaRecorder = Recorder;
    class Socket {
      static OPEN = 1;
      readyState = 0;
      constructor() { setTimeout(() => { this.readyState = 1; this.onopen?.({}); this.onmessage?.({data: JSON.stringify({type:"snapshot", content:"$", sequence_id:1})}); }, 0); }
      close() { this.readyState = 3; this.onclose?.({}); }
    }
    window.WebSocket = Socket;
  });
  let fail = false;
  let failSend = false;
  let deferred = false;
  let pending;
  let transcriptionCalls = 0;
  const sent = [];
  const sessions = ["Prima", "Seconda"].map((name, index) => ({ id: String(index + 1), name, attached: false, windows: 1, current_command: "bash", activity_at: new Date().toISOString(), hidden: false }));
  const json = (route, body, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
  await page.route("**/api/v1/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/v1/auth/session") return json(route, { username: "admin", role: "admin", csrf_token: "csrf" });
    if (path === "/api/v1/config") return json(route, { allowed_roots: [], workspace_presets: {}, dictation_enabled: true });
    if (path === "/api/v1/sessions") return json(route, { sessions });
    if (path === "/api/v1/agent-statuses") return json(route, { statuses: [] });
    if (/\/panes$/.test(path)) return json(route, { panes: [{ id: "1", index: 0, active: true, width: 80, height: 24 }] });
    if (path === "/api/v1/dictation") {
      transcriptionCalls++;
      assert.equal(route.request().headers()["x-csrf-token"], "csrf");
      assert.equal(route.request().postDataBuffer().toString(), "audio");
      if (deferred) { pending = route; return; }
      return json(route, fail ? { detail: "Audio non valido" } : { text: "Testo dettato." }, fail ? 422 : 200);
    }
    if (/\/(input|keys)$/.test(path)) {
      sent.push(path);
      return json(route, failSend ? {detail:"Invio fallito"} : {accepted:true}, failSend ? 500 : 202);
    }
    return json(route, { detail: "not found" }, 404);
  });
  await page.goto(base);
  await page.locator("button.session-card", { hasText: "Prima" }).click();
  const draft = page.getByPlaceholder("Scrivi o incolla un prompt…");
  const microphone = page.getByRole("button", { name: "Detta messaggio" });
  const start = () => microphone.click();
  const stop = () => page.getByRole("button", { name: "Ferma registrazione" }).click();
  const transcribe = () => page.getByRole("button", { name: "Trascrivi nella bozza" }).click();
  const cancel = () => page.getByRole("button", { name: "Annulla dettatura" }).click();
  await draft.fill("Bozza originale");
  await microphone.waitFor();
  assert.equal(await page.locator(".composer .actions").getByRole("button", { name: "Detta messaggio" }).count(), 1);
  assert.equal((await microphone.innerText()).trim(), "");
  assert.equal(await microphone.getAttribute("aria-expanded"), "false");
  assert.equal(await page.locator(".dictation").isVisible(), false);
  const toolbar = await page.locator(".composer .actions").evaluate((actions) => {
    const buttons = [...actions.querySelectorAll(":scope > button")].map(button => button.getBoundingClientRect());
    return {
      count: buttons.length,
      tops: new Set(buttons.map(button => button.top)).size,
      widths: buttons.map(button => button.width),
      fits: actions.scrollWidth <= actions.clientWidth,
    };
  });
  assert.equal(toolbar.count, 5);
  assert.equal(toolbar.tops, 1);
  assert.ok(toolbar.widths.every(width => width >= 44));
  assert.equal(toolbar.fits, true);
  await start();
  await page.getByRole("button", { name: "Ferma registrazione" }).waitFor();
  assert.equal(await microphone.getAttribute("aria-expanded"), "true");
  await page.setViewportSize({ width: 1280, height: 844 });
  await stop();
  await page.locator(".dictation audio").waitFor();
  await page.setViewportSize({ width: 320, height: 844 });
  assert.ok(await page.evaluate(() => window.tracksStopped > 0));
  assert.equal(transcriptionCalls, 0);
  deferred = true;
  await transcribe();
  await draft.fill("Bozza modificata durante la trascrizione");
  await page.getByRole("progressbar", { name: "Avanzamento trascrizione" }).waitFor();
  while (!pending) await new Promise((resolve) => setTimeout(resolve, 10));
  await pending.fulfill({status:200, contentType:"application/x-ndjson", body:JSON.stringify({text:"Testo dettato."})+"\n"}); pending = undefined;
  await page.getByText("Trascrizione: 42%").waitFor();
  assert.equal(await page.getByRole("progressbar").getAttribute("value"), "42");
  assert.equal(await draft.inputValue(), "Bozza modificata durante la trascrizione");
  await page.evaluate(() => window.finishDictation());
  await page.getByText("Trascrizione aggiunta alla bozza. Controllala prima di inviare.").waitFor();
  assert.equal(await draft.inputValue(), "Bozza modificata durante la trascrizione\nTesto dettato.");
  assert.equal(sent.length, 0);
  failSend = true;
  await page.getByRole("button", {name:"Invia testo", exact:true}).click();
  await page.getByText("Invio fallito", {exact:true}).waitFor();
  assert.equal(await page.getByText("Trascrizione aggiunta alla bozza. Controllala prima di inviare.").count(), 1);
  failSend = false;
  await page.getByRole("button", {name:"Invia testo", exact:true}).click();
  await page.getByText("Trascrizione aggiunta alla bozza. Controllala prima di inviare.").waitFor({state:"hidden"});
  assert.equal(await draft.inputValue(), "");
  assert.equal(sent.length, 2);
  sent.length = 0;
  deferred = false; fail = true;
  await start(); await stop(); await transcribe();
  await page.getByRole("alert").filter({ hasText: "Audio non valido" }).waitFor();
  assert.equal(await page.locator(".dictation audio").count(), 1);
  await cancel();
  await page.evaluate(() => { window.denyMicrophone = true; });
  await start();
  await page.getByRole("alert").filter({ hasText: "Accesso al microfono negato" }).waitFor();
  await page.evaluate(() => { window.denyMicrophone = false; });
  await start(); await cancel();
  assert.equal(await page.locator(".dictation audio").count(), 0);
  // Annullamento/cambio sessione: nessun risultato tardivo nella nuova bozza.
  deferred = true; fail = false;
  await start(); await stop(); await transcribe();
  while (!pending) await new Promise((resolve) => setTimeout(resolve, 10));
  await page.getByRole("button", { name: "Cambia sessione" }).click();
  await page.locator(".session-switcher-item", { hasText: "Seconda" }).click();
  await json(pending, { text: "Risultato tardivo" }).catch(() => {});
  assert.equal(await draft.inputValue(), "");
  assert.equal(sent.length, 0);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
  console.log("Dettatura: bozza concorrente, CSRF, ascolto, annullamento, errore, microfono negato, cambio sessione e nessun invio: OK");
  await context.close();
} finally { await browser.close(); }
