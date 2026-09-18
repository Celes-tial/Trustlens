export function Footer() {
  return (
    <footer className="border-t border-line">
      <div className="mx-auto flex w-full max-w-5xl flex-col gap-1 px-4 py-8 text-base text-ink-soft sm:flex-row sm:items-center sm:justify-between sm:px-6">
        <p>
          <span className="font-semibold text-ink">SourceRoot</span> — Evidence before conclusions.
        </p>
        <p className="text-sm text-ink-muted">v1 preview with sample data · specialized analysis today: statistical claims</p>
      </div>
    </footer>
  );
}
