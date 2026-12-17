# @clipping/contracts

The interface every workstream builds against. **Do not change a contract another workstream uses without telling the
threads that depend on it.**

- `schemas/contracts.schema.json` — JSON Schema (2020-12) source of truth: enums, job payloads, `VariantSpec`,
  `ScoreResult` (the `score(variant)` interface), `BriefContent`, upload API bodies.
- `schemas/jobs.registry.json` — every job type, its payload/result `$def`, and which service handles it.
- Generated (never edit by hand): `src/generated/*.ts` and `python/clipping_contracts/{models,registry}.py`.

```bash
pnpm contracts:gen          # regenerate TS + Pydantic after editing a schema (needs uv)
pnpm --filter @clipping/contracts gen:check   # CI: fails if generated files are stale
```

TypeScript: `validate("BriefContent", value)`, `validateJobPayload("ingest.video", payload)`, types such as
`BriefContent`, `ScoreResult`, `JobPayloads["ingest.video"]`, enum arrays such as `HookTypeValues`.
Python: `from clipping_contracts.models import BriefContent`, `from clipping_contracts import JOB_REGISTRY`.
