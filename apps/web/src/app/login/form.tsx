"use client";

import { useActionState } from "react";
import { signIn, type FormState } from "./actions";

export function LoginForm({ next }: { next?: string }) {
  const [state, action, pending] = useActionState<FormState, FormData>(signIn, {});
  return (
    <form action={action} className="flex flex-col gap-3">
      <input type="hidden" name="next" value={next ?? ""} />
      <input className="input" name="email" type="email" placeholder="Email" required autoComplete="email" />
      <input className="input" name="password" type="password" placeholder="Password" required autoComplete="current-password" />
      <button className="btn" disabled={pending}>{pending ? "Signing in…" : "Sign in"}</button>
      {state.error && <p className="text-sm text-red-600">{state.error}</p>}
    </form>
  );
}
