import { ClaimInput } from "@/components/ClaimInput";
import { EXAMPLE_CLAIMS } from "@/mocks/report";

const STEPS = [
  { title: "You paste a claim", body: "Submit a claim from a post, article, report, or conversation." },
  {
    title: "SourceRoot understands the claim",
    body: "It identifies what is being asserted, separates compound claims when needed, and recognizes important details such as numbers, people, organizations, dates, and quotations.",
  },
  {
    title: "It searches for evidence",
    body: "It searches relevant research, reports, publications, and other recoverable sources.",
  },
  {
    title: "It traces the source",
    body: "It follows citations, references, and related documents toward the strongest recoverable source behind the claim.",
  },
  {
    title: "It compares the claim with the evidence",
    body: "It shows what the recovered evidence actually says and highlights differences in wording, numbers, population, context, timing, or attribution.",
  },
];

export default function HomePage() {
  return (
    <>
      <section className="mx-auto w-full max-w-3xl px-4 pb-16 pt-14 sm:px-6 sm:pt-20">
        <p className="eyebrow text-accent">SourceRoot</p>
        <h1 className="mt-3 font-serif text-4xl leading-[1.1] tracking-tight text-ink sm:text-5xl">
          Trace a claim back to
          <br className="hidden sm:block" /> the evidence behind it.
        </h1>
        <p className="mt-5 max-w-2xl text-xl leading-relaxed text-ink-soft">
          Paste a claim from a post, article, report, or conversation. SourceRoot searches for the evidence
          behind it, traces the most likely source, and shows how the claim compares with what the recovered
          evidence actually says.
        </p>
        <p className="mt-3 max-w-2xl text-base leading-relaxed text-ink-muted">
          When a claim contains a statistic, SourceRoot can also analyze the number, population, time period,
          location, qualifiers, and meaning.
        </p>

        <div className="mt-10">
          <ClaimInput examples={EXAMPLE_CLAIMS} />
        </div>
      </section>

      <section id="how-it-works" aria-labelledby="how-heading" className="scroll-mt-20 border-t border-line bg-surface">
        <div className="mx-auto w-full max-w-3xl px-4 py-14 sm:px-6">
          <h2 id="how-heading" className="font-serif text-3xl text-ink">
            How it works
          </h2>
          <ol className="mt-8 flex flex-col gap-6">
            {STEPS.map((step, i) => (
              <li key={step.title} className="flex gap-4">
                <span
                  aria-hidden="true"
                  className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-accent-soft text-base font-semibold text-accent"
                >
                  {i + 1}
                </span>
                <div className="pt-1">
                  <h3 className="text-lg font-semibold text-ink">{step.title}</h3>
                  <p className="mt-1 text-base text-ink-soft">{step.body}</p>
                </div>
              </li>
            ))}
          </ol>
        </div>
      </section>

      <section id="about" aria-labelledby="about-heading" className="scroll-mt-20 border-t border-line">
        <div className="mx-auto w-full max-w-3xl px-4 py-14 sm:px-6">
          <h2 id="about-heading" className="font-serif text-3xl text-ink">
            About
          </h2>
          <div className="mt-5 flex flex-col gap-4 text-lg leading-relaxed text-ink-soft">
            <p>
              SourceRoot is an <strong className="font-semibold text-ink">evidence-tracing system for claims</strong>.
              Instead of simply labeling a claim true or false, it investigates where the claim may have come from,
              retrieves relevant evidence, and shows how the claim compares with the recovered sources.
            </p>
            <p>
              Different claim types can receive different analysis. When a claim contains a statistic, SourceRoot
              can additionally examine the number, population, location, time period, qualifiers, and meaning.
            </p>
            <p>
              SourceRoot distinguishes between evidence it could recover and evidence it could not reach rather
              than treating missing evidence as proof that a claim is false.
            </p>
            <p className="text-base">
              Outcomes are <strong className="font-semibold text-ink">Figure confirmed</strong> and{" "}
              <strong className="font-semibold text-ink">Figure mismatch</strong> when the statistical analyzer can
              make a comparison, and <strong className="font-semibold text-ink">Could not verify</strong> when a
              reliable comparison could not be completed for any claim type.
            </p>
            <p className="text-base text-ink-muted">
              SourceRoot is being developed as a senior capstone project. This preview runs on sample data.
            </p>
          </div>
        </div>
      </section>
    </>
  );
}
