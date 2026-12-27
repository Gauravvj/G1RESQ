import { createHash } from "node:crypto";
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Writes the real file names into sw.js, so one visit is enough to work offline
// and every new build replaces the old cache.
function precache() {
  let outDir;
  return {
    name: "g1resq-precache",
    apply: "build",
    configResolved(c) {
      outDir = resolve(c.root, c.build.outDir);
    },
    closeBundle() {
      const files = readdirSync(outDir, { recursive: true, withFileTypes: true })
        .filter((f) => f.isFile() && f.name !== "sw.js")
        .map((f) => join(f.parentPath, f.name))
        .sort();
      const hash = createHash("sha256");
      files.forEach((f) => hash.update(readFileSync(f)));
      const urls = ["/", ...files.map((f) => "/" + relative(outDir, f).replaceAll("\\", "/"))];
      const sw = join(outDir, "sw.js");
      const source = readFileSync(sw, "utf8");
      hash.update(source);
      writeFileSync(
        sw,
        source
          .replace('"__PRECACHE__"', JSON.stringify(urls))
          .replace("__VERSION__", hash.digest("hex").slice(0, 12))
      );
    },
  };
}

export default defineConfig({
  plugins: [react(), precache()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", changeOrigin: true },
      "/ws": { target: "ws://127.0.0.1:8000", ws: true },
    },
  },
});
