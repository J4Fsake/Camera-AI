import { defineConfig } from "vite";
import react from "@vitejs/plugin-react-swc";
import fs from "fs";
import path from "path";
import { componentTagger } from "lovable-tagger";

// One .env for the whole repo: the repo-root .env (shared with the server, docker compose and the camera
// clients). Vite only exposes VITE_* keys to the browser, so the server's secrets in that file never reach
// the bundle. Falls back to this folder (old layout, or the website built on its own, e.g. by a host that
// injects VITE_* as environment variables).
const repoRoot = path.resolve(__dirname, "../..");
const envDir = fs.existsSync(path.join(repoRoot, ".env")) ? repoRoot : __dirname;

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => ({
  envDir,
  server: {
    host: "::",
    port: 8080,
  },
  plugins: [react(), mode === "development" && componentTagger()].filter(Boolean),
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
}));
