// Yalnızca geliştirme sunucusu (`npm run dev`, `tauri dev`). Üretim derlemesi build.mjs'te (configFile: false).
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: { port: 1430, strictPort: true, host: "localhost" },
  clearScreen: false,
});
