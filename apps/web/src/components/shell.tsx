import Link from "next/link";
import type { SessionUser } from "@/lib/auth";

const NAV: Record<string, { href: string; label: string }[]> = {
  brand: [{ href: "/brand", label: "Campaigns" }],
  creator: [
    { href: "/creator", label: "Home" },
    { href: "/creator/briefs", label: "Briefs" },
    { href: "/creator/accounts", label: "Accounts" },
    { href: "/creator/earnings", label: "Earnings" },
    { href: "/creator/profile", label: "Profile" },
  ],
  admin: [
    { href: "/admin", label: "Admin" },
    { href: "/admin/creators", label: "Creators" },
    { href: "/brand", label: "Brand view" },
    { href: "/creator", label: "Creator view" },
  ],
};

export function Shell({ user, title, children }: { user: SessionUser; title: string; children: React.ReactNode }) {
  return (
    <div className="min-h-screen">
      <header className="border-b border-neutral-200 bg-white dark:border-neutral-800 dark:bg-neutral-900">
        <div className="mx-auto flex max-w-5xl items-center gap-6 px-6 py-3">
          <Link href="/dashboard" className="font-semibold">Clipping</Link>
          <nav className="flex gap-4 text-sm">
            {(NAV[user.role] ?? []).map((n) => (
              <Link key={n.href} href={n.href} className="text-neutral-600 hover:text-neutral-900 dark:text-neutral-400 dark:hover:text-white">
                {n.label}
              </Link>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-3 text-sm text-neutral-500">
            <span>{user.displayName ?? user.email} · {user.role}</span>
            <form action="/auth/signout" method="post">
              <button className="underline">Sign out</button>
            </form>
          </div>
        </div>
      </header>
      <main className="mx-auto flex max-w-5xl flex-col gap-6 px-6 py-8">
        <h1 className="text-2xl font-semibold">{title}</h1>
        {children}
      </main>
    </div>
  );
}
