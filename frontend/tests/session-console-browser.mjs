import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
const opusAudio = readFileSync(new URL("./fixtures/opus-tone.opus", import.meta.url));
import { chromium } from "playwright";

const baseUrl = process.env.MAC_BROWSER_BASE_URL || "http://127.0.0.1:4174";

const sessions = [
  { id: "1", name: "osservabilità", attached: false, windows: 1, current_command: "codex", activity_at: "2026-08-02T10:00:00Z", hidden: false },
  { id: "2", name: "analisi qualità", attached: false, windows: 1, current_command: "claude", activity_at: "2026-08-02T10:00:00Z", hidden: false },
];

function json(route, body, status = 200) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

const browser = await chromium.launch({ headless: true, executablePath: process.env.MAC_BROWSER_EXECUTABLE || undefined });
try {
  const context = await browser.newContext({
    viewport: { width: 320, height: 720 },
    ignoreHTTPSErrors: true,
    locale: "it-IT",
    permissions: ["clipboard-read", "clipboard-write"],
  });
  const page = await context.newPage();
  page.setDefaultTimeout(7_000);
  await page.addInitScript(() => {
    window.__authorizationBeeps = 0;
    window.AudioContext = class extends window.AudioContext {
      constructor() {
        super();
        window.__authorizationAudio = this;
      }
      createOscillator() {
        const oscillator = super.createOscillator();
        const start = oscillator.start.bind(oscillator);
        oscillator.start = (when) => {
          start(when);
          window.__authorizationBeeps += 1;
        };
        return oscillator;
      }
    };
    class PreviewTestWebSocket {
      static OPEN = 1;
      static CLOSED = 3;
      readyState = 0;
      onopen = null;
      onmessage = null;
      onclose = null;
      constructor() {
        window.__consoleSocket = this;
        window.setTimeout(() => {
          this.readyState = PreviewTestWebSocket.OPEN;
          this.onopen?.({});
          this.onmessage?.({
            data: JSON.stringify({
              type: "snapshot",
              sequence_id: 1,
              content: [
                "• Ho creato il report `/tmp/mac-preview-browser/report.md` e l'immagine",
                "",
                "/tmp/mac-preview-browser/chronicles/demo-chronicle-campana-",
                "  v1.png.",
                "",
                "Ecco il CV: `/workspace/planning/curricula/cv-tech-lead-spec-013-2026-09-24.pdf`",
                "",
                "[Documento Word](/workspace/report.docx)",
                "",
                "data/cv.PDF",
              ].join("\n"),
            }),
          });
        }, 0);
      }
      close() {
        this.readyState = PreviewTestWebSocket.CLOSED;
        this.onclose?.({});
      }
    }
    window.WebSocket = PreviewTestWebSocket;
  });
  const commands = [];
  const resizes = [];
  const endedSessions = [];
  let role = "admin";
  let failTermination = false;
  let waitingAuthorization = false;
  let otherWaitingAuthorization = false;
  let attachmentSequence = 0;
  let forceSessionExpired = false;
  let codexHistoryEnabled = false;
  let codexHistoryAvailable = false;
  const historyPanes = [];
  let favoritesStore = [
    { id: "fav-existing", path: "/workspace/notes.md", label: null, added_by: "admin", added_at: "2026-08-20T09:00:00Z" },
  ];
  const favoritesRequests = [];
  const metadataPaths = [];
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (path === "/api/v1/auth/session") return json(route, { username: "admin", role, csrf_token: "csrf" });
    if (path === "/api/v1/config") return json(route, { allowed_roots: ["/workspace"], workspace_presets: {}, codex_history_enabled: codexHistoryEnabled, claude_history_enabled: false, host_observability_enabled: false });
    if (path === "/api/v1/sessions/1/codex-history") {
      historyPanes.push(url.searchParams.get("pane_id"));
      if (!codexHistoryAvailable) return json(route, { detail: "unavailable" }, 404);
      return json(route, {
        session_id: "1", collected_at: new Date().toISOString(), source_updated_at: new Date().toISOString(), truncated: true,
        messages: Array.from({ length: 40 }, (_, index) => ({
          id: `history-${index}`, role: index % 2 ? "assistant" : "user", kind: "message", pending: false,
          content: `Messaggio storico Codex numero ${index}`, timestamp: new Date().toISOString(),
        })),
      });
    }
    if (path === "/api/v1/sessions") return json(route, { sessions: sessions.filter((session) => !endedSessions.some((ended) => ended.id === session.id)) });
    if (path === "/api/v1/sessions/1/archive-draft") return json(route, { summary: "Riepilogo precompilato" });
    if (path === "/api/v1/sessions/1/archive" && request.method() === "POST") {
      endedSessions.push({ id: "1", body: request.postDataJSON() });
      return json(route, { id: "archive-1" }, 201);
    }
    if (path === "/api/v1/sessions/2" && request.method() === "DELETE") {
      if (failTermination) return json(route, { detail: "Chiusura non riuscita" }, 409);
      endedSessions.push({ id: "2", body: request.postDataJSON() });
      return route.fulfill({ status: 204 });
    }
    if (path === "/api/v1/sessions/1/directory") return json(route, { path: "/workspace" });
    if (path === "/api/v1/sessions/1/file/download") {
      const filePath = url.searchParams.get("path");
      return route.fulfill({
        status: 200,
        headers: { "Content-Disposition": `attachment; filename="${filePath.split("/").pop()}"` },
        contentType: "application/octet-stream",
        body: "download fixture",
      });
    }
    if (path === "/api/v1/agent-statuses") {
      if (forceSessionExpired) return json(route, { detail: "Sessione scaduta" }, 401);
      const pending = sessions.filter(({ id }) => id === "1" ? waitingAuthorization : otherWaitingAuthorization);
      return json(route, { statuses: pending.map((session) => ({
        session_id: session.id,
        provider: session.current_command,
        state: "waiting_authorization",
        summary: "riepilogo abbreviato",
        detail: "Attende",
        permission_state: "standard",
        permission_detail: "Standard",
      })) });
    }
    if (path === "/api/v1/provider-rate-limits") return json(route, null);
    if (path === "/api/v1/orchestrator-state") return json(route, null);
    if (/^\/api\/v1\/sessions\/\d+\/panes$/.test(path)) return json(route, {
      panes: [{ id: "1", window_index: 0, pane_index: 0, command: "codex", title: "main", active: true, width: 80, height: 24 }],
    });
    if (/^\/api\/v1\/sessions\/\d+\/file\/metadata$/.test(path)) {
      metadataPaths.push(url.searchParams.get("path"));
      return json(route, {
        session_id: "1",
        path: url.searchParams.get("path"),
        size: 19,
        modified_at: "2026-08-22T11:45:00Z",
        media_type: "text/markdown",
      });
    }
    if (/^\/api\/v1\/sessions\/\d+\/file$/.test(path)) return json(route, {
      session_id: "1",
      path: url.searchParams.get("path"),
      size: 19,
      content: "# Report esterno\n",
      truncated: false,
    });
    if (/^\/api\/v1\/sessions\/\d+\/attachments$/.test(path) && request.method() === "POST") {
      attachmentSequence += 1;
      const name = url.searchParams.get("filename");
      if (name.endsWith(".opus")) assert.equal(request.headers()["content-type"], "audio/ogg");
      return json(route, {
        id: `attachment-${attachmentSequence}`,
        name,
        path: `/workspace/.agent-attachments/1/${name}`,
        media_type: name.endsWith(".opus") ? "audio/ogg" : "text/plain",
        size: request.postDataBuffer()?.length || 0,
      }, 201);
    }
    if (/\/attachments\/[^/]+\/preview$/.test(path)) {
      return route.fulfill({ status: 200, contentType: "audio/ogg", body: opusAudio });
    }
    if (/\/scroll$/.test(path)) return route.fulfill({ status: 202, body: "" });
    if (/\/resize$/.test(path)) {
      resizes.push(request.postDataJSON());
      return route.fulfill({ status: 202, body: "" });
    }
    if (/^\/api\/v1\/sessions\/\d+\/(input|keys)$/.test(path) && request.method() === "POST") {
      commands.push({ path, body: request.postDataJSON() });
      return route.fulfill({ status: 202, body: "" });
    }
    if (path === "/api/v1/favorites" && request.method() === "GET") {
      return json(route, { favorites: favoritesStore });
    }
    if (path === "/api/v1/favorites" && request.method() === "POST") {
      const body = request.postDataJSON();
      const created = { id: "fav-new", path: body.path, label: body.label ?? null, added_by: "admin", added_at: "2026-08-25T10:00:00Z" };
      favoritesStore = [created, ...favoritesStore];
      favoritesRequests.push({ method: "POST", path, body });
      return json(route, created, 201);
    }
    if (path.startsWith("/api/v1/favorites/") && request.method() === "DELETE") {
      const id = decodeURIComponent(path.slice("/api/v1/favorites/".length));
      favoritesStore = favoritesStore.filter((item) => item.id !== id);
      favoritesRequests.push({ method: "DELETE", path, id });
      return json(route, { accepted: true }, 200);
    }
    return json(route, { detail: "not found" }, 404);
  });

  await page.goto(baseUrl);
  const quickGuide = page.getByRole("dialog", { name: "Guida rapida" });
  await page.getByRole("button", { name: "Guida rapida" }).click();
  await quickGuide.getByRole("heading", { name: "Istruzioni", exact: true }).waitFor();
  await quickGuide.getByText(/premi il pulsante Enter/).waitFor();
  assert.equal(await quickGuide.getByText("Finestra e riquadro tmux").count(), 0);
  await page.keyboard.press("Escape");
  await quickGuide.waitFor({ state: "detached" });

  async function checkConsoleGuide() {
    assert.equal(await page.locator(".output-controls").getByText("tmux 0.0", { exact: true }).count(), 0);
    assert.equal(await page.locator(".composer").getByText(/Il testo non invia Enter/).count(), 0);
    assert.equal(await page.getByRole("button", { name: "Invia testo", exact: true }).getAttribute("title"), null);
    await page.getByRole("button", { name: "Enter", exact: true }).waitFor();
    await page.getByRole("button", { name: "Cambia sessione" }).click();
    await page.getByRole("button", { name: "Guida rapida" }).click();
    await quickGuide.getByText(/premi il pulsante Enter/).waitFor();
    await quickGuide.getByText("Finestra e riquadro tmux").waitFor();
    await quickGuide.getByText("0.0", { exact: true }).waitFor();
    await quickGuide.getByRole("button", { name: "Chiudi" }).click();
  }
  const lock = (count) => page.getByRole("button", { name: `Autorizzazioni in attesa: ${count}`, exact: true });
  const beepCount = () => page.evaluate(() => window.__authorizationBeeps);
  const soundPreference = page.getByRole("checkbox", { name: "Suono per nuove richieste di autorizzazione" });
  async function openPreferences() {
    await page.getByRole("button", { name: "Altre azioni" }).click();
    await page.getByRole("menuitem", { name: "Preferenze" }).click();
    return page.getByRole("dialog", { name: "Preferenze" });
  }
  await lock(0).waitFor();
  otherWaitingAuthorization = true;
  await lock(1).waitFor();
  assert.equal(await beepCount(), 0, "il suono è disattivato per impostazione predefinita");
  const preferences = await openPreferences();
  const themeRadio = (name) => page.getByRole("radio", { name, exact: true });
  const themeRoot = page.locator("html");
  assert.equal(await themeRadio("Scuro").isChecked(), true);
  const dashboardBackgrounds = new Set();
  for (const [label, theme] of [
    ["Scuro", "dark"], ["Chiaro", "light"], ["Alto contrasto", "contrast"],
    ["Mezzanotte", "midnight"], ["Fosforo ambra", "phosphor"],
  ]) {
    await themeRadio(label).check();
    assert.equal(await themeRoot.getAttribute("data-theme"), theme);
    dashboardBackgrounds.add(await page.locator(".shell").evaluate((node) => getComputedStyle(node).backgroundColor));
  }
  assert.equal(dashboardBackgrounds.size, 5);
  assert.equal(await soundPreference.isChecked(), false);
  await soundPreference.check();
  await page.waitForFunction(() => window.__authorizationAudio?.state === "running");
  await preferences.getByRole("button", { name: "Chiudi", exact: true }).click();
  waitingAuthorization = true;
  await lock(2).waitFor();
  assert.equal(await beepCount(), 1, "la dashboard suona per una nuova richiesta");
  otherWaitingAuthorization = false;
  await lock(1).waitFor();

  await page.locator("button.session-card", { hasText: "osservabilità" }).click();
  await checkConsoleGuide();
  await lock(1).waitFor();
  assert.equal(await beepCount(), 1, "cambiare vista non ripete il suono della richiesta già nota");
  otherWaitingAuthorization = true;
  await lock(2).waitFor();
  assert.equal(await beepCount(), 2, "la console suona anche quando chiede un'altra sessione");
  await page.waitForResponse((response) => response.url().endsWith("/agent-statuses"));
  assert.equal(await beepCount(), 2, "lo stesso stato non suona ai poll successivi");

  await page.evaluate(() => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  waitingAuthorization = false;
  otherWaitingAuthorization = false;
  await lock(0).waitFor();
  otherWaitingAuthorization = true;
  await lock(1).waitFor();
  assert.equal(await beepCount(), 2, "a console nascosta resta solo la notifica di sistema");
  await page.evaluate(() => {
    delete document.visibilityState;
    document.dispatchEvent(new Event("visibilitychange"));
  });
  otherWaitingAuthorization = false;
  await lock(0).waitFor();
  assert.equal(await beepCount(), 2);

  const decreaseFont = page.getByRole("button", { name: "Diminuisci dimensione del testo" });
  const increaseFont = page.getByRole("button", { name: "Aumenta dimensione del testo" });
  const resetFont = page.getByRole("button", { name: "Ripristina la dimensione predefinita del testo" });
  const fontButtons = await page.locator(".output-font-controls button").evaluateAll(
    (buttons) => buttons.map((button) => [button.offsetWidth, button.offsetHeight]),
  );
  assert.deepEqual(fontButtons, [[36, 36], [36, 36], [36, 36]]);
  assert.equal(await resetFont.isDisabled(), true);
  const blockText = page.locator(".output .chat-markdown").first();
  const fontSize = (locator) => locator.evaluate((node) => parseFloat(getComputedStyle(node).fontSize));
  const defaultBlockSize = await fontSize(blockText);
  for (let step = 0; step < 3; step += 1) await decreaseFont.click();
  assert.equal(await decreaseFont.isDisabled(), true);
  assert.ok(Math.abs(await fontSize(blockText) - (defaultBlockSize - 3)) < 0.01);
  await resetFont.click();
  assert.equal(await fontSize(blockText), defaultBlockSize);
  for (let step = 0; step < 7; step += 1) await increaseFont.click();
  assert.equal(await increaseFont.isDisabled(), true);
  assert.ok(Math.abs(await fontSize(blockText) - (defaultBlockSize + 7)) < 0.01);
  for (let step = 0; step < 6; step += 1) await decreaseFont.click();
  await page.setViewportSize({ width: 1280, height: 800 });
  await checkConsoleGuide();
  await increaseFont.waitFor({ state: "hidden" });
  assert.equal(await fontSize(blockText), defaultBlockSize);
  await page.setViewportSize({ width: 320, height: 720 });
  await increaseFont.waitFor();
  assert.ok(Math.abs(await fontSize(blockText) - (defaultBlockSize + 1)) < 0.01);

  const composer = page.getByPlaceholder("Scrivi o incolla un prompt…");
  await composer.fill("bozza prima sessione");

  await page.getByRole("button", { name: "Cambia sessione" }).click();
  await page.locator(".session-switcher-item", { hasText: "analisi qualità" }).click();
  await composer.fill("bozza seconda sessione");
  await page.getByRole("button", { name: "Cambia sessione" }).click();
  await page.locator(".session-switcher-item", { hasText: "osservabilità" }).click();
  assert.equal(await composer.inputValue(), "bozza prima sessione");

  // File inline, link Markdown e card relativa: download senza chiamare l'anteprima.
  for (const [label, expectedPath] of [
    ["Scarica: /workspace/planning/curricula/cv-tech-lead-spec-013-2026-09-24.pdf", "/workspace/planning/curricula/cv-tech-lead-spec-013-2026-09-24.pdf"],
    ["Scarica: /workspace/report.docx", "/workspace/report.docx"],
    ["Scarica: cv.PDF", "/workspace/data/cv.PDF"],
  ]) {
    const pendingDownload = page.waitForEvent("download");
    await page.getByRole("button", { name: label, exact: true }).click();
    const download = await pendingDownload;
    assert.equal(download.suggestedFilename(), expectedPath.split("/").pop());
    const downloadUrl = new URL(download.url());
    assert.equal(downloadUrl.pathname, "/api/v1/sessions/1/file/download");
    assert.equal(downloadUrl.searchParams.get("path"), expectedPath);
    assert.ok(!metadataPaths.includes(expectedPath));
    assert.equal(await page.getByRole("dialog", { name: "Anteprima file" }).count(), 0);
  }

  const previewLink = page.getByRole("button", { name: /Apri anteprima file: \/tmp\/mac-preview-browser\/report\.md/ });
  await previewLink.waitFor();
  await previewLink.click();
  const previewDialog = page.getByRole("dialog", { name: "Anteprima file" });
  await previewDialog.waitFor();
  assert.match(await previewDialog.locator(".preview-modified").innerText(), /22\/08\/2026/);
  await previewDialog.getByRole("heading", { name: "Report esterno" }).waitFor();

  // IMP-PW-01: la finestra di preview vive ora nel window manager globale
  // (fratello dello switch SessionList/Console in App()), non più nello
  // stato locale di Console — quindi sopravvive al remount di Console che
  // avviene con key={session.id} quando si cambia sessione dal menu di
  // cambio rapido. Il backdrop della preview intercetta di proposito i
  // click sul resto della UI finché resta aperta (comportamento invariato
  // rispetto a prima di questa fase: niente tray/minimizzazione ancora); i
  // due controlli sottostanti sono quindi raggiunti con dispatchEvent
  // invece di un click reale, per azionare lo stesso handler React che un
  // successivo layout con tray renderebbe cliccabile, senza anticipare qui
  // quella fase.
  await page.getByRole("button", { name: "Cambia sessione" }).dispatchEvent("click");
  await page.locator(".session-switcher-item", { hasText: "analisi qualità" }).dispatchEvent("click");
  await previewDialog.waitFor();
  await previewDialog.getByRole("heading", { name: "Report esterno" }).waitFor();
  assert.match(await previewDialog.locator(".preview-modified").innerText(), /22\/08\/2026/);
  // Torna alla sessione originale prima di proseguire con le verifiche che
  // seguono (fanno riferimento alla sessione "1").
  await page.getByRole("button", { name: "Cambia sessione" }).dispatchEvent("click");
  await page.locator(".session-switcher-item", { hasText: "osservabilità" }).dispatchEvent("click");
  await previewDialog.waitFor();
  await previewDialog.getByRole("heading", { name: "Report esterno" }).waitFor();

  const copyPreviewPath = previewDialog.getByRole("button", {
    name: "Copia percorso: /tmp/mac-preview-browser/report.md",
  });
  await copyPreviewPath.click();
  await previewDialog.locator(".preview-path-copy", { hasText: "Copiato!" }).waitFor();
  assert.equal(
    await page.evaluate(() => navigator.clipboard.readText()),
    "/tmp/mac-preview-browser/report.md",
  );
  await previewDialog.getByRole("button", { name: "Schermo intero" }).click();
  await page.locator(".help-modal-fullscreen").waitFor();
  await previewDialog.getByRole("button", { name: "Torna all'elenco" }).click();
  assert.equal(await previewDialog.count(), 0);

  const wrappedPreviewLink = page.getByRole("button", {
    name: "Apri anteprima file: /tmp/mac-preview-browser/chronicles/demo-chronicle-campana-v1.png",
  });
  await wrappedPreviewLink.click();
  await previewDialog.waitFor();
  assert.equal(
    metadataPaths.at(-1),
    "/tmp/mac-preview-browser/chronicles/demo-chronicle-campana-v1.png",
    "il backend deve ricevere il path ricomposto senza newline o indentazione TUI",
  );
  await previewDialog.getByRole("button", { name: "Torna all'elenco" }).click();

  await page.getByRole("button", { name: "Funzioni", exact: true }).click();
  const specialActions = page.locator(".special-actions");
  await specialActions.waitFor({ state: "visible" });
  const specialActionsBox = await specialActions.boundingBox();
  assert.ok(specialActionsBox && specialActionsBox.width <= 296, "il menu Funzioni deve restare entro il composer mobile");
  assert.equal(await page.getByRole("button", { name: "Clear", exact: true }).count(), 0, "Strumenti & Azioni deve partire nascosto");
  await page.locator(".special-section-toggle").click();
  await page.getByRole("button", { name: "Clear", exact: true }).click();
  await page.getByRole("button", { name: "Clear", exact: true }).waitFor();
  assert.deepEqual(commands.slice(-2), [
    { path: "/api/v1/sessions/1/input", body: { text: "/clear", attachment_ids: [], pane_id: "1" } },
    { path: "/api/v1/sessions/1/keys", body: { key: "Enter", confirmed: false, pane_id: "1" } },
  ]);
  await page.locator(".file-input").setInputFiles([
    { name: "Screenshot_20260809-013106-con-un-nome-molto-lungo.txt", mimeType: "text/plain", buffer: Buffer.from("uno") },
    { name: "Screenshot_20260809-013107-con-un-altro-nome-molto-lungo.txt", mimeType: "text/plain", buffer: Buffer.from("due") },
  ]);
  await page.locator(".attachment-chip").nth(1).waitFor();

  const widths = await page.evaluate(() => Object.fromEntries(
    ["html", ".console", ".composer", ".attachments", "textarea"].map((selector) => {
      const node = selector === "html" ? document.documentElement : document.querySelector(selector);
      return [selector, [node.scrollWidth, node.clientWidth]];
    }),
  ));
  assert.equal(widths.html[0] <= widths.html[1], true, `document overflow: ${JSON.stringify(widths)}`);
  assert.equal(widths[".console"][1] <= widths.html[1], true, `console oltre il viewport: ${JSON.stringify(widths)}`);
  assert.equal(widths[".composer"][1] <= widths.html[1], true, `composer oltre il viewport: ${JSON.stringify(widths)}`);
  assert.equal(await page.locator(".composer").evaluate((node) => getComputedStyle(node).overflowX), "visible");
  assert.equal(widths.textarea[0] <= widths.textarea[1], true, `textarea overflow: ${JSON.stringify(widths)}`);
  assert.equal(widths[".attachments"][0] > widths[".attachments"][1], true, "gli allegati devono scorrere dentro il form");

  // IMP-PW-04-FRONTEND: FavoritesModal dal menu Funzioni di Console (ADR
  // 015, GATE-PW-04) — apre un preferito già presente nel mock, poi lo
  // rimuove dalla lista.
  await page.getByRole("button", { name: "Preferiti", exact: true }).click();
  const favoritesModal = page.getByRole("dialog", { name: "Preferiti" });
  await favoritesModal.waitFor();
  const favoriteOpenButton = favoritesModal.locator('.favorites-item-open[title="/workspace/notes.md"]');
  await favoriteOpenButton.waitFor();
  assert.equal(await favoriteOpenButton.isDisabled(), false, "con una sessione attiva il bottone apri non deve essere disabilitato");
  await favoriteOpenButton.click();
  await favoritesModal.waitFor({ state: "detached" });
  const favoritePreviewDialog = page.getByRole("dialog", { name: "Anteprima file" });
  await favoritePreviewDialog.waitFor();
  await favoritePreviewDialog.getByRole("heading", { name: "Report esterno" }).waitFor();
  assert.match(await favoritePreviewDialog.locator("h2.preview-file-name").innerText(), /notes\.md/);
  await favoritePreviewDialog.getByRole("button", { name: "Torna all'elenco" }).click();
  assert.equal(await favoritePreviewDialog.count(), 0);

  await page.getByRole("button", { name: "Preferiti", exact: true }).click();
  await favoritesModal.waitFor();
  await favoritesModal.locator(".favorites-item").filter({ has: page.locator('[title="/workspace/notes.md"]') })
    .getByRole("button", { name: /Rimuovi dai preferiti/ })
    .click();
  await favoritesModal.locator(".favorites-empty").waitFor();
  assert.equal(await favoritesModal.locator(".favorites-item").count(), 0, "il preferito rimosso deve sparire dalla lista");
  assert.deepEqual(
    favoritesRequests.map((entry) => entry.method),
    ["DELETE"],
    "solo la DELETE del preferito esistente: l'apertura non crea un nuovo preferito",
  );
  await page.getByRole("button", { name: "Chiudi", exact: true }).click();
  assert.equal(await favoritesModal.count(), 0);

  // Un file WhatsApp con MIME generico viene caricato e riprodotto davvero.
  await page.locator(".file-input").setInputFiles({
    name: "PTT-voice.opus", mimeType: "application/octet-stream", buffer: opusAudio,
  });
  await page.getByRole("button", { name: "Ascolta PTT-voice.opus" }).click();
  const audioPlayer = page.getByRole("dialog", { name: "Anteprima file" }).locator("audio");
  await audioPlayer.waitFor();
  await audioPlayer.evaluate(async (audio) => { await audio.play(); });
  await page.waitForFunction(() => {
    const audio = document.querySelector("audio");
    return audio && audio.currentTime > 0 && Number.isFinite(audio.duration) && !audio.error;
  });
  await page.getByRole("dialog", { name: "Anteprima file" })
    .getByRole("button", { name: "Torna all'elenco" }).click();

  // IMP-PW-01-R1: una finestra di preview aperta non deve sopravvivere alla
  // perdita di identity. Riapriamo la preview (chiusa sopra) e simuliamo una
  // sessione scaduta facendo rispondere 401 al prossimo poll di
  // /api/v1/agent-statuses (già attivo in background per questa sessione
  // "codex"), esattamente il percorso di produzione che innesca
  // setUnauthorizedHandler → setIdentity(null) in App(). Nessuna chiamata
  // diretta a setIdentity: il 401 arriva da una richiesta reale già
  // intercettata sopra.
  await previewLink.dispatchEvent("click");
  await previewDialog.waitFor();
  await previewDialog.getByRole("heading", { name: "Report esterno" }).waitFor();
  forceSessionExpired = true;
  await page.getByRole("heading", { name: "Accedi", level: 1 }).waitFor({ timeout: 8_000 });
  assert.equal(await page.locator(".modal-backdrop").count(), 0, "la preview deve sparire quando la sessione scade");
  assert.equal(await previewDialog.count(), 0, "la preview non deve restare montata sopra il login");

  // La cronologia deve recuperarsi anche se il primo polling incontra il collector assente.
  forceSessionExpired = false;
  codexHistoryEnabled = true;
  await page.reload();
  const restoredPreferences = await openPreferences();
  assert.equal(await themeRadio("Fosforo ambra").isChecked(), true);
  assert.equal(await themeRoot.getAttribute("data-theme"), "phosphor");
  await page.emulateMedia({ colorScheme: "dark" });
  await themeRadio("Segui il sistema").check();
  await page.locator('html[data-theme="dark"]').waitFor();
  assert.equal(await soundPreference.isChecked(), true);
  await soundPreference.uncheck();
  await restoredPreferences.getByRole("button", { name: "Chiudi", exact: true }).click();
  await page.locator("button.session-card", { hasText: "osservabilità" }).click();
  await page.getByRole("button", { name: "Blocchi", exact: true }).click();
  await page.locator(".history-notice", { hasText: "temporaneamente" }).waitFor();
  codexHistoryAvailable = true;
  await page.getByText("Messaggio storico Codex numero 0", { exact: true }).waitFor({ timeout: 8_000 });
  assert.equal(await page.locator(".output .chat-block").count(), 40);
  assert.ok(historyPanes.includes("1"), "la richiesta storico deve seguire il pane selezionato");
  await page.locator(".history-notice", { hasText: "Cronologia parziale" }).waitFor();
  await page.getByRole("button", { name: "Cronologia", exact: true }).click();
  await page.getByText("Messaggio storico Codex numero 39", { exact: true }).waitFor();
  assert.equal(await fontSize(page.locator(".history-blocks .chat-block > pre").first()), 14);
  // Il dialogo live non fa parte della cronologia: deve restare leggibile
  // per intero anche con storico attivo e su un telefono da 320px.
  waitingAuthorization = true;
  await page.getByRole("button", { name: "Leggi richiesta completa" }).waitFor({ timeout: 8_000 });
  assert.equal(await beepCount(), 0, "disattivando la preferenza si torna al silenzio");
  if (await specialActions.isVisible()) await page.getByRole("button", { name: "Funzioni", exact: true }).click();
  assert.equal(await page.locator(".follow-output").count(), 0, "il follow non deve coprire i pulsanti di autorizzazione");
  await page.getByRole("button", { name: "Espandi output a schermo intero" }).click();
  assert.equal(await increaseFont.isVisible(), true);
  assert.equal(await resetFont.isVisible(), true);
  await page.locator(".auth-pending").screenshot({ path: "/tmp/mac-approval-card.png" });
  await page.getByRole("button", { name: "Riduci output", exact: true }).click();
  assert.ok(await page.locator(".auth-pending").evaluate(n => n.scrollWidth <= n.clientWidth));
  const longRequest = ["Would you like to run the following command?", "Motivo: verifica completa prima della rimozione", "$ python verify.py " + "argomento_".repeat(80), ...Array.from({ length: 70 }, (_, i) => `dettaglio autorizzazione ${i}`), "1. Yes, proceed", "2. No, and tell Codex what to do differently"].join("\n");
  await page.evaluate((content) => window.__consoleSocket.onmessage({ data: JSON.stringify({ type: "snapshot", sequence_id: 2, content }) }), longRequest);
  const keysBeforeReading = commands.length;
  await page.getByRole("button", { name: "Leggi richiesta completa" }).click();
  const screen = page.locator(".screen-text");
  await screen.waitFor();
  assert.equal(await fontSize(screen.locator("pre")), 14);
  assert.equal(await screen.locator("pre").textContent(), longRequest);
  await page.waitForFunction(() => document.querySelector(".screen-text").scrollHeight > document.querySelector(".screen-text").clientHeight);
  await page.waitForTimeout(900);
  assert.ok(resizes.some((resize) => resize.columns === 120 && resize.rows === 100));
  await screen.evaluate((node) => { node.scrollTop = 150; node.dispatchEvent(new Event("scroll")); });
  await page.waitForTimeout(100);
  const oldTop = await screen.evaluate((node) => node.scrollTop);
  await page.evaluate((content) => window.__consoleSocket.onmessage({ data: JSON.stringify({ type: "snapshot", sequence_id: 3, content: content + "\nnuovo dettaglio" }) }), longRequest);
  await page.waitForTimeout(100);
  assert.equal(await screen.evaluate((node) => node.scrollTop), oldTop);
  assert.equal(await screen.evaluate((node) => node.scrollWidth <= node.clientWidth), true);
  assert.equal(commands.length, keysBeforeReading, "leggere non deve inviare tasti o autorizzazioni");
  const initialTerminalResize = page.waitForResponse((response) => response.url().endsWith("/resize"));
  await page.getByRole("button", { name: "Terminale", exact: true }).click();
  await page.locator(".xterm-screen").waitFor();
  const terminal = await page.locator(".xterm").elementHandle();
  const initialColumns = (await initialTerminalResize).request().postDataJSON().columns;
  await page.emulateMedia({ colorScheme: "light" });
  await page.locator('html[data-theme="light"]').waitFor();
  await page.waitForFunction(() =>
    document.querySelector(".xterm-scrollable-element")?.style.backgroundColor === "rgb(246, 248, 252)",
  );
  assert.equal(await terminal.evaluate((node) => node.isConnected), true, "il tema si aggiorna senza rimontare xterm");
  const resizedTerminal = page.waitForResponse((response) => response.url().endsWith("/resize"));
  await increaseFont.click();
  assert.ok((await resizedTerminal).request().postDataJSON().columns < initialColumns);
  const restoredTerminal = page.waitForResponse((response) => response.url().endsWith("/resize"));
  await resetFont.click();
  assert.ok((await restoredTerminal).request().postDataJSON().columns > initialColumns);
  assert.equal(await terminal.evaluate((node) => node.isConnected), true);
  const terminalContent = Array.from({ length: 150 }, (_, i) => `riga terminale ${i}`).join("\n");
  await page.evaluate((content) => window.__consoleSocket.onmessage({ data: JSON.stringify({ type: "snapshot", sequence_id: 4, content }) }), terminalContent);
  await page.locator(".xterm-screen").hover();
  await page.waitForTimeout(300);
  await page.mouse.wheel(0, -160);
  await page.getByRole("button", { name: /Segui output/ }).waitFor();
  await page.evaluate((content) => window.__consoleSocket.onmessage({ data: JSON.stringify({ type: "snapshot", sequence_id: 5, content: content + "\nriga nuova" }) }), terminalContent);
  await page.waitForTimeout(300);
  assert.equal(await page.getByRole("button", { name: /Segui output/ }).isVisible(), true, "il ridisegno non deve riattivare il follow");
  await page.getByRole("button", { name: "Testo", exact: true }).click();
  await screen.waitFor();
  assert.equal(await fontSize(screen.locator("pre")), 13);

  const openSessionMenu = page.getByRole("button", { name: "Cambia sessione" });
  const archiveAction = page.getByRole("button", { name: "Archivia sessione corrente" });
  const archiveDialog = page.getByRole("dialog", { name: "Archivia osservabilità" });
  await openSessionMenu.click();
  await archiveAction.click();
  await archiveDialog.getByRole("button", { name: "Annulla" }).click();
  assert.equal(endedSessions.length, 0);
  await openSessionMenu.click();
  await archiveAction.click();
  await archiveDialog.getByRole("button", { name: "Archivia e termina tmux" }).click();
  const otherSession = page.locator("button.session-card", { hasText: "analisi qualità" });
  await otherSession.waitFor();
  assert.deepEqual(endedSessions, [
    { id: "1", body: { confirmed: true, agent_session_name: null, summary: "Riepilogo precompilato" } },
  ]);

  await otherSession.click();
  assert.equal(await page.getByRole("navigation", { name: "Sessioni visitate di recente" }).getByText("osservabilità").count(), 0);
  await openSessionMenu.click();
  const closeAction = page.getByRole("button", { name: "Chiudi sessione" });
  let confirmMessage;
  page.once("dialog", (dialog) => {
    confirmMessage = dialog.message();
    return dialog.dismiss();
  });
  await closeAction.click();
  assert.match(confirmMessage, /analisi qualità/);
  assert.equal(endedSessions.length, 1);

  failTermination = true;
  page.once("dialog", (dialog) => dialog.accept());
  await closeAction.click();
  await page.getByRole("alert").filter({ hasText: "Chiusura non riuscita" }).waitFor();
  failTermination = false;
  page.once("dialog", (dialog) => dialog.accept());
  await closeAction.click();
  await page.getByRole("heading", { name: "Sessioni", level: 1 }).waitFor();
  assert.deepEqual(endedSessions[1], { id: "2", body: { confirmed: true } });

  endedSessions.length = 0;
  role = "viewer";
  await page.reload();
  await otherSession.click();
  assert.equal(await resetFont.isDisabled(), true);
  await openSessionMenu.click();
  await page.getByRole("dialog", { name: "Cambia sessione" }).waitFor();
  assert.equal(await archiveAction.count(), 0);
  assert.equal(await closeAction.count(), 0);
  await context.close();
} finally {
  await browser.close();
}

console.log("Session console browser checks passed (document downloads, block preview, Unicode, drafts, Clear, attachment overflow, Codex history and recovery, full approval text, paused scroll, Opus upload and playback, session archive and close)");
