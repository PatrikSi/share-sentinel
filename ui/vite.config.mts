import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { fileURLToPath, URL } from "node:url";
import { readFileSync } from "node:fs";

export default defineConfig({
  plugins: [react(), tailwindcss(), {
    name: "css-license-notice",
    apply: "build",
    generateBundle() {
      this.emitFile({ type: "asset", fileName: "third-party-css-licenses.txt", source: `Tailwind CSS\n\n${readFileSync(new URL("./node_modules/tailwindcss/LICENSE", import.meta.url), "utf8")}` });
    },
  }],
  build: {
    license: { fileName: "third-party-licenses.txt" },
  },
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  server: {
    host: "0.0.0.0",
    port: 3000,
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
  },
});
