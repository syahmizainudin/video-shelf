// Builds videoshelf/app.js: one IIFE, components' CSS injected, no other files. videoshelf/web.py inlines it
// into ui.html, so the page is one file with no outside requests.
import { svelte } from "@sveltejs/vite-plugin-svelte";
import { defineConfig } from "vite";
import { alias, noFallbackUrls, noStubbedPackages } from "./jassub-stubs.js";

export default defineConfig({
  resolve: { alias },
  plugins: [noStubbedPackages(), noFallbackUrls(), svelte({ compilerOptions: { css: "injected" } })],
  logLevel: "warn",
  build: {
    outDir: "../videoshelf",
    emptyOutDir: false, // the Python package lives there
    copyPublicDir: false,
    target: "es2022",
    lib: { entry: "src/main.js", formats: ["iife"], name: "videoShelf", fileName: () => "app.js" },
  },
});
