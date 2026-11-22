import assert from "node:assert/strict";
import { chromium } from "playwright";

const base = process.env.MAC_BROWSER_BASE_URL || "http://127.0.0.1:4174";
const browser = await chromium.launch({ headless: true, executablePath: process.env.MAC_BROWSER_EXECUTABLE || undefined });
try {
  for (const width of [320, 1024]) {
    const context = await browser.newContext({ viewport: { width, height: 800 }, locale: "it-IT", ignoreHTTPSErrors: true });
    const page = await context.newPage();
    const entries = [
      { id: "alive", session_id: "1", name: "Ancora attiva", directory: "/workspace", profile: "codex", provider_session_id: null, alive: true, last_seen_at: new Date().toISOString() },
      { id: "dead", session_id: "2", name: "Interrotta OOM", directory: "/workspace", profile: "codex", provider_session_id: "12345678-1234-1234-1234-123456789abc", alive: false, last_seen_at: new Date().toISOString() },
      { id: "dismiss", session_id: "3", name: "Da rimuovere", directory: "/workspace", profile: "shell", provider_session_id: null, alive: false, last_seen_at: new Date().toISOString() },
    ];
    const archives = [
      { id: "archived", name: "In archivio", directory: "/workspace", profile: "shell", archived_by: "admin", archived_at: new Date().toISOString() },
    ];
    const sessions = [];
    function addSession(id, name) {
      sessions.push({ id, name, attached: false, windows: 1, current_command: "bash", activity_at: new Date().toISOString(), hidden: false, profile: "shell" });
    }
    const mutations = [];
    await page.route("**/api/v1/**", (route) => {
      const path = new URL(route.request().url()).pathname;
      const json = (body, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
      if (path.endsWith("/auth/session")) return json({ username: "admin", role: "admin", csrf_token: "csrf" });
      if (path.endsWith("/config")) return json({ allowed_roots: ["/workspace"], workspace_presets: {} });
      if (path === "/api/v1/sessions") return json({ sessions });
      if (path.endsWith("/agent-statuses")) return json({ statuses: [] });
      if (path === "/api/v1/recovery") return json({ sessions: entries });
      if (path === "/api/v1/archives") return json({ archives });
      if (path === "/api/v1/archives/archived/restore") {
        assert.equal(route.request().method(), "POST");
        assert.equal(route.request().postDataJSON().confirmed, true);
        archives.pop();
        addSession("20", "Riaperta da archivio");
        return json({ accepted: true, session_id: "20" }, 201);
      }
      if (path.startsWith("/api/v1/recovery/")) {
        assert.equal(route.request().headers()["x-csrf-token"], "csrf");
        assert.equal(route.request().postDataJSON().confirmed, true);
        mutations.push(route.request().method());
        entries.splice(entries.findIndex((entry) => entry.id === path.split("/")[4]), 1);
        if (path.endsWith("/restore")) {
          addSession("10", "Ripresa da recupero");
          return json({ accepted: true, session_id: "10" }, 201);
        }
        return route.fulfill({ status: 204 });
      }
      return json({ detail: "not found" }, 404);
    });
    page.on("dialog", (dialog) => dialog.accept());
    await page.goto(base);
    await page.locator(".dashboard-more-actions").click();
    await page.getByRole("menuitem", { name: "Sessioni da recuperare" }).click();
    const modal = page.getByRole("dialog", { name: "Sessioni da recuperare" });
    await modal.getByText("Ancora attiva", { exact: true }).waitFor();
    const active = modal.locator("article", { hasText: "Ancora attiva" });
    assert.equal(await active.getByRole("button").count(), 0);
    await modal.locator("article", { hasText: "Da rimuovere" }).getByRole("button", { name: "Rimuovi riferimento" }).click();
    await modal.getByText("Da rimuovere", { exact: true }).waitFor({ state: "detached" });
    const box = await modal.boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= width + 1);
    await modal.locator("article", { hasText: "Interrotta OOM" }).getByRole("button", { name: "Riprendi", exact: true }).click();
    await modal.waitFor({ state: "detached" });
    await page.locator(".console-header").getByText("Ripresa da recupero", { exact: true }).waitFor();
    assert.deepEqual(mutations, ["DELETE", "POST"]);

    await page.getByRole("button", { name: "Indietro" }).click();
    await page.locator(".dashboard-more-actions").click();
    await page.getByRole("menuitem", { name: "Sessioni Archiviate" }).click();
    const archive = page.getByRole("dialog", { name: "Sessioni Archiviate" });
    await archive.getByRole("button", { name: "Ripristina", exact: true }).click();
    await archive.waitFor({ state: "detached" });
    await page.locator(".console-header").getByText("Riaperta da archivio", { exact: true }).waitFor();
    await context.close();
  }
  console.log("Session archive and recovery browser checks passed (mobile and desktop)");
} finally {
  await browser.close();
}
