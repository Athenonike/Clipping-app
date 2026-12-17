import "server-only";
import { createCipheriv, createDecipheriv, randomBytes } from "node:crypto";

// OAuth tokens at rest. Same format as services/media/src/media/crypto.py:
// "v1" || nonce(12) || ciphertext || tag(16), AES-256-GCM, key = base64(32 bytes) in TOKEN_ENCRYPTION_KEY.
const VERSION = Buffer.from("v1");

function key(b64 = process.env.TOKEN_ENCRYPTION_KEY): Buffer {
  const k = Buffer.from(b64 ?? "", "base64");
  if (k.length !== 32) throw new Error("TOKEN_ENCRYPTION_KEY must be base64 of exactly 32 bytes");
  return k;
}

export function encryptToken(plaintext: string, aad = "", keyB64?: string, nonce = randomBytes(12)): Buffer {
  const c = createCipheriv("aes-256-gcm", key(keyB64), nonce);
  if (aad) c.setAAD(Buffer.from(aad));
  const ct = Buffer.concat([c.update(plaintext, "utf8"), c.final()]);
  return Buffer.concat([VERSION, nonce, ct, c.getAuthTag()]);
}

export function decryptToken(blob: Buffer, aad = "", keyB64?: string): string {
  if (!blob.subarray(0, 2).equals(VERSION)) throw new Error("unknown token ciphertext version");
  const nonce = blob.subarray(2, 14);
  const tag = blob.subarray(blob.length - 16);
  const d = createDecipheriv("aes-256-gcm", key(keyB64), nonce);
  if (aad) d.setAAD(Buffer.from(aad));
  d.setAuthTag(tag);
  return Buffer.concat([d.update(blob.subarray(14, blob.length - 16)), d.final()]).toString("utf8");
}
