import type { NextConfig } from "next";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

const runtimeRevision = createHash("sha256")
  .update(readFileSync("lib/voice.ts"))
  .update(readFileSync("next.config.ts"))
  .digest("hex")
  .slice(0, 16);

const config: NextConfig = {
  output: "standalone",
  allowedDevOrigins:
    process.env.NODE_ENV === "development"
      ? (process.env.DEV_ALLOWED_ORIGINS || "")
          .split(",")
          .map((origin) => origin.trim())
          .filter(Boolean)
      : [],
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: `${process.env.BACKEND_URL || "http://127.0.0.1:8100"}/api/:path*`,
      },
    ];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Hirerin-Revision", value: runtimeRevision },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "same-origin" },
          {
            key: "Permissions-Policy",
            value: "camera=(), geolocation=(), microphone=(self)",
          },
          { key: "X-Frame-Options", value: "DENY" },
        ],
      },
    ];
  },
};
export default config;
