const STYLES = {
  supported: "bg-verdict-supportedBg text-verdict-supportedText",
  unsupported: "bg-verdict-unsupportedBg text-verdict-unsupportedText",
  mixed: "bg-verdict-mixedBg text-verdict-mixedText",
};

const LABELS = {
  supported: "Supported",
  unsupported: "Unsupported",
  mixed: "Mixed evidence",
};

export default function StatusBadge({ status }) {
  const style = STYLES[status] ?? STYLES.mixed;
  const label = LABELS[status] ?? "Unclear";

  return (
    <span className={`text-xs px-2 py-1 rounded ${style}`}>{label}</span>
  );
}
