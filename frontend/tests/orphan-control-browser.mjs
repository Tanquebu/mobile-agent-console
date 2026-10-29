import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { chromium } from "playwright";

const base = process.env.MAC_BROWSER_BASE_URL || "http://127.0.0.1:4175";
const fixture = JSON.parse(readFileSync(new URL("fixtures/host-observability-v2.json", import.meta.url), "utf8"));
const orphan = { pane_pid: 202, control_id: "a".repeat(64), age_seconds: 500, tasks: 22, memory_bytes: 5000000, memory_peak_bytes: 1000000000, swap_bytes: 80000000 };
const browser = await chromium.launch({ headless: true, executablePath: process.env.MAC_BROWSER_EXECUTABLE || undefined });
try {
  const context = await browser.newContext({ viewport: { width: 320, height: 720 }, locale: "it-IT", ignoreHTTPSErrors: true });
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  let items = [orphan];
  let enabled = true;
  let conflict = false;
  let finishStop;
  let hostCalls = 0;
  const stops = [];
  const snapshot = () => ({ ...fixture, schema_version: 3,
    tmux_orphans: { available: true, status: items.length ? "warning" : "ok", reasons: items.length ? ["tmux_orphan_detected"] : [], items, scanned_scopes: 6, truncated: false, state_age_seconds: 1 } });
  const json = (route, body, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
  await page.route("**/api/v1/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/v1/auth/session") return json(route, { username: "admin", role: "admin", csrf_token: "csrf" });
    if (path === "/api/v1/config") return json(route, { allowed_roots: ["/workspace"], workspace_presets: {}, host_observability_enabled: true, orphan_control_enabled: enabled });
    if (path === "/api/v1/sessions") return json(route, { sessions: [] });
    if (path === "/api/v1/agent-statuses") return json(route, { statuses: [] });
    if (path === "/api/v1/host-observability") { hostCalls++; return json(route, snapshot()); }
    if (path.endsWith("/202/terminate")) {
      assert.equal(request.method(), "POST");
      assert.equal(request.headers()["x-csrf-token"], "csrf");
      stops.push(request.postDataJSON());
      if (conflict) return json(route, { detail: "Scope changed" }, 409);
      await new Promise(resolve => { finishStop = resolve; });
      items = [];
      return json(route, { accepted: true });
    }
    return json(route, null);
  });
  const openHost = async () => {
    await page.goto(base);
    await page.locator("button.dashboard-more-actions").click();
    await page.getByRole("menuitem", { name: "Host", exact: true }).click();
    await page.locator("details.host-card", { hasText: "Scope tmux orfani" }).locator("summary").click();
  };
  await openHost();
  const stop = page.getByRole("button", { name: "Termina processi dello scope", exact: true });
  await stop.waitFor();
  assert.equal(hostCalls, 1);
  page.once("dialog", async dialog => { assert.match(dialog.message(), /PID 202/); assert.match(dialog.message(), /22/); await dialog.dismiss(); });
  await stop.click();
  assert.equal(stops.length, 0, "annullare la conferma non deve inviare alcuna mutazione");
  page.once("dialog", dialog => dialog.accept());
  await stop.click();
  await page.getByRole("button", { name: "Richiesta in corso…" }).waitFor();
  assert.ok(await page.getByRole("button", { name: "Richiesta in corso…" }).isDisabled());
  while (!finishStop) await page.waitForTimeout(10);
  assert.deepEqual(stops, [{ control_id: "a".repeat(64), confirmed: true }]);
  finishStop();
  await page.getByText("Nessuno scope sopravvissuto", { exact: false }).waitFor();
  assert.equal(hostCalls, 2, "dopo l'arresto richiesto va riletta la fotografia");
  items = [orphan]; conflict = true;
  await openHost();
  page.once("dialog", dialog => dialog.accept());
  await stop.click();
  await page.getByText("Il gruppo è cambiato o non risulta più orfano.", { exact: false }).waitFor();
  assert.equal(await page.locator(".host-item", { hasText: "Pane PID 202" }).count(), 1);
  assert.ok(await page.locator(".host-orphan-stop").evaluate(n => n.getBoundingClientRect().right <= window.innerWidth));
  items = [{ ...orphan, control_id: null }];
  await openHost();
  assert.ok(await stop.isDisabled(), "snapshot legacy senza identità non può terminare processi");
  enabled = false;
  await openHost();
  assert.equal(await page.locator(".host-orphan-stop").count(), 0);
  await context.close();
} finally { await browser.close(); }
console.log("Orphan control passed: explicit confirmation/cancel, CSRF, scope identity, busy state, host refresh, conflict, legacy snapshot, disabled feature, mobile layout.");
