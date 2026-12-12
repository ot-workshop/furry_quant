import { readFile } from "node:fs/promises";
import { relative, sep } from "node:path";
import { ESLint } from "eslint";

// Match individual legacy warnings. A fixed issue cannot pay for a new one.
const legacy = (
  await readFile(new URL("./eslint-baseline.txt", import.meta.url), "utf8")
)
  .split(/\r?\n/)
  .filter(Boolean);
const lint = new ESLint({ fix: process.argv.includes("--fix") });
const results = await lint.lintFiles(["src", "vite.config.ts"]);
if (process.argv.includes("--fix")) await ESLint.outputFixes(results);
const formatter = await lint.loadFormatter("stylish");
console.log(formatter.format(results));
let added = 0;
for (const { filePath, messages, source } of results) {
  if (!messages.length) continue;
  const path = relative(process.cwd(), filePath).split(sep).join("/");
  const lines = (source ?? (await readFile(filePath, "utf8"))).split(/\r?\n/);
  for (const { line, severity, ruleId, message } of messages) {
    const key = [path, ruleId, message, lines[line - 1]?.trim()].join(" | ");
    const index = severity === 1 ? legacy.indexOf(key) : -1;
    if (index < 0) {
      console.error("Unexpected diagnostic:", key);
      added++;
    } else legacy.splice(index, 1);
  }
}
for (const key of legacy) console.error("Remove resolved ESLint entry:", key);
if (added || legacy.length) process.exitCode = 1;
