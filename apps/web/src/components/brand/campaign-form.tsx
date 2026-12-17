"use client";

import { useActionState } from "react";
import type { FormState } from "@/app/brand/actions";
import { Field, FormMessage } from "./ui";

export type CampaignFormValues = {
  name: string;
  budget: string;
  cpm: string;
  install_bonus: string;
  trial_bonus: string;
  cap_per_post: string;
  platforms: string[];
  destination_url: string;
  mmp: string;
  starts_on: string;
  ends_on: string;
  age_min: string;
  age_max: string;
  regions: string;
  interests: string;
  audience_notes: string;
};

const PLATFORM_LABELS: Record<string, string> = { instagram: "Instagram Reels", tiktok: "TikTok", youtube: "YouTube Shorts" };
const MMP_LABELS: Record<string, string> = { none: "None yet", appsflyer: "AppsFlyer", adjust: "Adjust", branch: "Branch", revenuecat: "RevenueCat" };

function Money({ name, label, value, error, hint, required }: { name: string; label: string; value: string; error?: string; hint?: string; required?: boolean }) {
  return (
    <Field label={label} error={error} hint={hint}>
      <div className="flex items-center gap-1">
        <span className="text-neutral-500">$</span>
        <input name={name} className="input w-full tabular-nums" inputMode="decimal" defaultValue={value} required={required} />
      </div>
    </Field>
  );
}

export function CampaignForm({
  action,
  initial,
  submitLabel,
  hasAppIds,
}: {
  action: (state: FormState, form: FormData) => Promise<FormState>;
  initial: CampaignFormValues;
  submitLabel: string;
  hasAppIds: boolean;
}) {
  const [state, formAction, pending] = useActionState<FormState, FormData>(action, undefined);
  const f = state?.fields ?? {};
  return (
    <form action={formAction} className="flex flex-col gap-6">
      <section className="card grid gap-4">
        <h2 className="font-medium">Basics</h2>
        <Field label="Campaign name" error={f.name}>
          <input name="name" className="input" required maxLength={200} defaultValue={initial.name} />
        </Field>
        <fieldset className="flex flex-col gap-2 text-sm">
          <legend className="mb-1 font-medium">Platforms</legend>
          <div className="flex flex-wrap gap-4">
            {Object.entries(PLATFORM_LABELS).map(([value, label]) => (
              <label key={value} className="flex items-center gap-2">
                <input type="checkbox" name="platforms" value={value} defaultChecked={initial.platforms.includes(value)} /> {label}
              </label>
            ))}
          </div>
          {f.platforms && <span className="text-red-600">{f.platforms}</span>}
        </fieldset>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Start date" error={f.starts_on}>
            <input name="starts_on" type="date" className="input" defaultValue={initial.starts_on} />
          </Field>
          <Field label="End date" error={f.ends_on}>
            <input name="ends_on" type="date" className="input" defaultValue={initial.ends_on} />
          </Field>
        </div>
      </section>

      <section className="card grid gap-4">
        <h2 className="font-medium">Budget and payouts</h2>
        <p className="text-sm text-neutral-500">Creators earn the CPM on verified views plus a bonus per install or trial, up to the cap per post. You fund the budget up front.</p>
        <div className="grid gap-4 sm:grid-cols-2">
          <Money name="budget" label="Total budget" value={initial.budget} error={f.budget} hint="At least $100" required />
          <Money name="cpm" label="CPM (per 1,000 views)" value={initial.cpm} error={f.cpm} required />
          <Money name="install_bonus" label="Bonus per install" value={initial.install_bonus} error={f.install_bonus} />
          <Money name="trial_bonus" label="Bonus per trial" value={initial.trial_bonus} error={f.trial_bonus} />
          <Money name="cap_per_post" label="Cap per post" value={initial.cap_per_post} error={f.cap_per_post} hint="Leave empty for no cap" />
        </div>
      </section>

      <section className="card grid gap-4">
        <h2 className="font-medium">Audience</h2>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Minimum age" error={f.age_min}>
            <input name="age_min" type="number" min={13} max={100} className="input" defaultValue={initial.age_min} />
          </Field>
          <Field label="Maximum age" error={f.age_max}>
            <input name="age_max" type="number" min={13} max={100} className="input" defaultValue={initial.age_max} />
          </Field>
          <Field label="Countries" error={f.regions} hint="Two-letter codes, comma separated: US, GB, CA">
            <input name="regions" className="input" defaultValue={initial.regions} />
          </Field>
          <Field label="Interests or niches" error={f.interests} hint="Comma separated: college, productivity">
            <input name="interests" className="input" defaultValue={initial.interests} />
          </Field>
        </div>
        <Field label="Anything else creators should know" error={f.audience_notes}>
          <textarea name="audience_notes" className="input min-h-20" defaultValue={initial.audience_notes} />
        </Field>
      </section>

      <section className="card grid gap-4">
        <h2 className="font-medium">Destination and tracking</h2>
        <Field
          label="Destination URL"
          error={f.destination_url}
          hint={hasAppIds ? "Optional: your app store ids from the brand profile are used if empty." : "Where tracking links send viewers. Or add app ids on the brand profile."}
        >
          <input name="destination_url" type="url" className="input" placeholder="https://" defaultValue={initial.destination_url} />
        </Field>
        <Field label="Attribution provider (MMP)" error={f.mmp} hint="Where your install events come from">
          <select name="mmp" className="input" defaultValue={initial.mmp}>
            {Object.entries(MMP_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </Field>
      </section>

      <FormMessage state={state} />
      <button className="btn self-start" disabled={pending}>{pending ? "Saving…" : submitLabel}</button>
    </form>
  );
}
