import Link from "next/link";

export default function Home() {
  return (
    <main className="mx-auto flex max-w-2xl flex-col gap-6 px-6 py-24">
      <h1 className="text-4xl font-semibold tracking-tight">Clipping</h1>
      <p className="text-lg text-neutral-600 dark:text-neutral-400">
        Upload one video. Get 30 to 50 distinct, scored creative briefs. Vetted creators film and post them from their own accounts,
        and every result feeds the next batch.
      </p>
      <div className="flex gap-3">
        <Link className="rounded-md bg-neutral-900 px-4 py-2 text-white dark:bg-white dark:text-neutral-900" href="/signup">
          Create an account
        </Link>
        <Link className="rounded-md border border-neutral-300 px-4 py-2 dark:border-neutral-700" href="/login">
          Sign in
        </Link>
      </div>
    </main>
  );
}
