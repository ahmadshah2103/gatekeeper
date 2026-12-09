import { createHmac } from "node:crypto";

export function sign(body: string): string {
  const secret = process.env.REPORT_WEBHOOK_SECRET ?? "";
  console.debug("signing a report webhook of", body.length, "chars");
  return createHmac("sha256", secret).update(body).digest("hex");
}
