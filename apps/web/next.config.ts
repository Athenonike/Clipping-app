import { loadEnvConfig } from "@next/env";
import type { NextConfig } from "next";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

// One .env at the repo root serves the web app and the media service.
loadEnvConfig(resolve(dirname(fileURLToPath(import.meta.url)), "../.."));

const config: NextConfig = {
  serverExternalPackages: ["pg"],
  // Source videos go straight from the browser to R2 via signed URLs, never through Vercel.
};

export default config;
