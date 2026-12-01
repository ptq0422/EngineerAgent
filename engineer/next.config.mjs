import { fileURLToPath } from "node:url";

export default {
  distDir: process.env.PROTOTYPE_NEXT_DIR || ".next",
  outputFileTracingRoot: fileURLToPath(new URL(".", import.meta.url)),
};
