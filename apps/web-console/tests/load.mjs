// Load web sources the way Vite transpiles them, without a server or a written build.
import { readFileSync } from "node:fs";
import ts from "typescript";

const urls = new Map();
export function sourceUrl(file, base = new URL("../src/", import.meta.url)) {
  const path = new URL(file.endsWith(".ts") ? file : file + ".ts", base);
  if (!urls.has(path.href)) {
    const { outputText } = ts.transpileModule(readFileSync(path, "utf8"), {
      compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022, verbatimModuleSyntax: true },
    });
    const linked = outputText.replace(/(from\s+)"(\.[^"]+)"/g, (_, from, next) => from + JSON.stringify(sourceUrl(next, path)));
    urls.set(path.href, "data:text/javascript;base64," + Buffer.from(linked).toString("base64"));
  }
  return urls.get(path.href);
}
export const load = file => import(sourceUrl(file));
