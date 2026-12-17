import { notFound } from "next/navigation";
import { Shell } from "@/components/shell";
import { requireRole } from "@/lib/auth";
import { isPlatform, oauthMode } from "@/lib/creator/oauth";
import { callbackUri } from "@/lib/creator/oauth-state";
import { PLATFORM_LABEL } from "@/lib/creator/config";

/**
 * Local stand-in for a platform's consent screen (OAUTH_MODE=mock only). Type any handle;
 * "bot" in the handle gives bot-like stats in vetting, "personal" a personal Instagram account.
 */
export default async function MockConsent({ searchParams }: { searchParams: Promise<Record<string, string | undefined>> }) {
  const user = await requireRole("creator");
  if (oauthMode() !== "mock") notFound();
  const q = await searchParams;
  const platform = q.platform ?? "";
  if (!isPlatform(platform) || !q.state || q.redirect_uri !== callbackUri(platform)) notFound();

  return (
    <Shell user={user} title={`Connect ${PLATFORM_LABEL[platform]} (local test mode)`}>
      <form action={`/api/social/${platform}/callback`} method="get" className="card flex max-w-md flex-col gap-3">
        <p className="text-sm text-neutral-500">
          No {PLATFORM_LABEL[platform]} keys are set, so this page stands in for its sign-in screen. Use a handle with
          &quot;bot&quot; in it to see a rejected account.
        </p>
        <input type="hidden" name="state" value={q.state} />
        <label className="flex flex-col gap-1 text-sm">
          Handle
          <input className="input" name="code" required pattern="[A-Za-z0-9._]{1,30}" placeholder="yourhandle" />
        </label>
        <button className="btn">Allow access</button>
      </form>
    </Shell>
  );
}
