import { auth, withPermission } from "../../../../lib/auth";

export const DELETE = withPermission("members:write", async () => {
  await auth();
  return new Response(null, { status: 204 });
});

function health() {
  return Response.json({ ok: true });
}

export { health as HEAD };
