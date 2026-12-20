import { dirname } from "node:path";
import { fileURLToPath } from "node:url";

const root = dirname(fileURLToPath(import.meta.url));

/** @type {import('next').NextConfig} */
const nextConfig = {
  ...(process.env.REPOPILOT_STANDALONE === "1" ? { output: "standalone" } : {}),
  allowedDevOrigins: ["127.0.0.1"],
  reactStrictMode: true,
  devIndicators: false,
  turbopack: {
    root
  }
};

export default nextConfig;
