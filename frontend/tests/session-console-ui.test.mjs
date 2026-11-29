import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
const styles = readFileSync(new URL("../src/styles.css", import.meta.url), "utf8");
const consoleView = app.slice(app.indexOf("function Console("), app.indexOf("export default function App()"));
const rootApp = app.slice(app.indexOf("export default function App()"));

test("i nomi sessione Unicode sono normalizzati e validati anche nel client", () => {
  assert.match(app, /SESSION_NAME_PATTERN = \/\^\[\\p\{L\}\\p\{N\}_-\]/);
  assert.match(app, /trim\(\)\.normalize\("NFC"\)/);
  assert.match(app, /SESSION_NAME_HINT/);
});

test("la bozza testuale resta separata per session id e non usa persistenza", () => {
  const draftState = rootApp.slice(
    rootApp.indexOf("function setSessionDraft("),
    rootApp.indexOf("useEffect(() =>", rootApp.indexOf("function setSessionDraft(")),
  );
  assert.match(rootApp, /draftsBySession/);
  assert.match(rootApp, /draft=\{draftsBySession\[active\.id\] \?\? ""\}/);
  assert.match(rootApp, /onDraftChange=\{\(draft\) => setSessionDraft\(active\.id, draft\)\}/);
  assert.match(consoleView, /value=\{draft\}[\s\S]*onChange=\{\(event\) => onDraftChange\(event\.target\.value\)\}/);
  assert.doesNotMatch(draftState, /localStorage|sessionStorage|indexedDB/);
});

test("la vista Blocchi mantiene il punto di lettura quando Segui output è in pausa", () => {
  assert.match(consoleView, /if \(followingOutput && outputRef\.current\) \{[\s\S]*scrollTop = outputRef\.current\.scrollHeight/);
  assert.doesNotMatch(consoleView, /scrollTop \+=/);
  assert.match(styles, /\.output \{[^}]*overflow-anchor: none/);
});

test("Clear e Model inviano testo ed Enter come operazioni distinte solo nei controlli agentici", () => {
  assert.match(consoleView, /await queueText\(session\.id, "\/clear", \[\], paneId \|\| undefined\);[\s\S]*await queueKey\("Enter"\)/);
  assert.match(consoleView, /await queueText\(session\.id, "\/model", \[\], paneId \|\| undefined\);[\s\S]*await queueKey\("Enter"\)/);
  assert.match(consoleView, /const agenticStatus = agentic \|\| opencode;/);
  assert.match(consoleView, /\{agenticStatus && \([\s\S]*onClick=\{\(\) => void runClear\(\)\}[\s\S]*\{clearing \? "Clear…" : "Clear"\}/);
  assert.match(consoleView, /\{agenticStatus && \([\s\S]*onClick=\{\(\) => void runModel\(\)\}[\s\S]*\{changingModel \? "Model…" : "Model"\}/);
  assert.match(consoleView, /disabled=\{connection === "closed" \|\| compacting \|\| clearing \|\| changingModel\}/);
  assert.doesNotMatch(consoleView, /sendText\([^\n]*"\/clear[^\n]*Enter/);
  assert.doesNotMatch(consoleView, /sendText\([^\n]*"\/model[^\n]*Enter/);
});

test("testo e tasti passano da un'unica coda, l'Enter non supera il testo", () => {
  assert.match(consoleView, /const run = controlQueueRef\.current\.then\(task, task\);/);
  assert.match(consoleView, /await sendText\(\.\.\.args\);\s*lastTextAtRef\.current = Date\.now\(\);/);
  assert.match(consoleView, /lastTextAtRef\.current \+ TEXT_SETTLE_MS - Date\.now\(\)[\s\S]*await sendKey\(session\.id, key, confirmed, target\)/);
  assert.match(consoleView, /async function pressEnter\(\) \{[\s\S]*?await queueKey\("Enter"\)/);
  assert.doesNotMatch(consoleView, /await sendEnter\(/);
});

test("il selettore Allega abilita MP3 e MP4", () => {
  assert.match(consoleView, /accept="[^"]*\.mp3[^"]*audio\/mpeg/);
  assert.match(consoleView, /accept="[^"]*\.mp4[^"]*video\/mp4/);
});

test("il riepilogo archivio è richiesto all'agente con un'azione esplicita", () => {
  assert.match(consoleView, /await sendArchiveSummaryPrompt\(session\.id, paneId \|\| undefined\)/);
  assert.match(consoleView, /Prepara riepilogo archivio/);
  assert.match(consoleView, /\{agenticStatus && \([\s\S]*sendArchiveSummaryInstructions/);
});

test("la modale archivio precompila una bozza revisionabile e persiste i campi espliciti", () => {
  const archiveCreate = app.slice(
    app.indexOf("function ArchiveSessionModal("),
    app.indexOf("function ArchiveModal("),
  );
  assert.match(archiveCreate, /fetchArchiveDraft\(session\.id\)/);
  assert.match(archiveCreate, /setSummary\(draft\.summary \?\? ""\)/);
  assert.match(archiveCreate, /await archiveSession\(session\.id, agentSessionName, summary\)/);
  assert.match(archiveCreate, /maxLength=\{128\}/);
  assert.match(archiveCreate, /maxLength=\{2000\}/);
  assert.match(app, /item\.agent_session_name,[\s\S]*item\.summary,[\s\S]*item\.directory/);
});

test("le modali restano sopra la barra azioni della dashboard", () => {
  const dashboardLayer = Number(styles.match(/\.dashboard-actions-wrap \{[^}]*z-index: (\d+)/)?.[1]);
  const modalLayer = Number(styles.match(/\.modal-backdrop \{[^}]*z-index: (\d+)/)?.[1]);
  assert.ok(Number.isFinite(dashboardLayer));
  assert.ok(Number.isFinite(modalLayer));
  assert.ok(modalLayer > dashboardLayer);
});

test("la punteggiatura di fine frase non entra nei link automatici", () => {
  const start = app.indexOf("function parseInlineTokens(");
  const source = app.slice(start, app.indexOf("\n}\n", start) + 3);
  const js = ts.transpileModule(source, { compilerOptions: { target: "ES2022" } }).outputText;
  const parse = new Function(`${js}; return parseInlineTokens;`)();
  for (const tail of [",", ".", ":", ";", "!", "?", "...", "…"]) {
    assert.deepEqual(parse(`vedi https://example.test:8445${tail} poi`), [
      { type: "text", value: "vedi " },
      { type: "url", href: "https://example.test:8445" },
      { type: "text", value: tail },
      { type: "text", value: " poi" },
    ]);
  }
  assert.deepEqual(parse("https://example.test/a.b,c?x=1:2"), [
    { type: "url", href: "https://example.test/a.b,c?x=1:2" },
  ]);
});
