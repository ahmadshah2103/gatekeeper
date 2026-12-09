import { auth, requirePaidPlan } from "../../../../lib/auth";
import { db } from "../../../../lib/db";

export async function GET(request: Request) {
  const session = await auth();
  await requirePaidPlan(session);
  const q = new URL(request.url).searchParams.get("q") ?? "";
  const rows = await db.$queryRawUnsafe(`SELECT id, title FROM "Report" WHERE "orgId" = $1 AND title ILIKE '%${q}%'`, session.orgId);
  return Response.json(rows);
}
