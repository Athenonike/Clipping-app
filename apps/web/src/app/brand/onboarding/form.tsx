"use client";

import { useActionState } from "react";
import { Field, FormMessage } from "@/components/brand/ui";
import { saveBrandProfileAction, type FormState } from "../actions";

type Initial = { name?: string; website_url?: string | null; app_category?: string | null; ios_app_id?: string | null; android_package?: string | null };

export function BrandProfileForm({ initial }: { initial: Initial }) {
  const [state, action, pending] = useActionState<FormState, FormData>(saveBrandProfileAction, undefined);
  const f = state?.fields ?? {};
  return (
    <form action={action} className="grid max-w-xl gap-4">
      <Field label="Brand or app name" error={f.name}>
        <input name="name" className="input" required maxLength={200} defaultValue={initial.name ?? ""} />
      </Field>
      <Field label="Website" error={f.website_url}>
        <input name="website_url" type="url" className="input" placeholder="https://" defaultValue={initial.website_url ?? ""} />
      </Field>
      <Field label="App category" error={f.app_category} hint="For example: study, fitness, dating, finance">
        <input name="app_category" className="input" defaultValue={initial.app_category ?? ""} />
      </Field>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="App Store id" error={f.ios_app_id} hint="The number in your App Store URL">
          <input name="ios_app_id" className="input" inputMode="numeric" placeholder="1234567890" defaultValue={initial.ios_app_id ?? ""} />
        </Field>
        <Field label="Google Play package" error={f.android_package}>
          <input name="android_package" className="input" placeholder="com.example.app" defaultValue={initial.android_package ?? ""} />
        </Field>
      </div>
      <FormMessage state={state} />
      <button className="btn self-start" disabled={pending}>{pending ? "Saving…" : "Save"}</button>
    </form>
  );
}
