import type { NextConfig } from "next";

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
