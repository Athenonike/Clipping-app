import { describe, expect, it } from "vitest";
import { ContractError, JOB_TYPES, validate, validateJobPayload } from "./index.js";

describe("contracts", () => {
  it("validates a ping payload", () => {
    expect(validateJobPayload("system.ping", { nonce: "abc" })).toEqual({ nonce: "abc" });
  });

  it("rejects unknown fields", () => {
    expect(() => validateJobPayload("system.ping", { nonce: "abc", extra: 1 })).toThrow(ContractError);
  });

  it("fills defaults", () => {
    const p = validateJobPayload("generate.briefs", {
      campaign_id: "00000000-0000-4000-8000-000000000001",
      source_video_id: "00000000-0000-4000-8000-000000000002",
    });
    expect(p.target_count).toBe(40);
    expect(p.random_share).toBe(0.5);
  });

  it("validates a score result", () => {
    expect(() =>
      validate("ScoreResult", { predicted_lift: 0.4, uncertainty: 0.1, reasons: ["names a pain"], model_version: "stage-a-0" }),
    ).not.toThrow();
    expect(() => validate("ScoreResult", { predicted_lift: 0.4 })).toThrow(ContractError);
  });

  it("registers every job type", () => {
    expect(JOB_TYPES).toContain("ingest.video");
  });
});
