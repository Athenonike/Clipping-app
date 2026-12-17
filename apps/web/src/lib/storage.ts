import "server-only";
import { GetObjectCommand, HeadObjectCommand, PutObjectCommand, S3Client } from "@aws-sdk/client-s3";
import { getSignedUrl } from "@aws-sdk/s3-request-presigner";
import { requireEnv } from "./env";

export { R2_KEY } from "@clipping/db";

let client: S3Client | undefined;

/** S3 client for Cloudflare R2. S3_ENDPOINT_URL overrides the endpoint (MinIO locally and in CI). */
export function r2(): S3Client {
  client ??= new S3Client({
    region: "auto",
    endpoint: process.env.S3_ENDPOINT_URL || `https://${requireEnv("R2_ACCOUNT_ID")}.r2.cloudflarestorage.com`,
    forcePathStyle: true,
    credentials: { accessKeyId: requireEnv("R2_ACCESS_KEY_ID"), secretAccessKey: requireEnv("R2_SECRET_ACCESS_KEY") },
  });
  return client;
}

export const bucket = () => process.env.R2_BUCKET || "clipping-media";

/** Signed URL the browser PUTs the file to. Expires in 15 minutes by default. */
export function presignPut(key: string, contentType: string, expiresIn = 900) {
  return getSignedUrl(r2(), new PutObjectCommand({ Bucket: bucket(), Key: key, ContentType: contentType }), { expiresIn });
}

/** Signed download URL, e.g. for a creator fetching a source clip. */
export function presignGet(key: string, expiresIn = 3600) {
  return getSignedUrl(r2(), new GetObjectCommand({ Bucket: bucket(), Key: key }), { expiresIn });
}

/** Size of the stored object, or null if it does not exist. */
export async function objectSize(key: string): Promise<number | null> {
  try {
    const head = await r2().send(new HeadObjectCommand({ Bucket: bucket(), Key: key }));
    return head.ContentLength ?? 0;
  } catch (err) {
    if ((err as { name?: string }).name === "NotFound" || (err as { $metadata?: { httpStatusCode?: number } }).$metadata?.httpStatusCode === 404) return null;
    throw err;
  }
}
