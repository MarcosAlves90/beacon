import { copyFile, mkdir } from "node:fs/promises";
import { dirname } from "node:path";

const source = new URL("../src/beacon/web/styles.css", import.meta.url);
const target = new URL("../src/beacon/web/static/styles.css", import.meta.url);
await mkdir(dirname(target.pathname), { recursive: true });
await copyFile(source, target);
console.log("Dashboard stylesheet copied to checked-in static asset.");
