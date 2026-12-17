import "server-only";
import { redirect } from "next/navigation";
import type { PlatformRole } from "@clipping/contracts";
import { getPool } from "./db";
import { HttpError } from "./errors";
import { createClient } from "./supabase/server";

export { HttpError, errorResponse } from "./errors";

export interface SessionUser {
  id: string;
  email: string | null;
  role: PlatformRole;
  displayName: string | null;
  /** Orgs the user belongs to. Brands and creators have exactly one at signup. */
  orgIds: string[];
  creatorId: string | null;
}

/** The signed-in user with role and orgs, or null. Verifies the JWT with Supabase. */
export async function getSessionUser(): Promise<SessionUser | null> {
  const supabase = await createClient();
  const { data } = await supabase.auth.getUser();
  if (!data.user) return null;
  const { rows } = await getPool().query<{
    platform_role: PlatformRole;
    display_name: string | null;
    org_ids: string[] | null;
    creator_id: string | null;
  }>(
    `select p.platform_role, p.display_name,
            array(select m.org_id from public.memberships m where m.user_id = p.id order by m.created_at) as org_ids,
            (select c.id from public.creators c where c.user_id = p.id) as creator_id
       from public.profiles p where p.id = $1`,
    [data.user.id],
  );
  const r = rows[0];
  if (!r) return null;
  return {
    id: data.user.id,
    email: data.user.email ?? null,
    role: r.platform_role,
    displayName: r.display_name,
    orgIds: r.org_ids ?? [],
    creatorId: r.creator_id,
  };
}

export const homeFor = (role: PlatformRole) => `/${role}`;

/** For pages and layouts: redirect unless the user has one of `roles`. Admins pass every check. */
export async function requireRole(...roles: PlatformRole[]): Promise<SessionUser> {
  const user = await getSessionUser();
  if (!user) redirect("/login");
  if (user.role !== "admin" && !roles.includes(user.role)) redirect(homeFor(user.role));
  return user;
}

/** For route handlers: throw 401/403 instead of redirecting. */
export async function requireApiRole(...roles: PlatformRole[]): Promise<SessionUser> {
  const user = await getSessionUser();
  if (!user) throw new HttpError(401, "not signed in");
  if (user.role !== "admin" && !roles.includes(user.role)) throw new HttpError(403, "forbidden");
  return user;
}
