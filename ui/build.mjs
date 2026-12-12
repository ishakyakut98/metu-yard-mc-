// Her görünümü ayrı derler (vite-plugin-singlefile tek girişle çalışır): <ad>.html → ../src/odtu_asistan/ui_dist/<ad>.html
// `node build.mjs --app`: masaüstü kabuğu (app.html) → dist-app/index.html (Tauri'nin frontendDist'i; wheel'e girmez).
import { build } from "vite";
import react from "@vitejs/plugin-react";
import { viteSingleFile } from "vite-plugin-singlefile";
import { renameSync } from "node:fs";
import { fileURLToPath } from "node:url";

export const VIEWS = ["week", "grade", "gpa", "changes"];
const here = fileURLToPath(new URL(".", import.meta.url));

async function one(input, outDir, emptyOutDir, single = true) {
  await build({
    root: here,
    configFile: false,
    logLevel: "warn",
    // Masaüstü kabuğu tek dosya değil: Tauri satır içi betiklere CSP'de hash/nonce ekler, `tauri dev`'de
    // sayfa yerel sunucudan geldiği için satır içi büyük betik engellenir (boş pencere). Ayrı .js dosyası 'self'.
    plugins: single ? [react(), viteSingleFile()] : [react()],
    build: { outDir, emptyOutDir, rollupOptions: { input } },
  });
}

if (process.argv.includes("--app")) {
  const outDir = fileURLToPath(new URL("./dist-app", import.meta.url));
  await one("app.html", outDir, true, false);
  renameSync(`${outDir}/app.html`, `${outDir}/index.html`);
  console.log("dist-app/index.html");
} else {
  const outDir = fileURLToPath(new URL("../src/odtu_asistan/ui_dist", import.meta.url));
  for (const [i, view] of VIEWS.entries()) {
    await one(`${view}.html`, outDir, i === 0);
    console.log(`ui_dist/${view}.html`);
  }
}
