// Bundles src/bridge.jsx (React + Glisse) into one file the plain-JS app loads
// with a <script> tag. Run `npm install && npm run build` in this folder after
// changing the bridge; commit the output so users never need Node.
import { build } from "esbuild";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const out = fileURLToPath(new URL("../facefinder/web/glass.js", import.meta.url));

// The bridge gives Glisse's material to elements the app already has, so it
// needs the two hooks every Glisse component is built from. They are internal
// to the package; the version is pinned in package.json so this stays valid.
const exposeHooks = {
  name: "expose-glisse-hooks",
  setup(b) {
    b.onLoad({ filter: /glisse[\\/]dist[\\/]index\.js$/ }, async (args) => {
      const src = await readFile(args.path, "utf8");
      if (!/function useRefraction\(/.test(src) || !/function usePress\(/.test(src)) {
        throw new Error("glisse internals changed — update the bridge for this version");
      }
      return {
        contents: src + "\nexport { useRefraction as __useRefraction, usePress as __usePress };\n",
        loader: "js",
      };
    });
  },
};

await build({
  entryPoints: [fileURLToPath(new URL("src/bridge.jsx", import.meta.url))],
  outfile: out,
  bundle: true,
  minify: true,
  format: "iife",
  target: ["chrome110", "safari16", "firefox115", "edge110"],
  jsx: "automatic",
  define: { "process.env.NODE_ENV": '"production"' },
  legalComments: "eof",
  banner: {
    js: "/* Who's this? — Liquid Glass layer. Built from ui/src/bridge.jsx; do not edit.\n" +
        "   Includes Glisse (MIT, Kelvin Zhang) and React (MIT, Meta Platforms). */",
  },
  plugins: [exposeHooks],
});
console.log("built", out);
