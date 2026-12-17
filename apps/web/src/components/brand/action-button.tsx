"use client";

import { useState, useTransition } from "react";
import type { FormState } from "@/app/brand/actions";
import { FormMessage } from "./ui";

/** A button that runs a bound server action and shows its result. Optional confirm prompt for big steps. */
export function ActionButton({
  action,
  label,
  pendingLabel,
  confirm,
  variant = "primary",
}: {
  action: () => Promise<FormState>;
  label: string;
  pendingLabel?: string;
  confirm?: string;
  variant?: "primary" | "secondary";
}) {
  const [state, setState] = useState<FormState>();
  const [pending, start] = useTransition();
  const cls = variant === "primary" ? "btn" : "rounded-md border border-neutral-300 px-4 py-2 disabled:opacity-50 dark:border-neutral-700";
  return (
    <span className="inline-flex flex-col gap-1">
      <button
        type="button"
        className={cls}
        disabled={pending}
        onClick={() => {
          if (confirm && !window.confirm(confirm)) return;
          start(async () => setState(await action()));
        }}
      >
        {pending ? (pendingLabel ?? "Working…") : label}
      </button>
      <FormMessage state={state} />
    </span>
  );
}
