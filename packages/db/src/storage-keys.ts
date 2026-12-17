/**
 * Object key layout in the R2 bucket. Every key starts with the owning org so a leaked
 * key never crosses orgs, and services can list or purge one org's media.
 * Both apps/web and services/media (services/media/src/media/storage.py) build keys this way.
 */
export type R2KeyKind = "source" | "normalized" | "thumbnail" | "submission" | "render" | "model";

const safe = (name: string) =>
  name
    .normalize("NFKD")
    .replace(/[^A-Za-z0-9._-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 120) || "file";

export const R2_KEY = {
  source: (orgId: string, sourceVideoId: string, filename: string) => `orgs/${orgId}/source/${sourceVideoId}/${safe(filename)}`,
  normalized: (orgId: string, sourceVideoId: string) => `orgs/${orgId}/source/${sourceVideoId}/normalized.mp4`,
  thumbnail: (orgId: string, sourceVideoId: string, index: number) => `orgs/${orgId}/source/${sourceVideoId}/thumb-${index}.jpg`,
  submission: (orgId: string, submissionId: string, filename: string) => `orgs/${orgId}/submissions/${submissionId}/${safe(filename)}`,
  render: (orgId: string, briefId: string, filename: string) => `orgs/${orgId}/renders/${briefId}/${safe(filename)}`,
  model: (modelName: string, version: string) => `models/${safe(modelName)}/${safe(version)}/model.bin`,
} as const;
