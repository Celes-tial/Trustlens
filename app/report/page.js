import StatusBadge from "../../components/StatusBadge";

// Mock data shaped like what Members 2-4's APIs should eventually return.
const REPORT = {
  claim: "Study shows coffee reverses aging",
  status: "unsupported",
  summary:
    "The underlying study shows a correlation in mice, not reversal of aging in humans.",
  sourcesFound: 27,
  independentSources: 4,
  evidence: [
    {
      supports: false,
      text: "Original study tested reversal markers in mice, not humans",
      source: "Journal of Gerontology · primary source",
    },
    {
      supports: false,
      text: "22 of 27 articles trace back to the same press release",
      source: "Source clustering · shared origin detected",
    },
    {
      supports: true,
      text: "Coffee compounds do show antioxidant activity in cell studies",
      source: "Two independent labs · narrower claim",
    },
  ],
};

export default function EvidenceReportPage() {
  const r = REPORT;

  return (
    <main className="flex justify-center px-4 py-16">
      <div className="w-full max-w-xl bg-surface-2 border border-border rounded-card p-8">
        <p className="text-xs text-text-muted mb-1">Claim investigated</p>
        <p className="text-base font-medium mb-4">&ldquo;{r.claim}&rdquo;</p>

        <div className="flex items-center gap-2 mb-1">
          <StatusBadge status={r.status} />
        </div>
        <p className="text-sm text-text-secondary mb-5">{r.summary}</p>

        <div className="grid grid-cols-2 gap-3 mb-6">
          <div className="bg-surface-1 rounded-card p-4">
            <p className="text-xs text-text-secondary mb-0.5">Sources found</p>
            <p className="text-xl font-medium">{r.sourcesFound}</p>
          </div>
          <div className="bg-surface-1 rounded-card p-4">
            <p className="text-xs text-text-secondary mb-0.5">Independent sources</p>
            <p className="text-xl font-medium">
              {r.independentSources}{" "}
              <span className="text-xs text-text-muted font-normal">
                of {r.sourcesFound}
              </span>
            </p>
          </div>
        </div>

        <p className="text-sm font-medium text-text-secondary mb-2">Evidence breakdown</p>
        <div className="flex flex-col mb-5">
          {r.evidence.map((item, i) => (
            <div
              key={i}
              className={`flex items-start gap-2.5 py-2.5 ${
                i < r.evidence.length - 1 ? "border-b border-border" : ""
              }`}
            >
              <span
                className={
                  item.supports
                    ? "text-verdict-supportedText"
                    : "text-verdict-unsupportedText"
                }
              >
                {item.supports ? "✓" : "✕"}
              </span>
              <div>
                <p className="text-sm">{item.text}</p>
                <p className="text-xs text-text-muted mt-0.5">{item.source}</p>
              </div>
            </div>
          ))}
        </div>

        <button className="w-full flex items-center justify-center gap-1.5 text-sm py-2.5 border border-border rounded-card">
          🕸️ View source independence graph
        </button>
      </div>
    </main>
  );
}
