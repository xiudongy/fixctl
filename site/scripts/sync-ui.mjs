// Copies the few files this site uses from a built xxd-ui-kit checkout. Never edit public/xxd by hand.
//   XXD_UI_KIT=/path/to/xxd-ui-kit npm run sync-ui
import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { join } from "node:path";

const kit = process.env.XXD_UI_KIT;
if (!kit) throw new Error("Set XXD_UI_KIT to a built xxd-ui-kit checkout");
const out = join(import.meta.dirname, "../public/xxd");
mkdirSync(out, { recursive: true });
copyFileSync(join(kit, "packages/xxd-css/dist/boot.js"), join(out, "boot.js"));
copyFileSync(join(kit, "packages/xxd-css/dist/xxd.min.css"), join(out, "xxd.min.css"));
copyFileSync(join(kit, "LICENSE"), join(out, "LICENSE"));
const { version } = JSON.parse(readFileSync(join(kit, "packages/xxd-css/package.json"), "utf8"));
const commit = execFileSync("git", ["-C", kit, "rev-parse", "--short=8", "HEAD"], { encoding: "utf8" }).trim();
writeFileSync(join(out, "VERSION"), `@xxd/css ${version}\ncommit ${commit}\nhttps://ui.xiaoxiaodong.ai\nLicense: PolyForm Noncommercial 1.0.0, see LICENSE. It does not fall under this repository's MIT license.\n`);
console.log(`xxd-ui-kit ${version} (${commit})`);
