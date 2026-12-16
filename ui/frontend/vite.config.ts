import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The built bundle is committed at ui/dist/ (design D10): instances get a
// working UI from `gc update` with no node toolchain. Any src change
// regenerates dist in the same commit series; dist is never hand-edited.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../dist",
    emptyOutDir: true,
  },
  server: {
    // Dev-only convenience: `vite dev` proxies API calls to the Python
    // server. The server rejects the vite origin unless launched with
    // --dev-origin (see ui/README.md — weakens exact-origin while active).
    proxy: {
      "/api": "http://127.0.0.1:4517",
    },
  },
});
