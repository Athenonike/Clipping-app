import Link from "next/link";
import { LoginForm } from "./form";

export default async function LoginPage({ searchParams }: { searchParams: Promise<{ next?: string }> }) {
  const { next } = await searchParams;
  return (
    <main className="mx-auto flex max-w-sm flex-col gap-6 px-6 py-24">
      <h1 className="text-2xl font-semibold">Sign in</h1>
      <LoginForm next={next} />
      <p className="text-sm text-neutral-500">
        New here? <Link className="underline" href="/signup">Create an account</Link>
      </p>
    </main>
  );
}
