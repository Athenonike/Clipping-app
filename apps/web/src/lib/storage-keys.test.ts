import { describe, expect, it } from "vitest";
import { R2_KEY } from "@clipping/db";

describe("R2 key layout", () => {
  it("matches services/media/tests/test_storage.py", () => {
    expect(R2_KEY.source("o1", "v1", "My Demo (final).MP4")).toBe("orgs/o1/source/v1/My-Demo-final-.MP4");
    expect(R2_KEY.normalized("o1", "v1")).toBe("orgs/o1/source/v1/normalized.mp4");
    expect(R2_KEY.submission("o1", "s1", "cut.mov")).toBe("orgs/o1/submissions/s1/cut.mov");
  });
});
