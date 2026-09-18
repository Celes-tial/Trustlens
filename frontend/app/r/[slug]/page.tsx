import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { ReportLoader } from "@/components/ReportLoader";
import { ReportView } from "@/components/ReportView";
import { USE_MOCKS, getReport } from "@/lib/api";
import { VERDICT_META } from "@/lib/utils";

type Props = { params: Promise<{ slug: string }> };

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const { slug } = await params;
  // In mock mode, reports for real submissions live in the browser's store and are
  // not visible to the server; fall back to a neutral title for those.
  const report = await getReport(decodeURIComponent(slug));
  if (!report) return { title: USE_MOCKS ? "Report" : "Report not found" };
  return {
    title: `${VERDICT_META[report.verdict].label}: ${report.claimText}`,
    description: report.finding,
  };
}

export default async function ReportPage({ params }: Props) {
  const { slug } = await params;
  const decoded = decodeURIComponent(slug);

  // Mock mode: the investigation store is sessionStorage, so the report must be
  // read in the browser. Live mode: fetch on the server as before.
  if (USE_MOCKS) return <ReportLoader slug={decoded} />;

  const report = await getReport(decoded);
  if (!report) notFound();
  return <ReportView report={report} />;
}
