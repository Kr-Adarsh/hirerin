import { cpSync } from "node:fs";

// Next's standalone output deliberately excludes assets; include them for local starts too.
cpSync("public", ".next/standalone/public", { recursive: true });
cpSync(".next/static", ".next/standalone/.next/static", { recursive: true });
