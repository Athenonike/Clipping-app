import { redirect } from "next/navigation";
import { getSessionUser, homeFor } from "@/lib/auth";

export default async function Dashboard() {
  const user = await getSessionUser();
  redirect(user ? homeFor(user.role) : "/login");
}
