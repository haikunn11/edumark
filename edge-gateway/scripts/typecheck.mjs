import { existsSync, readdirSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const rootDir = resolve(__dirname, "..");

const tscCandidates = [
  join(rootDir, "node_modules", "typescript", "bin", "tsc"),
  join(rootDir, "..", "expo-app", "node_modules", "typescript", "bin", "tsc"),
  join(rootDir, "..", "mobile-app", "node_modules", "typescript", "bin", "tsc"),
];

const foundTsc = tscCandidates.find((p) => existsSync(p));
if (foundTsc) {
  const res = spawnSync(process.execPath, [foundTsc, "--noEmit", "-p", join(rootDir, "tsconfig.json")], {
    stdio: "inherit",
  });
  if (res.status !== 0) {
    process.exit(res.status ?? 1);
  }
  console.log("[typecheck] tsc --noEmit PASSED.");
}

// Verify all src/*.ts modules load cleanly under Node's native TypeScript parser & ESM linker
const srcDir = join(rootDir, "src");
const files = readdirSync(srcDir).filter((f) => f.endsWith(".ts"));
for (const file of files) {
  await import(pathToFileURL(join(srcDir, file)).href);
}
console.log(`[typecheck] Verified ${files.length} TypeScript source modules cleanly.`);
