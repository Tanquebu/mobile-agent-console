import assert from "node:assert/strict";
import { chromium } from "playwright";

const base = process.env.MAC_BROWSER_BASE_URL || "http://127.0.0.1:4175";
const browser = await chromium.launch({ headless: true, executablePath: process.env.MAC_BROWSER_EXECUTABLE || undefined });
async function assertSingleDiskWarningLine(card) {
  const line = card.locator(".disk-warning-line");
  await line.waitFor();
  assert.ok(await line.evaluate(node => {
    const title = node.firstElementChild.getBoundingClientRect();
    return [...node.children].every(child => {
      const bounds = child.getBoundingClientRect();
      return bounds.top >= title.top - 2 && bounds.bottom <= title.bottom + 2;
    });
  }), "l'avviso e tutte le misure occupano una sola riga");
}
try {
  for (const width of [320, 1440]) {
    const context = await browser.newContext({ viewport: { width, height: 900 }, locale: "it-IT", ignoreHTTPSErrors: true });
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    await page.addInitScript(compact => {
      if (compact) localStorage.setItem("mac-dashboard-density", "compact");
      window.WebSocket = class {
        constructor() { setTimeout(() => { this.onopen?.({}); this.onmessage?.({ data: JSON.stringify({ type: "snapshot", sequence_id: 1, content: "Output di prova" }) }); }, 0); }
        close() {}
      };
    }, width === 320);
    let critical = false;
    let stale = false;
    let viewer = false;
    let failDisk = false;
    let finishCpu;
    let refreshCalls = [];
    const cpu = () => ({ schema_version: 1, collected_at: new Date().toISOString(), available: true, cpu_count: 4, used_percent: critical ? 96 : 25, alert: critical });
    const disk = () => ({ schema_version: 1, collected_at: new Date().toISOString(), stale, min_free_bytes: 5368709120, max_used_percent: null,
      filesystems: [
        { label: "Sistema", available: true, total_bytes: 40000000000, free_bytes: critical ? 1000000000 : 20000000000, used_percent: critical ? 97 : 50, alert: critical, reasons: critical ? ["min_free"] : [] },
        { label: "Workspace", available: true, total_bytes: 40000000000, free_bytes: 10000000000, used_percent: 75, alert: false, reasons: [] },
      ] });
    const json = (route, body, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
    await page.route("**/api/v1/**", async route => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path === "/api/v1/auth/session") return json(route, { username: "admin", role: viewer ? "viewer" : "admin", csrf_token: "csrf-test" });
      if (path === "/api/v1/config") return json(route, { allowed_roots: ["/workspace"], workspace_presets: {}, resource_refresh_enabled: true });
      if (path === "/api/v1/cpu-load") return json(route, cpu());
      if (path === "/api/v1/disk-space") return json(route, disk());
      if (path.endsWith("/refresh")) {
        refreshCalls.push(path);
        assert.equal(request.method(), "POST");
        assert.equal(request.headers()["x-csrf-token"], "csrf-test");
        if (path === "/api/v1/cpu-load/refresh") {
          await new Promise(resolve => { finishCpu = resolve; });
          return json(route, { ...cpu(), used_percent: 35, alert: false });
        }
        if (failDisk) return json(route, { detail: "Resource collector unavailable" }, 503);
        const value = disk(); if (critical) value.filesystems[0].free_bytes = 3000000000;
        return json(route, value);
      }
      if (path === "/api/v1/sessions") return json(route, { sessions: [{ id: "1", name: "test risorse", attached: false, windows: 1, current_command: "codex", activity_at: new Date().toISOString(), hidden: false }] });
      if (path.endsWith("/panes")) return json(route, { panes: [{ id: "1", window_index: 0, pane_index: 0, active: true, command: "codex", width: 80, height: 24 }] });
      if (path.endsWith("/resize")) return route.fulfill({ status: 202, body: "" });
      if (path.endsWith("/agent-statuses")) return json(route, { statuses: [] });
      if (path.endsWith("/provider-rate-limits") || path.endsWith("/orchestrator-state")) return json(route, null);
      return json(route, { detail: "not found" }, 404);
    });
    await page.goto(base);
    await page.locator("button.session-card").waitFor();
    await page.locator(".disk-alert.healthy").waitFor();
    assert.match(await page.locator(".disk-alert.healthy").innerText(), /19 GB/);
    assert.equal(await page.locator(".cpu-alert").count(), 0);
    await page.locator("button.session-card").click();
    const consoleCard = width < 1000 ? ".console-header .disk-alert.healthy" : ".console-sidebar-right .disk-alert.healthy";
    await page.locator(consoleCard).waitFor();
    stale = true;
    await page.reload();
    await page.locator(".disk-alert.stale").getByText(/Dato non aggiornato/).waitFor();
    stale = false;
    critical = true;
    await page.goto(base);
    await page.getByRole("button", { name: "Aggiorna misura CPU" }).waitFor();
    await page.getByRole("button", { name: "Aggiorna spazio disco" }).waitFor();
    assert.equal(await page.locator(".cpu-alert").count(), 1);
    const diskWarning = page.locator(".disk-alert").filter({ has: page.getByText("Spazio disco in esaurimento") });
    for (const label of ["Mezzanotte", "Fosforo ambra"]) {
      await page.getByRole("button", { name: "Altre azioni" }).click();
      await page.getByRole("menuitem", { name: "Preferenze" }).click();
      const preferences = page.getByRole("dialog", { name: "Preferenze" });
      if (width === 320) await page.setViewportSize({ width: 448, height: 900 });
      const namesFit = await preferences.locator(".theme-options label").evaluateAll(labels => labels.every(label => {
        const range = document.createRange();
        range.selectNodeContents(label.lastChild);
        const bounds = label.getBoundingClientRect();
        return [...range.getClientRects()].every(rect => rect.left >= bounds.left && rect.right <= bounds.right);
      }));
      assert.ok(namesFit, "i nomi dei temi restano nei riquadri delle Preferenze");
      await preferences.getByRole("radio", { name: label, exact: true }).check();
      await preferences.getByRole("button", { name: "Chiudi", exact: true }).click();
      if (width === 320) await page.setViewportSize({ width, height: 900 });
      const header = await page.locator(".topbar").boundingBox();
      const warning = await diskWarning.boundingBox();
      assert.ok(warning.y - (header.y + header.height) >= 8, `${label}: l’avviso disco deve essere separato dall’intestazione`);
    }
    if (width === 320) {
      await assertSingleDiskWarningLine(diskWarning);
      assert.ok(await diskWarning.locator(".disk-warning-line").evaluate(node => {
        node.scrollLeft = node.scrollWidth;
        return node.scrollLeft > 0;
      }), "le misure fuori schermo sono consultabili scorrendo");
    } else {
      assert.equal(await diskWarning.locator(".disk-warning-line").count(), 0);
    }
    await page.screenshot({ path: "/tmp/mac-resource-dashboard.png" });
    assert.ok(await page.locator(".disk-alert").evaluateAll(nodes => nodes.every(n => n.getBoundingClientRect().right <= window.innerWidth && n.scrollWidth <= n.clientWidth)));
    await page.getByRole("button", { name: "Aggiorna misura CPU" }).click();
    await page.getByRole("button", { name: "Aggiornamento misura in corso" }).waitFor();
    assert.ok(await page.getByRole("button", { name: "Aggiornamento misura in corso" }).isDisabled());
    while (!finishCpu) await page.waitForTimeout(10);
    finishCpu();
    await page.locator(".cpu-alert").waitFor({ state: "detached" });
    assert.deepEqual(refreshCalls, ["/api/v1/cpu-load/refresh"]);
    await page.getByRole("button", { name: "Aggiorna spazio disco" }).click();
    await page.locator(".disk-alert", { hasText: "2.8 GB" }).waitFor();
    failDisk = true;
    await page.getByRole("button", { name: "Aggiorna spazio disco" }).click();
    await page.getByText("Aggiornamento non riuscito. Riprova.").waitFor();
    assert.ok((await page.locator(".disk-alert").innerText()).includes("2.8 GB"), "un errore conserva la misura precedente");
    await page.locator("button.session-card").click();
    const consoleContainer = width < 1000 ? ".console-header" : ".console-sidebar-right";
    await page.locator(`${consoleContainer} .cpu-alert`).waitFor();
    assert.equal(await page.locator(`${consoleContainer} .disk-alert`).count(), 2);
    await assertSingleDiskWarningLine(diskWarning);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
    await page.screenshot({ path: "/tmp/mac-resource-alerts.png" });
    critical = false;
    failDisk = false;
    await page.getByRole("button", { name: "Aggiorna spazio disco" }).click();
    await page.locator(consoleCard).waitFor();
    assert.match(await page.locator(consoleCard).innerText(), /19 GB/, "la card resta dopo la pulizia disco");
    viewer = true;
    await page.reload();
    await page.locator(".disk-alert.healthy").waitFor();
    assert.equal(await page.locator(".resource-refresh").count(), 0, "viewer non può forzare misure host");
    await context.close();
  }
} finally { await browser.close(); }
console.log("Resource alerts passed: visible when healthy and after cleanup, stale, critical CPU/disk, real POST+CSRF, busy state, update, failure, console mobile/desktop, viewer, 320px/1440px layout.");
