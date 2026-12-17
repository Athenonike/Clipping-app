import { describe, expect, it } from "vitest";
import { FormError, parseBrandProfile, parseCampaignForm, parseMoneyToCents } from "./campaign-form";

const base = { name: "Finals week", budget: "2,500", cpm: "1.50", platforms: ["tiktok", "instagram"], destination_url: "https://example.com/app" };
const fieldsOf = (fn: () => unknown) => {
  try {
    fn();
  } catch (e) {
    if (e instanceof FormError) return e.fields;
    throw e;
  }
  throw new Error("expected a FormError");
};

describe("parseMoneyToCents", () => {
  it.each([
    ["12", 1200], ["12.5", 1250], ["$1,250.05", 125005], ["0.75", 75], [" 3 ", 300],
  ])("%s → %i cents", (raw, cents) => expect(parseMoneyToCents(raw)).toBe(cents));
  it("empty is null, junk is NaN", () => {
    expect(parseMoneyToCents("")).toBeNull();
    for (const bad of ["-1", "1.234", "abc", "1e3"]) expect(parseMoneyToCents(bad)).toBeNaN();
  });
});

describe("parseCampaignForm", () => {
  it("parses a full form, including FormData with repeated platforms", () => {
    const fd = new FormData();
    for (const [k, v] of Object.entries({ ...base, platforms: undefined, install_bonus: "2", trial_bonus: "", cap_per_post: "150", mmp: "appsflyer", starts_on: "2027-01-10", ends_on: "2027-02-10", age_min: "18", age_max: "24", regions: "us, gb", interests: "college, study", audience_notes: "Students" }))
      if (v !== undefined) fd.set(k, v);
    fd.append("platforms", "tiktok");
    fd.append("platforms", "youtube");
    fd.append("platforms", "tiktok");
    expect(parseCampaignForm(fd, { hasAppIds: false })).toEqual({
      name: "Finals week", budget_cents: 250000, cpm_cents: 150, install_bonus_cents: 200, trial_bonus_cents: 0, cap_per_post_cents: 15000,
      platforms: ["tiktok", "youtube"], destination_url: "https://example.com/app", mmp: "appsflyer",
      starts_at: "2027-01-10T00:00:00.000Z", ends_at: "2027-02-10T00:00:00.000Z",
      target_audience: { age_min: 18, age_max: 24, regions: ["US", "GB"], interests: ["college", "study"], notes: "Students" },
    });
  });

  it("allows no destination URL when the brand has app ids", () => {
    expect(parseCampaignForm({ ...base, destination_url: "" }, { hasAppIds: true }).destination_url).toBeNull();
    expect(fieldsOf(() => parseCampaignForm({ ...base, destination_url: "" }, { hasAppIds: false }))).toHaveProperty("destination_url");
  });

  it("reports every bad field at once", () => {
    const f = fieldsOf(() =>
      parseCampaignForm(
        { name: "", budget: "50", cpm: "0", platforms: ["myspace"], destination_url: "ftp://x", mmp: "other", age_min: "30", age_max: "20", regions: "USA", starts_on: "2027-02-01", ends_on: "2027-01-01", cap_per_post: "0" },
        { hasAppIds: false },
      ),
    );
    expect(Object.keys(f).sort()).toEqual(["age_max", "budget", "cap_per_post", "cpm", "destination_url", "ends_on", "mmp", "name", "platforms", "regions"]);
  });

  it("rejects a cap above the budget and a missing budget", () => {
    expect(fieldsOf(() => parseCampaignForm({ ...base, cap_per_post: "3000" }, { hasAppIds: false }))).toEqual({ cap_per_post: "cannot exceed the budget" });
    expect(fieldsOf(() => parseCampaignForm({ ...base, budget: "" }, { hasAppIds: false }))).toEqual({ budget: "required" });
  });
});

describe("parseBrandProfile", () => {
  it("normalizes the App Store id", () => {
    expect(parseBrandProfile({ name: "Studyly", ios_app_id: "id1234567890", android_package: "com.studyly.app" })).toEqual({
      name: "Studyly", website_url: null, app_category: null, ios_app_id: "1234567890", android_package: "com.studyly.app",
    });
  });
  it("rejects bad ids and URLs", () => {
    expect(Object.keys(fieldsOf(() => parseBrandProfile({ name: "", website_url: "nope", ios_app_id: "abc", android_package: "studyly" })))).toEqual(
      ["name", "website_url", "ios_app_id", "android_package"],
    );
  });
});
