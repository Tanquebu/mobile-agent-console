import assert from "node:assert/strict";
import { chromium } from "playwright";

const baseUrl = process.env.MAC_BROWSER_BASE_URL || "http://127.0.0.1:4174";
const browser = await chromium.launch({ headless: true, executablePath: process.env.MAC_BROWSER_EXECUTABLE || undefined });
const firstQuote = "Il **testo** da pubblicare, con `parole` e «citazioni».\nSeconda riga.\n\nSecondo paragrafo.";
const longQuote = "Testo integrale della citazione. ".repeat(50).trim();
const content = `Ecco il testo completo:\n\n> ${firstQuote.replaceAll("\n", "\n> ")}\n\nUna spiegazione esterna.\n\n> ${longQuote}\n\nFine del messaggio.`;
try {
  for (const width of [320, 1024]) {
    const context = await browser.newContext({ viewport: { width, height: 800 }, ignoreHTTPSErrors: true });
    const page = await context.newPage();
    await page.addInitScript(() => {
      window.__copied = [];
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: {
        writeText: async (text) => { window.__copied.push(text); },
      } });
      window.WebSocket = class {
        static OPEN = 1;
        readyState = 1;
        constructor() { setTimeout(() => this.onopen?.({}), 0); }
        close() {}
      };
    });
    await page.route("**/api/v1/**", (route) => {
      const path = new URL(route.request().url()).pathname;
      const json = (body, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
      if (path.endsWith("/auth/session")) return json({ username: "admin", role: "admin", csrf_token: "csrf" });
      if (path.endsWith("/config")) return json({ allowed_roots: ["/workspace"], workspace_presets: {}, codex_history_enabled: true });
      if (path === "/api/v1/sessions") return json({ sessions: [{ id: "1", name: "quote-test", attached: false, windows: 1, current_command: "codex", hidden: false }] });
      if (path.endsWith("/agent-statuses")) return json({ statuses: [] });
      if (path.endsWith("/favorites")) return json({ favorites: [] });
      if (path.endsWith("/panes")) return json({ panes: [{ id: "1", window_index: 0, pane_index: 0, command: "codex", active: true, width: 80, height: 24 }] });
      if (path.endsWith("/codex-history")) return json({ session_id: "1", collected_at: new Date().toISOString(), source_updated_at: new Date().toISOString(), truncated: false, messages: [{ id: "quote-message", role: "assistant", kind: "message", pending: false, content }] });
      return json({ detail: "not found" }, 404);
    });
    await page.goto(baseUrl);
    await page.locator("button.session-card", { hasText: "quote-test" }).click();
    const block = page.locator(".chat-block.agent", { hasText: "Ecco il testo completo" });
    await block.waitFor();
    assert.equal(await block.locator(".chat-quote-copy").count(), 0, "No partial copies in collapsed messages");
    await block.getByRole("button", { name: "Espandi", exact: true }).click();
    const quotes = block.locator("blockquote");
    assert.equal(await quotes.count(), 2);
    await quotes.nth(0).getByRole("button", { name: "Copia citazione", exact: true }).click();
    assert.equal(await page.evaluate(() => window.__copied.at(-1)), "Il testo da pubblicare, con parole e «citazioni». Seconda riga.\n\nSecondo paragrafo.");
    await quotes.nth(0).getByRole("button", { name: "Citazione copiata", exact: true }).waitFor();
    await quotes.nth(1).getByRole("button", { name: "Copia citazione", exact: true }).click();
    assert.equal(await page.evaluate(() => window.__copied.at(-1)), longQuote);
    await block.getByRole("button", { name: "Copia pulito", exact: true }).click();
    assert.match(await page.evaluate(() => window.__copied.at(-1)), /Ecco il testo completo/);
    const box = await quotes.nth(1).boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= width + 1);
    await page.screenshot({ path: `/tmp/mac-quote-copy-${width}.png` });
    await context.close();
  }
  console.log("Quote copy browser checks passed (mobile and desktop)");
} finally {
  await browser.close();
}
