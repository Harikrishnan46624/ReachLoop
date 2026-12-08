/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig, loadEnv } from "vite";

// In development the app calls the API on its own origin and Vite forwards /v1 and /healthz,
// so the API needs no CORS settings. In production serve both behind one origin.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "REACHLOOP_");
  const target = env.REACHLOOP_API_URL || "http://127.0.0.1:8000";
  return {
    plugins: [react(), tailwindcss()],
    server: {
      port: 5173,
      proxy: {
        "/v1": { target, changeOrigin: true },
        "/healthz": { target, changeOrigin: true },
      },
    },
    preview: {
      proxy: {
        "/v1": { target, changeOrigin: true },
        "/healthz": { target, changeOrigin: true },
      },
    },
    test: {
      environment: "jsdom",
      globals: true,
      setupFiles: ["./src/test-setup.ts"],
    },
  };
});
