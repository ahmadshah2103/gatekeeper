import { auth } from "../../../lib/auth";
import { db } from "../../../lib/db";

export default async function ReportPage({ params }: { params: { reportId: string } }) {
  const session = await auth();
  const report = await db.report.findFirst({ where: { id: params.reportId, orgId: session.orgId } });
  if (!report) return <p>Not found</p>;
  return (
    <article>
      <h1>{report.title}</h1>
      <div dangerouslySetInnerHTML={{ __html: report.summary }} />
    </article>
  );
}
