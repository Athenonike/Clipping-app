import {
  isJobType,
  validateJobPayload,
  type JobEnvelope,
  type JobPayloads,
  type JobResults,
  type JobStatus,
  type JobType,
} from "@clipping/contracts";

/** Anything with a pg-style query method: pg.Pool, pg.PoolClient or pg.Client. */
export interface Queryable {
  query<R extends Record<string, unknown> = Record<string, unknown>>(
    text: string,
    values?: unknown[],
  ): Promise<{ rows: R[]; rowCount: number | null }>;
}

export interface EnqueueOptions {
  orgId?: string | null;
  runAt?: Date;
  /** At most one queued/running job per key. Re-enqueueing returns the live job's id. */
  dedupeKey?: string;
  maxAttempts?: number;
  priority?: number;
}

/**
 * Enqueue a job. The payload is validated against the contract registered for `type`
 * before it reaches the database, so a worker never sees a malformed payload from us.
 * Must run with a server-side connection (service role / database owner); end users cannot enqueue.
 */
export async function enqueueJob<K extends JobType>(
  db: Queryable,
  type: K,
  payload: JobPayloads[K],
  opts: EnqueueOptions = {},
): Promise<string> {
  if (!isJobType(type)) throw new Error(`Unknown job type ${String(type)}`);
  const valid = validateJobPayload(type, payload);
  const { rows } = await db.query<{ id: string }>(
    "select public.enqueue_job($1, $2::jsonb, $3, coalesce($4, now()), $5, $6, $7) as id",
    [type, JSON.stringify(valid), opts.orgId ?? null, opts.runAt ?? null, opts.dedupeKey ?? null, opts.maxAttempts ?? 5, opts.priority ?? 0],
  );
  const id = rows[0]?.id;
  if (!id) throw new Error("enqueue_job returned no id");
  return id;
}

export type JobRow<K extends JobType = JobType> = Omit<JobEnvelope, "type" | "payload" | "result"> & {
  type: K;
  payload: JobPayloads[K];
  result: JobResults[K] | null;
};

export async function getJob<K extends JobType = JobType>(db: Queryable, id: string): Promise<JobRow<K> | null> {
  const { rows } = await db.query(
    `select id, type, org_id, payload, status, attempts, max_attempts, run_at, created_at, result, last_error, dedupe_key
       from public.jobs where id = $1`,
    [id],
  );
  const r = rows[0];
  if (!r) return null;
  return {
    ...(r as Record<string, unknown>),
    run_at: new Date(r.run_at as string).toISOString(),
    created_at: new Date(r.created_at as string).toISOString(),
  } as unknown as JobRow<K>;
}

const TERMINAL: JobStatus[] = ["succeeded", "failed", "dead"];

/** Poll until the job reaches a terminal status or the timeout passes. */
export async function waitForJob<K extends JobType = JobType>(
  db: Queryable,
  id: string,
  { timeoutMs = 30_000, intervalMs = 250 }: { timeoutMs?: number; intervalMs?: number } = {},
): Promise<JobRow<K>> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const job = await getJob<K>(db, id);
    if (!job) throw new Error(`job ${id} not found`);
    if (TERMINAL.includes(job.status)) return job;
    if (Date.now() > deadline) throw new Error(`job ${id} still ${job.status} after ${timeoutMs}ms`);
    await new Promise((r) => setTimeout(r, intervalMs));
  }
}
