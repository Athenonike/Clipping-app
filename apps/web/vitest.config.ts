import { defineConfig } from "vitest/config";
import { fileURLToPath } from "node:url";

export default defineConfig({
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)), "server-only": fileURLToPath(new URL("./test/empty.ts", import.meta.url)) } },
  test: { environment: "node", testTimeout: 60_000, include: ["src/**/*.test.ts", "test/**/*.test.ts"] },
});
