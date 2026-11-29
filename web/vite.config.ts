import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `npm run dev` serves the pages on :5173 and forwards /api to the Run API on :8000.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": { target: "http://127.0.0.1:8000", changeOrigin: false } } },
  build: { outDir: "dist", sourcemap: false },
});
