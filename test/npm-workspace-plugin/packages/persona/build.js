const fs = require("fs");
const yaml = require("js-yaml");

const patch = yaml.load(fs.readFileSync("cordis.patch.yml", "utf8"));
if (!Array.isArray(patch) || patch.length === 0) {
  throw new Error("expected a patch entry");
}
fs.mkdirSync("dist", { recursive: true });
fs.writeFileSync(
  "dist/marker.js",
  "export const marker = \"NIX-DSH-PLUGIN-NPM-WORKSPACE-MARKER\";\n",
);
