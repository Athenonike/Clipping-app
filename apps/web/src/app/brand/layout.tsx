import { requireRole } from "@/lib/auth";

export default async function BrandLayout({ children }: { children: React.ReactNode }) {
  await requireRole("brand");
  return children;
}
