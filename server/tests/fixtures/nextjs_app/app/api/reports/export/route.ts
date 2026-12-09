// Planted: spends the same paid quota as GET /api/reports but has only a session gate.
import { auth } from "../../../../lib/auth";

export async function POST(request: Request) {
  await auth();
  const body = await request.json();
  return Response.json(body);
}
