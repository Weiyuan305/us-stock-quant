import react from "@vitejs/plugin-react";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "NORTHSTAR_");
  return {
    base: "./",
    plugins: [react()],
    server: {
      port: 5173,
      proxy: {
        "/api": {
          target: env.NORTHSTAR_API_TARGET || "http://127.0.0.1:8000",
          ws: true,
        },
      },
    },
    test: {
      environment: "jsdom",
      globals: true,
      setupFiles: "./vitest.setup.ts",
      exclude: ["e2e/**", "node_modules/**", "dist/**"],
      css: true,
    },
  };
});
