// Shared by the two builds: which of JASSUB's imports are left out, and why, is in src/stubs/empty.js.
import { fileURLToPath } from "node:url";

const empty = fileURLToPath(new URL("./src/stubs/empty.js", import.meta.url));
export const alias = { "rvfc-polyfill": empty, "lfa-ponyfill": empty };

// Fails the build if one of them gets in anyway (an alias that stopped matching after an update).
export function noStubbedPackages() {
  return {
    name: "no-stubbed-packages",
    load(id) {
      if (/node_modules[\\/](rvfc-polyfill|lfa-ponyfill)[\\/]/.test(id)) throw new Error(`${id} must not be bundled`);
      return null;
    },
  };
}

// JASSUB falls back to files next to itself (`new URL("./…", import.meta.url)`), which Vite would inline into
// app.js as megabytes of base64. styled.js always passes every address, so the fallbacks go.
export function noFallbackUrls() {
  return {
    name: "jassub-no-fallback-urls",
    enforce: "pre",
    transform(code, id) {
      if (!/jassub[\\/]dist[\\/]jassub\.js$/.test(id)) return null;
      const out = code.replace(/new URL\('\.\/[^']+', import\.meta\.url\)(\.href)?/g, '""');
      if (out === code || out.includes("import.meta.url")) throw new Error("jassub.js changed: check noFallbackUrls");
      return { code: out, map: null };
    },
  };
}
