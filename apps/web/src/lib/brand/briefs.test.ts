import { describe, expect, it } from "vitest";
import type { BriefContent } from "@clipping/contracts";
import { applyBriefEdit } from "./briefs";
import { FormError } from "./campaign-form";

const brief: BriefContent = {
  hook_line: "Nobody tells you this about finals",
  hook_type: "curiosity",
  format: "talking_head_screen",
  shots: [{ description: "Face to camera" }],
  source_clip: { source_video_id: "6f1c2a7e-4c55-4d7e-9a43-2b1f3c8d9e10", start_s: 12, end_s: 27.5 },
  cta: "Link in bio",
  disclosure: "#ad",
};

describe("applyBriefEdit", () => {
  it("edits creative fields and keeps what the engine chose", () => {
    const next = applyBriefEdit(brief, {
      hook_line: "POV: it's 2am before your exam",
      shots: "Face to camera (3s)\nScreen recording of the app (8.5s)\n\n",
      on_screen_text: "2am\nexam at 9",
      caption: "",
      cta: "Try it free",
      disclosure: "Paid partnership",
      target_length_s: "20",
    });
    expect(next).toEqual({
      ...brief,
      hook_line: "POV: it's 2am before your exam",
      shots: [{ description: "Face to camera", duration_s: 3 }, { description: "Screen recording of the app", duration_s: 8.5 }],
      on_screen_text: ["2am", "exam at 9"],
      cta: "Try it free",
      disclosure: "Paid partnership",
      target_length_s: 20,
    });
  });

  it("refuses to drop the disclosure, the CTA or every shot", () => {
    try {
      applyBriefEdit(brief, { hook_line: "x", shots: " ", cta: "", disclosure: "" });
      throw new Error("expected FormError");
    } catch (e) {
      expect(e).toBeInstanceOf(FormError);
      expect(Object.keys((e as FormError).fields).sort()).toEqual(["cta", "disclosure", "shots"]);
    }
  });
});
