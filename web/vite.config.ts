import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev server proxies /api to FastAPI; production build is served by FastAPI itself.
// API_TARGET and WEB_PORT override the defaults (the offline demo uses 8010 and 5180).
const target = process.env.API_TARGET ?? "http://127.0.0.1:8000";
const port = Number(process.env.WEB_PORT ?? 5173);

export default defineConfig({
  plugins: [react()],
  build: {
    // vega-embed is loaded on demand: the first chart pays for it
    chunkSizeWarningLimit: 1000,
  },
  server: {
    port,
    proxy: { "/api": { target, changeOrigin: true } },
  },
});
