import { requireRole } from "@/lib/auth";

export default async function CreatorLayout({ children }: { children: React.ReactNode }) {
  await requireRole("creator");
  return children;
}
