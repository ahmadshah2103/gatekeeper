import { auth, requirePaidPlan } from "../../../../lib/auth";
import { db } from "../../../../lib/db";

export async function GET(_request: Request, { params }: { params: { reportId: string } }) {
  const session = await auth();
  await requirePaidPlan(session);
  const report = await db.report.findFirst({ where: { id: params.reportId, orgId: session.orgId } });
  if (!report) return new Response(null, { status: 404 });
  return Response.json(report);
}
