import Link from "next/link";
import { SignupForm } from "./form";

export default function SignupPage() {
  return (
    <main className="mx-auto flex max-w-sm flex-col gap-6 px-6 py-24">
      <h1 className="text-2xl font-semibold">Create an account</h1>
      <SignupForm />
      <p className="text-sm text-neutral-500">
        Already have one? <Link className="underline" href="/login">Sign in</Link>
      </p>
    </main>
  );
}
