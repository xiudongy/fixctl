// Asks Gemini (through the `agy` command line tool) to translate content/en.json. Everything it needs is in the prompt.
//   node scripts/translate.mjs de fr        translate       FIX=<folder> node scripts/translate.mjs de    revise with <folder>/de.md
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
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

async function one(code) {
  const lang = LANGS.find((l) => l.code === code);
  const fix = process.env.FIX && join(process.env.FIX, `${code}.md`);
  const prompt = [read("l10n/brief.md"), `# Target language\n${lang.name} (${lang.html}). ${VOICE[code]}`, `# English source\n${read("content/en.json")}`,
    ...(fix && existsSync(fix) ? [`# Current translation\n${read(`content/${code}.json`)}`, `# Review notes\nApply these, check every other string again, and return the complete corrected JSON.\n${readFileSync(fix, "utf8")}`] : []),
    "Do not use tools and do not read or write files. Answer with the JSON object only."].join("\n\n");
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
  writeFileSync(join(root, `content/${code}.json`), `${JSON.stringify(data, null, 2)}\n`);
  console.log(`${code}: ${Math.round((Date.now() - started) / 1000)}s ${used.join(", ")}`);
}
const codes = process.argv.slice(2);
const done = await Promise.allSettled(codes.map(one));
for (const [i, r] of done.entries()) if (r.status === "rejected") { console.error(`${codes[i]}: ${r.reason.message}`); process.exitCode = 1; }
