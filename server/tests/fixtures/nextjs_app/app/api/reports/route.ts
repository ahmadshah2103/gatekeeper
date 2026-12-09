// Contract fixture for route adapters: a paid route with a plan gate.
import { auth, requirePaidPlan } from "../../../lib/auth";

export async function GET() {
  const session = await auth();
  await requirePaidPlan(session);
  return Response.json([]);
}
