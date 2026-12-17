import pg from "pg";

export * from "./queue.js";
export { R2_KEY, type R2KeyKind } from "./storage-keys.js";

let pool: pg.Pool | undefined;

/**
 * Shared server-side pool. DATABASE_URL is the Supabase Postgres connection string
 * (use the transaction pooler URL on Vercel). It connects as the database owner, which
 * bypasses RLS: only use it in trusted server code after checking the caller's rights.
 */
export function getPool(connectionString = process.env.DATABASE_URL): pg.Pool {
  if (!connectionString) throw new Error("DATABASE_URL is not set");
  pool ??= new pg.Pool({ connectionString, max: Number(process.env.DATABASE_POOL_MAX ?? 5) });
  return pool;
}
