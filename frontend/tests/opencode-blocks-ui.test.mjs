import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const tsModule = ts.default ?? ts;

const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
const fixturesDir = new URL("fixtures/opencode-tui/", import.meta.url);
const consoleView = app.slice(app.indexOf("function Console("), app.indexOf("export default function App()"));
// IMP-PW-01: l'apertura/rendering della preview dai blocchi è stata sollevata
// dallo stato locale di Console a un unico window manager, colocato subito
// prima di PreviewModal.
const previewWindowManager = app.slice(
  app.indexOf("type PreviewWindowState ="),
  app.indexOf("function PreviewModal("),
);

// Stessa convenzione di budget-view.test.mjs: il parser opencode è una
// funzione pura senza JSX/React, quindi la estraiamo dal sorgente e la
// eseguiamo davvero sulle fixture reali della TUI OpenCode, invece di
// limitarci a cercare stringhe.
function extractFunction(source, name) {
  const marker = `function ${name}(`;
  const start = source.indexOf(marker);
  assert.ok(start >= 0, `funzione non trovata nel sorgente: ${name}`);
  const braceStart = source.indexOf("{", start);
  let depth = 0;
  let i = braceStart;
  for (; i < source.length; i += 1) {
    if (source[i] === "{") depth += 1;
    else if (source[i] === "}") {
      depth -= 1;
      if (depth === 0) break;
    }
  }
  assert.ok(depth === 0, `parentesi non bilanciate per ${name}`);
  return source.slice(start, i + 1);
}

function loadOpenCodeBlocks() {
  const ansiMarker = "const ANSI_SEQUENCE =";
  const ansiStart = app.indexOf(ansiMarker);
  assert.ok(ansiStart >= 0, "costante ANSI_SEQUENCE non trovata nel sorgente");
  const ansi = app.slice(ansiStart, app.indexOf("\n", ansiStart));
  const thresholdMarker = "const BLOCK_COLLAPSE_THRESHOLD =";
  const thresholdStart = app.indexOf(thresholdMarker);
  assert.ok(thresholdStart >= 0, "costante BLOCK_COLLAPSE_THRESHOLD non trovata nel sorgente");
  const threshold = app.slice(thresholdStart, app.indexOf("\n", thresholdStart));
  const chrome = extractFunction(app, "opencodeChrome");
  const blocks = extractFunction(app, "opencodeChatBlocks");
  const snippet = `${ansi}\n${threshold}\n\n${chrome}\n\n${blocks}\n\nmodule.exports = { opencodeChrome, opencodeChatBlocks };\n`;
  const { outputText } = tsModule.transpileModule(snippet, {
    compilerOptions: { module: tsModule.ModuleKind.CommonJS, target: tsModule.ScriptTarget.ES2022 },
  });
  const module = { exports: {} };
  // eslint-disable-next-line no-new-func
  new Function("module", "exports", outputText)(module, module.exports);
  return module.exports;
}

const opencode = loadOpenCodeBlocks();

function fixture(name) {
  return readFileSync(new URL(name, fixturesDir), "utf8");
}

test("la vista Blocchi è abilitata per OpenCode via agenticView, senza estendere agentic", () => {
  assert.match(consoleView, /const agenticStatus = agentic \|\| opencode;/);
  assert.match(consoleView, /const agenticView = agenticStatus;/);
  assert.match(consoleView, /\{agenticView && \(\s*<span className="output-mode"/);
  assert.match(consoleView, /outputMode === "blocks" && agenticView/);
  // agentic resta riservato ai provider con classificatore backend; opencode
  // estende lo stato via agenticStatus (Compact/Clear sono comandi TUI validi).
  assert.match(consoleView, /const agentic = \/codex\|claude\|agy\|antigravity\/i\.test\(session\.current_command\);/);
});

test("chatBlocks indirizza il provider opencode al parser dedicato", () => {
  assert.match(app, /if \(\/opencode\/i\.test\(provider\)\) return opencodeChatBlocks\(content\);/);
});

test("chatBlocks rimuove ANSI anche dal contenuto salvato nei blocchi generici", () => {
  const ansiStart = app.indexOf("const ANSI_SEQUENCE =");
  const ansi = app.slice(ansiStart, app.indexOf("\n", ansiStart));
  const thresholdStart = app.indexOf("const BLOCK_COLLAPSE_THRESHOLD =");
  const threshold = app.slice(thresholdStart, app.indexOf("\n", thresholdStart));
  const chat = extractFunction(app, "chatBlocks");
  const snippet = `${ansi}\n${threshold}\nconst opencodeChatBlocks = () => [];\nconst chatLines = (content) => content.split("\\n");\n${chat}\nmodule.exports = { chatBlocks };\n`;
  const { outputText } = tsModule.transpileModule(snippet, {
    compilerOptions: { module: tsModule.ModuleKind.CommonJS, target: tsModule.ScriptTarget.ES2022 },
  });
  const module = { exports: {} };
  // eslint-disable-next-line no-new-func
  new Function("module", "exports", outputText)(module, module.exports);
  const blocks = module.exports.chatBlocks("\u001b[32m• risposta visibile\u001b[0m", "codex");
  assert.equal(blocks[0].content, "• risposta visibile");
  assert.doesNotMatch(blocks[0].content, /\u001b/);
});

test("turno completato: utente, esecuzione tool, risposta e attività in blocchi distinti", () => {
  const blocks = opencode.opencodeChatBlocks(fixture("04-completato.txt"));
  assert.deepEqual(blocks.map((block) => block.kind), ["user", "activity", "agent", "activity"]);
  assert.equal(blocks[0].content, "Quante righe ha dati.txt? Rispondi in una riga.");
  assert.ok(blocks[1].content.includes("$ wc -l /workspace/progetto/dati.txt"), "il comando shell resta in attività");
  assert.ok(blocks[1].content.includes("2 /workspace/progetto/dati.txt"), "l'output del comando resta in attività");
  assert.equal(blocks[2].content, "2 righe.");
  assert.ok(blocks[3].content.includes("▣  Build · Big Pickle · 10.1s"));
});

test("frame idle e prompt non inviato non producono blocchi (chrome ripetuto filtrato)", () => {
  assert.equal(opencode.opencodeChatBlocks(fixture("01-idle.txt")).length, 0, "idle non deve mostrare messaggi finti");
  assert.equal(opencode.opencodeChatBlocks(fixture("02-prompt-inserito.txt")).length, 0, "il draft non inviato non è un messaggio utente");
});

test("turno attivo: solo prompt utente e attività di build", () => {
  const blocks = opencode.opencodeChatBlocks(fixture("03-attivo.txt"));
  assert.deepEqual(blocks.map((block) => block.kind), ["user", "activity"]);
  assert.ok(blocks[1].content.includes("Build · Big Pickle"));
});

test("richiesta di autorizzazione: il dialog Permission required resta visibile", () => {
  const blocks = opencode.opencodeChatBlocks(fixture("07-autorizzazione.txt"));
  assert.deepEqual(blocks.map((block) => block.kind), ["user", "activity"]);
  assert.ok(blocks[1].content.includes("Permission required"), "il dialog di autorizzazione non deve sparire");
  assert.ok(blocks[1].content.includes("Allow once"));
  assert.ok(blocks[1].content.includes("$ wc -l f.txt"));
});

test("interruzione: l'output compresso del tool e lo stato interrupted restano attività", () => {
  const confirm = opencode.opencodeChatBlocks(fixture("05-conferma-interrupt.txt"));
  assert.deepEqual(confirm.map((block) => block.kind), ["activity"]);
  assert.ok(confirm[0].content.includes("Click to expand"));
  const interrupted = opencode.opencodeChatBlocks(fixture("06-interrotto.txt"));
  assert.deepEqual(interrupted.map((block) => block.kind), ["activity"]);
  assert.ok(interrupted[0].content.includes("interrupted"));
});

test("il chrome della TUI è riconosciuto esplicitamente", () => {
  assert.ok(opencode.opencodeChrome("╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀"));
  assert.ok(opencode.opencodeChrome("tab agents  ctrl+p commands"));
  assert.ok(opencode.opencodeChrome("   ● Tip Run /connect to add an AI provider and start coding"));
  assert.ok(opencode.opencodeChrome("/workspace/progetto  8.5K (4%)  ctrl+p commands"));
  assert.ok(opencode.opencodeChrome("   ⬝⬝⬝⬝⬝⬝⬝⬝  esc again to interrupt"));
  assert.ok(!opencode.opencodeChrome("Quante righe ha dati.txt? Rispondi in una riga."));
  assert.ok(!opencode.opencodeChrome("2 righe."));
});

test("la vista Blocchi usa lo storico OpenCode persistito quando disponibile", () => {
  assert.match(consoleView, /fetchOpencodeHistory\(session\.id\)/);
  assert.match(consoleView, /opencode && opencodeHistory && opencodeHistory\.blocks\.length > 0/);
});

test("il parser Markdown inline riconosce testo formattato, link e codice", () => {
  const inlineFn = extractFunction(app, "parseInlineTokens");
  const { outputText } = tsModule.transpileModule(`${inlineFn}\nmodule.exports = { parseInlineTokens };\n`, {
    compilerOptions: { module: tsModule.ModuleKind.CommonJS, target: tsModule.ScriptTarget.ES2022 },
  });
  const module = { exports: {} };
  // eslint-disable-next-line no-new-func
  new Function("module", "exports", outputText)(module, module.exports);
  const tokens = module.exports.parseInlineTokens("Test **grassetto**, *corsivo*, `codice` e [sito](https://example.com)");
  assert.equal(tokens.length, 8);
  assert.equal(tokens[1].type, "bold");
  assert.equal(tokens[1].value, "grassetto");
  assert.equal(tokens[3].type, "italic");
  assert.equal(tokens[3].value, "corsivo");
  assert.equal(tokens[5].type, "code");
  assert.equal(tokens[5].value, "codice");
  assert.equal(tokens[7].type, "link");
  assert.equal(tokens[7].text, "sito");
  assert.equal(tokens[7].href, "https://example.com");

  const nested = module.exports.parseInlineTokens("**Per X partirei con il *ready-made agent*.** Resto");
  assert.equal(nested[0].type, "bold");
  assert.equal(nested[0].value, "Per X partirei con il *ready-made agent*.");
  const inner = module.exports.parseInlineTokens(nested[0].value);
  assert.equal(inner[1].type, "italic");
  assert.equal(inner[1].value, "ready-made agent");
  const nestedItalic = module.exports.parseInlineTokens("*Per X il **ready-made agent**.* fine");
  assert.equal(nestedItalic[0].type, "italic");
  assert.equal(nestedItalic[0].value, "Per X il **ready-made agent**.");
  const plain = module.exports.parseInlineTokens("*uno* e *due*");
  assert.deepEqual(plain.map((t) => t.type), ["italic", "text", "italic"]);
});

test("il parser Markdown a blocchi separa code fence, elenchi e titoli", () => {
  const blockFn = extractFunction(app, "parseMarkdownBlocks");
  const { outputText } = tsModule.transpileModule(`${blockFn}\nmodule.exports = { parseMarkdownBlocks };\n`, {
    compilerOptions: { module: tsModule.ModuleKind.CommonJS, target: tsModule.ScriptTarget.ES2022 },
  });
  const module = { exports: {} };
  // eslint-disable-next-line no-new-func
  new Function("module", "exports", outputText)(module, module.exports);
  const text = `# Titolo
Paragrafo introduttivo

- Punto A
- Punto B

\`\`\`bash
echo 123
\`\`\`
`;
  const blocks = module.exports.parseMarkdownBlocks(text);
  assert.equal(blocks[0].type, "heading");
  assert.equal(blocks[0].text, "Titolo");
  assert.equal(blocks[1].type, "paragraph");
  assert.equal(blocks[2].type, "ul");
  assert.deepEqual(blocks[2].items, ["Punto A", "Punto B"]);
  assert.equal(blocks[3].type, "code_block");
  assert.equal(blocks[3].lang, "bash");
  assert.equal(blocks[3].code, "echo 123");
});

test("il parser Markdown a blocchi riconosce tabelle GFM e righe orizzontali", () => {
  const blockFn = extractFunction(app, "parseMarkdownBlocks");
  const { outputText } = tsModule.transpileModule(`${blockFn}\nmodule.exports = { parseMarkdownBlocks };\n`, {
    compilerOptions: { module: tsModule.ModuleKind.CommonJS, target: tsModule.ScriptTarget.ES2022 },
  });
  const module = { exports: {} };
  // eslint-disable-next-line no-new-func
  new Function("module", "exports", outputText)(module, module.exports);

  const tableText = `| Nome | Spesa | Stato |
|:-----|:-----:|------:|
| Panino | 6 | ok |
| Caffe' | 1,2 | -- |
`;
  const tableBlocks = module.exports.parseMarkdownBlocks(tableText);
  assert.equal(tableBlocks.length, 1);
  assert.equal(tableBlocks[0].type, "table");
  assert.deepEqual(tableBlocks[0].header, ["Nome", "Spesa", "Stato"]);
  assert.deepEqual(tableBlocks[0].align, ["left", "center", "right"]);
  assert.deepEqual(tableBlocks[0].rows[0], ["Panino", "6", "ok"]);
  assert.deepEqual(tableBlocks[0].rows[1], ["Caffe'", "1,2", "--"]);

  const hrText = "Prima riga\n\n---\n\nDopo la riga";
  const hrBlocks = module.exports.parseMarkdownBlocks(hrText);
  assert.deepEqual(hrBlocks.map((block) => block.type), ["paragraph", "hr", "paragraph"]);
});

test("una riga con pipe senza separatore GFM resta un paragrafo e il parser avanza", () => {
  const blockFn = extractFunction(app, "parseMarkdownBlocks");
  const { outputText } = tsModule.transpileModule(`${blockFn}\nmodule.exports = { parseMarkdownBlocks };\n`, {
    compilerOptions: { module: tsModule.ModuleKind.CommonJS, target: tsModule.ScriptTarget.ES2022 },
  });
  const module = { exports: {} };
  // eslint-disable-next-line no-new-func
  new Function("module", "exports", outputText)(module, module.exports);
  const blocks = module.exports.parseMarkdownBlocks("cmd | grep foo\n\nTesto successivo");
  assert.deepEqual(blocks.map((block) => block.type), ["paragraph", "paragraph"]);
  assert.equal(blocks[0].text, "cmd | grep foo");
  assert.equal(blocks[1].text, "Testo successivo");
});

test("un blocco collassato parsa solo l'anteprima ma copia il contenuto completo", () => {
  const chatBlock = app.slice(app.indexOf("function ChatBlockItem("), app.indexOf("function formatSize("));
  assert.match(chatBlock, /const displayContent = isCollapsible && !isExpanded/);
  assert.match(chatBlock, /block\.content\.slice\(0, BLOCK_COLLAPSE_THRESHOLD\)/);
  assert.match(chatBlock, /<MarkdownContent content=\{displayContent\}/);
  assert.match(chatBlock, /onCopy\(blockKey, block\.content\)/);
});

test("la regex dei blocchi rileva path con tipi anteprimabili, assoluti o relativi con uno slash", () => {
  const regexStart = app.indexOf("const BLOCK_PREVIEW_PATH_RE =");
  const regex = app.slice(regexStart, app.indexOf("\n", regexStart));
  const partsFn = extractFunction(app, "previewPathParts");
  const { outputText } = tsModule.transpileModule(
    `${regex}\n${partsFn}\nmodule.exports = { previewPathParts };\n`,
    { compilerOptions: { module: tsModule.ModuleKind.CommonJS, target: tsModule.ScriptTarget.ES2022 } },
  );
  const module = { exports: {} };
  // eslint-disable-next-line no-new-func
  new Function("module", "exports", outputText)(module, module.exports);
  const paths = module.exports.previewPathParts(
    "Creati /tmp/demo/report.md, /tmp/demo/audio.mp3, /tmp/demo/audio.WAV e relativo.png; ignora /tmp/demo/archive.zip.",
  ).flatMap((part) => part.path ? [part.path] : []);
  assert.deepEqual(paths, ["/tmp/demo/report.md", "/tmp/demo/audio.mp3", "/tmp/demo/audio.WAV"]);

  // Gli agenti annunciano spesso un allegato con un path relativo alla cwd
  // del pane (es. "[file] data/output.mp4"): serve almeno uno slash, così
  // "relativo.png" sopra resta escluso ma "data/output.mp4" viene rilevato.
  const relative = module.exports.previewPathParts(
    "[file] data/postproduction/cataniaaiai/puntata-06-v1.mp4 (11.7MB)",
  ).flatMap((part) => part.path ? [part.path] : []);
  assert.deepEqual(relative, ["data/postproduction/cataniaaiai/puntata-06-v1.mp4"]);

  const documents = module.exports.previewPathParts(
    "CV /workspace/planning/curricula/cv-tech-lead-\n  spec-013.pdf, data/report.DOCX e /tmp/photo.tiff; ignora /tmp/archive.zip e manual.pdf.",
  ).flatMap((part) => part.path ? [part.path] : []);
  assert.deepEqual(documents, [
    "/workspace/planning/curricula/cv-tech-lead-spec-013.pdf",
    "data/report.DOCX",
    "/tmp/photo.tiff",
  ]);
});

test("i path spezzati su righe fisiche dalla TUI diventano un unico target di anteprima", () => {
  const regexStart = app.indexOf("const BLOCK_PREVIEW_PATH_RE =");
  const regex = app.slice(regexStart, app.indexOf("\n", regexStart));
  const partsFn = extractFunction(app, "previewPathParts");
  const { outputText } = tsModule.transpileModule(
    `${regex}\n${partsFn}\nmodule.exports = { previewPathParts };\n`,
    { compilerOptions: { module: tsModule.ModuleKind.CommonJS, target: tsModule.ScriptTarget.ES2022 } },
  );
  const module = { exports: {} };
  // eslint-disable-next-line no-new-func
  new Function("module", "exports", outputText)(module, module.exports);

  const wrapped = [
    "/home/example/projects/demo/public/assets/chronicles/demo-chronicle-campana-",
    "  v1.png.",
    "",
    "/home/example/projects/demo/public/assets/chronicles/demo-chronicle-campana-",
    "  v1.webp",
  ].join("\n");
  const parts = module.exports.previewPathParts(wrapped);
  assert.deepEqual(
    parts.flatMap((part) => part.path ? [part.path] : []),
    [
      "/home/example/projects/demo/public/assets/chronicles/demo-chronicle-campana-v1.png",
      "/home/example/projects/demo/public/assets/chronicles/demo-chronicle-campana-v1.webp",
    ],
  );
  assert.ok(parts[0].value.includes("\n  v1.png"), "il testo conserva il wrapping originale");

  const distinct = module.exports.previewPathParts("/tmp/incompleto\n/tmp/reale.png");
  assert.deepEqual(
    distinct.flatMap((part) => part.path ? [part.path] : []),
    ["/tmp/reale.png"],
    "un secondo path assoluto non deve essere unito al primo",
  );
});

test("un path spezzato dopo una slash dentro un elenco resta cliccabile", () => {
  const regexStart = app.indexOf("const BLOCK_PREVIEW_PATH_RE =");
  const regex = app.slice(regexStart, app.indexOf("\n", regexStart));
  const partsFn = extractFunction(app, "previewPathParts");
  const markdownFn = extractFunction(app, "parseMarkdownBlocks");
  const { outputText } = tsModule.transpileModule(
    `${regex}\n${partsFn}\n${markdownFn}\nmodule.exports = { previewPathParts, parseMarkdownBlocks };\n`,
    { compilerOptions: { module: tsModule.ModuleKind.CommonJS, target: tsModule.ScriptTarget.ES2022 } },
  );
  const module = { exports: {} };
  // eslint-disable-next-line no-new-func
  new Function("module", "exports", outputText)(module, module.exports);

  const [list] = module.exports.parseMarkdownBlocks([
    "• A: /home/max/projects/ai-media-lab/assets/references/basole-characters/",
    "  basola-standard-v2-model-sheet.png",
  ].join("\n"));
  assert.equal(list.type, "ul");
  assert.equal(
    list.items[0],
    "A: /home/max/projects/ai-media-lab/assets/references/basole-characters/\nbasola-standard-v2-model-sheet.png",
  );
  assert.deepEqual(
    module.exports.previewPathParts(list.items[0]).flatMap((part) => part.path ? [part.path] : []),
    ["/home/max/projects/ai-media-lab/assets/references/basole-characters/basola-standard-v2-model-sheet.png"],
  );
});

test("i path nei blocchi aprono la PreviewModal centralizzata dopo la validazione metadata", () => {
  const chatBlock = app.slice(app.indexOf("function ChatBlockItem("), app.indexOf("function formatSize("));
  const markdownInline = app.slice(app.indexOf("function MarkdownInline("), app.indexOf("function MarkdownCodeBlock("));
  const markdownCodeBlock = app.slice(app.indexOf("function MarkdownCodeBlock("), app.indexOf("type TableAlign"));
  assert.match(chatBlock, /PreviewPathText text=\{displayContent\} onPreviewPath=\{onPreviewPath\}/);
  assert.match(chatBlock, /MarkdownContent content=\{displayContent\} onPreviewPath=\{onPreviewPath\}/);
  assert.match(markdownInline, /<PreviewPathText text=\{token\.value\} onPreviewPath=\{onPreviewPath\} \/>/);
  assert.match(markdownCodeBlock, /<PreviewPathText text=\{code\} onPreviewPath=\{onPreviewPath\} \/>/);
  assert.match(consoleView, /await fetchFileMetadata\(session\.id, resolvedPath\)/);
  // Un riferimento relativo (senza "/" iniziale) va ancorato alla cwd del
  // pane prima della richiesta al backend, che altrimenti lo risolverebbe
  // contro la cwd del processo backend.
  assert.match(consoleView, /joinPath\(\(await fetchDirectory\(session\.id\)\)\.path, path\)/);
  // IMP-PW-01: Console non renderizza più <PreviewModal> inline — apre una
  // finestra nel window manager globale, che la renderizza altrove (fratello
  // dello switch SessionList/Console in App()), così sopravvive al remount
  // di Console stessa.
  assert.match(consoleView, /openPreviewWindow\(\{/);
  assert.match(consoleView, /resolveSource: \(\) => filePreviewSource\(session\.id, metadata\.path, metadata\.modified_at, metadata\.media_type\)/);
  assert.doesNotMatch(consoleView, /<PreviewModal/);
  assert.match(previewWindowManager, /<PreviewModal/);
});

test("un blocco che è solo un annuncio di file diventa una BlockFileCard cliccabile", () => {
  const regexStart = app.indexOf("const BLOCK_PREVIEW_PATH_RE =");
  const regex = app.slice(regexStart, app.indexOf("\n", regexStart));
  const partsFn = extractFunction(app, "previewPathParts");
  const mentionFn = extractFunction(app, "standaloneFileMention");
  const prefixStart = app.indexOf("const FILE_MENTION_PREFIX_RE =");
  const prefixRe = app.slice(prefixStart, app.indexOf("\n", prefixStart));
  const suffixStart = app.indexOf("const FILE_MENTION_SUFFIX_RE =");
  const suffixRe = app.slice(suffixStart, app.indexOf("\n", suffixStart));
  const { outputText } = tsModule.transpileModule(
    `${regex}\n${partsFn}\n${prefixRe}\n${suffixRe}\n${mentionFn}\nmodule.exports = { standaloneFileMention };\n`,
    { compilerOptions: { module: tsModule.ModuleKind.CommonJS, target: tsModule.ScriptTarget.ES2022 } },
  );
  const module = { exports: {} };
  // eslint-disable-next-line no-new-func
  new Function("module", "exports", outputText)(module, module.exports);

  const announced = module.exports.standaloneFileMention(
    "› [file] data/postproduction/cataniaaiai/puntata-06-\nv1.mp4 (11.7MB)",
  );
  assert.deepEqual(announced, {
    path: "data/postproduction/cataniaaiai/puntata-06-v1.mp4",
    size: "11.7MB",
  });

  // Un path citato dentro una frase più lunga non deve diventare una card:
  // resta il solito link inline dentro il paragrafo.
  assert.equal(
    module.exports.standaloneFileMention("guarda /tmp/output.png per il render, poi conferma."),
    null,
  );

  // Wiring nel render: il ramo "paragraph" di MarkdownContent monta la card
  // solo quando il blocco è davvero un annuncio isolato.
  const markdownContent = app.slice(app.indexOf("function MarkdownContent("), app.indexOf("function ChatBlockItem("));
  assert.match(markdownContent, /const mention = standaloneFileMention\(block\.text\);/);
  assert.match(markdownContent, /<BlockFileCard key=\{idx\} path=\{mention\.path\} size=\{mention\.size\} onPreviewPath=\{onPreviewPath\} \/>/);
});

test("un path annunciato con solo il primo segmento in code span resta un unico link", () => {
  const regexStart = app.indexOf("const BLOCK_PREVIEW_PATH_RE =");
  const regex = app.slice(regexStart, app.indexOf("\n", regexStart));
  const inlineFn = extractFunction(app, "parseInlineTokens");
  const mergeFn = extractFunction(app, "mergeFileMentionCodeTokens");
  const { outputText } = tsModule.transpileModule(
    `${regex}\n${inlineFn}\n${mergeFn}\nmodule.exports = { parseInlineTokens, mergeFileMentionCodeTokens };\n`,
    { compilerOptions: { module: tsModule.ModuleKind.CommonJS, target: tsModule.ScriptTarget.ES2022 } },
  );
  const module = { exports: {} };
  // eslint-disable-next-line no-new-func
  new Function("module", "exports", outputText)(module, module.exports);

  // Caso reale osservato: l'agente mette in code span solo la prima cartella
  // ("`data`/postproduction/x.mp4") — senza il merge, "data" resterebbe un
  // <code> inerte e solo il resto diventerebbe un link.
  const merged = module.exports.mergeFileMentionCodeTokens(
    module.exports.parseInlineTokens("Master: `data`/postproduction/cataniaaiai/cataniaaiai_2026_06.mp4, 21,04 s"),
  );
  assert.deepEqual(merged.map((token) => token.type), ["text", "text"]);
  assert.equal(merged[1].value, "data/postproduction/cataniaaiai/cataniaaiai_2026_06.mp4, 21,04 s");

  // Un code span legittimo che non fa parte di un path resta intatto.
  const untouched = module.exports.mergeFileMentionCodeTokens(
    module.exports.parseInlineTokens("stato `approved`, titolo qui"),
  );
  assert.deepEqual(untouched.map((token) => token.type), ["text", "code", "text"]);

  // Uno spazio tra il code span e il path successivo non deve unirli: sono
  // due riferimenti distinti, non uno spezzato dal tokenizer.
  const notMerged = module.exports.mergeFileMentionCodeTokens(
    module.exports.parseInlineTokens("vedi `codice` /abs/path.png"),
  );
  assert.deepEqual(notMerged.map((token) => token.type), ["text", "code", "text"]);
});
