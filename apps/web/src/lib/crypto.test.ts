import { describe, expect, it } from "vitest";
import { decryptToken, encryptToken } from "./crypto";

const KEY = Buffer.from(Array.from({ length: 32 }, (_, i) => i)).toString("base64");
// Same vector as services/media/tests/test_crypto.py: both services read each other's tokens.
const VECTOR = "djEAAQIDBAUGBwgJCgsvZ7p3qsi2dOYk+VRMn/4reTUkfKjsnWgZ7zQ=";

describe("token crypto", () => {
  it("round-trips with associated data", () => {
    const blob = encryptToken("ya29.token", "social_account:1", KEY);
    expect(decryptToken(blob, "social_account:1", KEY)).toBe("ya29.token");
    expect(() => decryptToken(blob, "social_account:2", KEY)).toThrow();
  });

  it("matches the shared cross-language vector", () => {
    const nonce = Buffer.from(Array.from({ length: 12 }, (_, i) => i));
    expect(encryptToken("hello-token", "test", KEY, nonce).toString("base64")).toBe(VECTOR);
    expect(decryptToken(Buffer.from(VECTOR, "base64"), "test", KEY)).toBe("hello-token");
  });
});
