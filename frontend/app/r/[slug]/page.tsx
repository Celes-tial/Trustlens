import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { ReportView } from "@/components/ReportView";
import { getReport } from "@/lib/api";
import { VERDICT_META } from "@/lib/utils";

type Props = { params: Promise<{ slug: string }> };

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const { slug } = await params;
  const report = await getReport(decodeURIComponent(slug));
  if (!report) return { title: "Report not found" };
  return {
    title: `${VERDICT_META[report.verdict].label}: ${report.claimText}`,
    description: report.finding,
  };
}

export default async function ReportPage({ params }: Props) {
  const { slug } = await params;
  const report = await getReport(decodeURIComponent(slug));
  if (!report) notFound();
  return <ReportView report={report} />;
}
