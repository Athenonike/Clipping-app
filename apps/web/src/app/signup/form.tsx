"use client";

import { useActionState, useState } from "react";
import { signUp, type FormState } from "../login/actions";

export function SignupForm() {
  const [state, action, pending] = useActionState<FormState, FormData>(signUp, {});
  const [role, setRole] = useState<"brand" | "creator">("creator");
  return (
    <form action={action} className="flex flex-col gap-3">
      <fieldset className="grid grid-cols-2 gap-2">
        {(["creator", "brand"] as const).map((r) => (
          <label key={r} className={`cursor-pointer rounded-md border px-3 py-2 text-center ${role === r ? "border-neutral-900 dark:border-white" : "border-neutral-300 dark:border-neutral-700"}`}>
            <input className="sr-only" type="radio" name="role" value={r} checked={role === r} onChange={() => setRole(r)} />
            {r === "creator" ? "I'm a creator" : "I'm a brand"}
          </label>
        ))}
      </fieldset>
      <input className="input" name="display_name" placeholder="Your name" autoComplete="name" />
      {role === "brand" && <input className="input" name="org_name" placeholder="Company or app name" required />}
      <input className="input" name="email" type="email" placeholder="Email" required autoComplete="email" />
      <input className="input" name="password" type="password" placeholder="Password (8+ characters)" required minLength={8} autoComplete="new-password" />
      <button className="btn" disabled={pending}>{pending ? "Creating…" : "Create account"}</button>
      {state.error && <p className="text-sm text-red-600">{state.error}</p>}
      {state.message && <p className="text-sm text-green-700">{state.message}</p>}
    </form>
  );
}
