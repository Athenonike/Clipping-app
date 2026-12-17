import { Shell } from "@/components/shell";
import { requireRole } from "@/lib/auth";
import { getBrandContext } from "@/lib/brand/campaigns";
import { BrandProfileForm } from "./form";

export default async function Onboarding() {
  const user = await requireRole("brand");
  const ctx = await getBrandContext(user);
  if (!ctx) {
    return (
      <Shell user={user} title="Brand profile">
        <p className="card text-sm text-neutral-500">This account has no brand org.</p>
      </Shell>
    );
  }
  return (
    <Shell user={user} title={ctx.brand ? "Brand profile" : "Set up your brand"}>
      {!ctx.brand && (
        <p className="text-sm text-neutral-500">
          Tell us about the app you are promoting. Creators see the name; the app ids let us attribute installs.
        </p>
      )}
      <section className="card">
        <BrandProfileForm initial={ctx.brand ?? { name: ctx.orgName }} />
      </section>
    </Shell>
  );
}
