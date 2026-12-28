// Builds videoshelf/ass/: JASSUB's worker as one file, and its WebAssembly, loader and default font copied as
// they are. The page asks for them only when a styled subtitle track is chosen (videoshelf/web.py ASSETS).
// The plain WebAssembly build is used everywhere: the "modern" one is as big again and isn't for every browser.
import { copyFileSync } from "node:fs";
import { defineConfig } from "vite";
import { alias, noStubbedPackages } from "./jassub-stubs.js";

const from = "node_modules/jassub/dist";
const to = "../videoshelf/ass";

export default defineConfig({
  resolve: { alias },
  logLevel: "warn",
  plugins: [
    noStubbedPackages(),
    {
      name: "copy-jassub",
      closeBundle() {
        copyFileSync(`${from}/wasm/jassub-worker.wasm`, `${to}/jassub.wasm`);
        copyFileSync(`${from}/wasm/jassub-worker.js`, `${to}/jassub-wasm.js`);
        copyFileSync(`${from}/default.woff2`, `${to}/default.woff2`);
      },
    },
  ],
  build: {
    outDir: to,
    emptyOutDir: false, // THIRD_PARTY.txt lives there
    copyPublicDir: false,
    target: "es2022",
    lib: { entry: `${from}/worker/worker.js`, formats: ["es"], fileName: () => "jassub-worker.js" },
  },
});
