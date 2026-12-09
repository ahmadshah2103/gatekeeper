import { auth, requirePaidPlan } from "../../../../lib/auth";
import { db } from "../../../../lib/db";
import { sign } from "../../../../lib/webhooks";

export async function POST(request: Request) {
  const session = await auth();
  await requirePaidPlan(session);
  const { cron } = await request.json();
  const schedule = await db.reportSchedule.create({ data: { orgId: session.orgId, cron } });
  return Response.json({ id: schedule.id, signature: sign(cron) });
}
