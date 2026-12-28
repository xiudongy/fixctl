// Asks Gemini (through the `agy` command line tool) to translate content/en.json. Everything it needs is in the prompt.
//   node scripts/translate.mjs terms de fr      l10n/terms/de.json: the words to use
//   node scripts/translate.mjs headline de fr   prints ideas for the headline. A person puts the chosen one into l10n/terms/de.json as "headline"
//   node scripts/translate.mjs translate de fr  content/de.json, with those words
//   node scripts/translate.mjs review de fr     compares it with the English again and corrects it
// NOTES=<folder> adds the remarks in <folder>/de.md. JOBS=<n> is how many run at once, 4 if not set
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { LANGS } from "../src/langs.js";

const MODEL = process.env.MODEL ?? "gemini-4-hydrogen-xhigh";
if (!MODEL.startsWith("gemini-")) throw new Error("Translations are made by a Gemini model");
const root = join(import.meta.dirname, "..");
const read = (p) => readFileSync(join(root, p), "utf8");
const VOICE = {
  zh: "Simplified Chinese as written in mainland China. 用「你」。像一个聪明朋友在说话，不要翻译腔，不要“赋能”“一站式”这类套话。标点用全角，引号用“ ”，中英文之间留一个空格。",
  "zh-hant": "Traditional Chinese as written in Taiwan. Use Taiwan vocabulary (程式碼, 指令, 專案, 檔案, 預設) and 「」. Address the reader as 你.",
  ja: "Japanese. です／ます調 for explanations; headlines and the AI's lines may be looser. Quotation marks 「」.",
  ko: "Korean. 해요체 for explanations. Quotation marks “ ”.",
  de: "German. Informal du, lowercase. Quotation marks „ “.",
  fr: "French. vous. Quotation marks « » with non-breaking spaces inside, and a non-breaking space before : ; ? !",
  es: "Spanish that works in Spain and Latin America. tú. Quotation marks “ ”, and opening ¿ ¡.",
  pt: "Brazilian Portuguese. você. Quotation marks “ ”.",
  ru: "Russian. вы, lowercase. Quotation marks « ». Avoid past tense forms that give the reader a gender.",
};

const TERMS = ["probe", "evidence", "evidence record", "commit (noun)", "to commit", "base commit", "patch", "pull request", "draft pull request", "independent review", "reviewer", "approval", "approved (status)", "changes requested (status)", "verdict", "outdated (status)", "to measure (run the probe on a commit)", "to publish", "to merge", "coding agent", "issue", "worktree", "hash", "logs", "project tests", "code review", "skill", "hook", "sandbox", "terminal"];
const language = (l) => `# Target language\n${l.name} (${l.html}). ${VOICE[l.code]}`;
const ENGLISH = `# English source\n${read("content/en.json")}`;
const ONLY_JSON = "Do not use tools and do not read or write files. Answer with the JSON object only.";
const file = { terms: (code) => `l10n/terms/${code}.json`, words: (code) => `content/${code}.json` };
const notes = (code) => {
  const path = join(process.env.NOTES ?? "", `${code}.md`);
  return process.env.NOTES && existsSync(path) ? [`# Remarks from the page check. Apply all of them\n${readFileSync(path, "utf8")}`] : [];
};
const terms = (code) => `# Words to use\nThese are decided. Use each one everywhere, inflected as the sentence needs. The headline is decided too: copy it to hero.title and, after "fixctl · ", to meta.title.\n${read(file.terms(code))}`;

const PROMPTS = {
  terms: (l) => [read("l10n/brief.md"), language(l), ENGLISH, `# Your task now
Don't translate the page yet. First decide the words.
1. "terms": for each term below, the word that developers who work in this language really say and write, as seen in GitHub's own interface in this language, Git documentation and good engineering blogs. Keep the English word where that is what they do. One word per term. A term and its relatives must fit together. "why" is one short sentence in English.
Terms: ${TERMS.join("; ")}
# Output
{"terms": {"probe": {"use": "…", "why": "…"}, …}}`, ...(existsSync(join(root, file.terms(l.code))) ? [`# Your earlier answer\n${read(file.terms(l.code))}`] : []), ...notes(l.code), ONLY_JSON],
  headline: (l) => [read("l10n/brief.md"), language(l), terms(l.code), ENGLISH, `# Your task now
Only the headline, hero.title: "Proof before the pull request". Give eight different candidates, best first. Don't translate the English word for word. An engineer must find it exact, and someone who doesn't code must roughly get "first the evidence, then the fix is submitted". A good headline here is short, has a rhythm when read aloud, sounds like something a native developer would say, and is calm: no exclamation, no wordplay that needs explaining, nothing that sounds translated or like an advertisement. "meaning" is a literal back-translation to English.
Return {"headlines": [{"text": "…", "meaning": "…"}, …]}`, ...notes(l.code), ONLY_JSON],
  translate: (l) => [read("l10n/brief.md"), language(l), terms(l.code), ENGLISH, ONLY_JSON],
  review: (l) => [read("l10n/brief.md"), language(l), terms(l.code), ENGLISH, `# Current translation\n${read(file.words(l.code))}`, `# Your task now
You are the second reader, a senior engineer and native speaker who did not write this translation. Compare every string with the English. Correct: wrong or stronger or weaker meaning, anything missing or added, a term that differs from the decided words, sentences that sound translated or stiff, buttons and labels that are too long. Leave good strings exactly as they are.
Return {"changes": [{"key": "demo.say.right", "why": "short reason in English"}], "content": <the complete corrected JSON>}.`, ...notes(l.code), ONLY_JSON],
};

async function one(task, code) {
  const lang = LANGS.find((l) => l.code === code);
  const prompt = PROMPTS[task](lang).join("\n\n");
  const cwd = mkdtempSync(join(tmpdir(), `fixctl-l10n-${code}-`));
  const started = Date.now();
  const result = await new Promise((ok, no) => {
    const p = spawn("agy", ["-p", prompt, "--model", MODEL, "--mode", "plan", "--output-format", "json", "--log-file", join(cwd, "agy.log")], { cwd, stdio: ["ignore", "pipe", "pipe"] });
    let out = "", err = "";
    p.stdout.on("data", (d) => out += d);
    p.stderr.on("data", (d) => err += d);
    p.on("error", no);
    p.on("close", (exit) => exit ? no(new Error(`${code}: agy exit ${exit} ${err.slice(-400)}`)) : ok(out));
  });
  writeFileSync(join(cwd, "raw.json"), result);
  // agy logs which model the backend really used
  const used = [...new Set([...readFileSync(join(cwd, "agy.log"), "utf8").matchAll(/selected model override to backend: label="([^"]+)"/g)].map((m) => m[1]))];
  if (!used.length || used.some((m) => !m.startsWith("Gemini"))) throw new Error(`${code}: expected a Gemini model, agy used ${used.join(", ") || "an unknown one"}`);
  const envelope = JSON.parse(result);
  const text = envelope.response ?? envelope.result ?? envelope.text ?? envelope.output;
  if (typeof text !== "string") throw new Error(`${code}: unexpected agy output, see its keys: ${Object.keys(envelope)}`);
  const data = JSON.parse(text.slice(text.indexOf("{"), text.lastIndexOf("}") + 1));
  const save = (path, x) => { mkdirSync(dirname(join(root, path)), { recursive: true }); writeFileSync(join(root, path), `${JSON.stringify(x, null, 2)}\n`); };
  if (task === "headline") return console.log(`${code}: ${used.join(", ")}\n${data.headlines.map((x) => `  ${x.text} (${x.meaning})`).join("\n")}`);
  if (task === "terms") save(file.terms(code), data);
  else save(file.words(code), data.content ?? data);
  console.log(`${code}: ${Math.round((Date.now() - started) / 1000)}s ${used.join(", ")}`);
  for (const c of data.changes ?? []) console.log(`  ${c.key}: ${c.why}`);
}
const [task, ...codes] = process.argv.slice(2);
if (!PROMPTS[task]) throw new Error(`Say one of ${Object.keys(PROMPTS).join(", ")}, then the languages`);
const queue = [...codes];
await Promise.all(Array.from({ length: Number(process.env.JOBS ?? 4) }, async () => {
  for (let code; (code = queue.shift());) await one(task, code).catch((e) => { console.error(`${code}: ${e.message}`); process.exitCode = 1; });
}));
