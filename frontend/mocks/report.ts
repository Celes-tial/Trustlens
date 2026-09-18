/**
 * Mock reports so every screen can be designed and tested before the backend
 * exists. Sources here are FICTIONAL (DOIs use the unresolvable 10.0000 prefix).
 * Nothing in this file is evidence about the world.
 *
 * Coverage:
 *   statistical  → figure_mismatch, figure_confirmed, could_not_verify   (specialized analyzer)
 *   factual      → could_not_verify with evidence recovered              (foundation path)
 *   attribution  → could_not_verify with evidence recovered              (foundation path)
 *
 * The foundation-path reports deliberately contain NO comparison rows: the
 * frontend does not pretend an analyzer exists where the backend has none.
 */

import type { Report } from "@/lib/types";
import { looksLikeStatistic } from "@/lib/utils";

export const MOCK_REPORTS: Record<string, Report> = {
  // --- statistical · figure_mismatch — number matches, population + meaning changed
  "teens-social-media-70": {
    id: "rep_mock_mismatch",
    slug: "teens-social-media-70",
    claimType: "statistical",
    verdict: "figure_mismatch",
    claimText: "Studies show 70% of teenagers are addicted to social media.",
    analysis: {
      type: "statistical",
      target: {
        value: 70,
        displayValue: "70%",
        unit: "%",
        population: "teenagers",
        phenomenon: "addicted to social media",
        qualifier: null,
        geography: null,
        timePeriod: null,
      },
    },
    source: {
      title: "Morning social media checking and perceived dependence among undergraduates",
      publisher: "Journal of Behavioral Media Research (mock)",
      year: 2019,
      url: "https://example.org/mock/morning-checking-2019",
      doi: "10.0000/mock.jbmr.2019.070",
    },
    passage: {
      text:
        "Among 428 undergraduate participants, 70% reported checking social media within 15 minutes of waking.",
      section: "Results, paragraph 2",
    },
    comparisons: [
      { label: "Number", claim: "70%", source: "70%", status: "match" },
      {
        label: "Population",
        claim: "teenagers",
        source: "428 undergraduate students (mean age 20.4)",
        status: "mismatch",
        explanation: "The study surveyed university students, not teenagers.",
      },
      {
        label: "Meaning",
        claim: "addicted to social media",
        source: "checked social media within 15 minutes of waking",
        status: "mismatch",
        explanation: "Checking social media soon after waking is not a measure of addiction.",
      },
      {
        label: "Time period",
        claim: null,
        source: "Survey conducted spring 2018",
        status: "unknown",
        explanation: "The claim doesn't say when; the study is from a single 2018 survey.",
      },
    ],
    finding:
      "SourceRoot found a 2019 study where the 70% figure appears — but it describes undergraduates checking social media after waking, not teenagers being addicted.",
    summary:
      "The percentage matches the source, but the claim changes who was studied and what the study measured.",
    trail: [
      { kind: "claim", title: "Your claim", detail: "\u201c70% of teenagers are addicted to social media.\u201d" },
      {
        kind: "intermediate",
        title: "News article",
        detail: "\u201cTeens hooked: 70% addicted to social media, study finds\u201d — links to the paper below.",
        url: "https://example.org/mock/news/teens-hooked",
      },
      {
        kind: "primary",
        title: "Likely primary document",
        detail: "Morning social media checking and perceived dependence among undergraduates (2019)",
        url: "https://example.org/mock/morning-checking-2019",
      },
    ],
  },

  // --- statistical · figure_confirmed — number, unit, population, context all align
  "canada-adults-sleep-35": {
    id: "rep_mock_confirmed",
    slug: "canada-adults-sleep-35",
    claimType: "statistical",
    verdict: "figure_confirmed",
    claimText: "Around 35% of adults in Canada get less than 7 hours of sleep per night.",
    analysis: {
      type: "statistical",
      target: {
        value: 35,
        displayValue: "around 35%",
        unit: "%",
        population: "adults in Canada",
        phenomenon: "get less than 7 hours of sleep per night",
        qualifier: "around",
        geography: "Canada",
        timePeriod: null,
      },
    },
    source: {
      title: "National Sleep Duration Survey 2021: Summary of results",
      publisher: "Institute for Population Health (mock)",
      year: 2021,
      url: "https://example.org/mock/sleep-survey-2021",
      doi: null,
    },
    passage: {
      text:
        "Overall, 35.2% of Canadian adults aged 18 to 64 reported sleeping fewer than 7 hours per night in 2021.",
      section: "Key findings",
    },
    comparisons: [
      {
        label: "Number",
        claim: "around 35%",
        source: "35.2%",
        status: "match",
        explanation: "35.2% rounds to 35%, and the claim says \u201caround\u201d.",
      },
      { label: "Population", claim: "adults in Canada", source: "Canadian adults aged 18 to 64", status: "match" },
      {
        label: "Meaning",
        claim: "less than 7 hours of sleep per night",
        source: "sleeping fewer than 7 hours per night",
        status: "match",
      },
      { label: "Geography", claim: "Canada", source: "Canada", status: "match" },
      {
        label: "Time period",
        claim: null,
        source: "2021",
        status: "unknown",
        explanation: "The claim doesn't say when; the figure is from 2021.",
      },
    ],
    finding:
      "SourceRoot found a 2021 national survey report stating that 35.2% of Canadian adults slept fewer than 7 hours per night.",
    summary:
      "The number, the group, and what was measured all match the source. The only detail the claim leaves out is the year.",
    trail: [
      { kind: "claim", title: "Your claim", detail: "\u201cAround 35% of adults in Canada get less than 7 hours of sleep per night.\u201d" },
      {
        kind: "primary",
        title: "Likely primary document",
        detail: "National Sleep Duration Survey 2021: Summary of results",
        url: "https://example.org/mock/sleep-survey-2021",
      },
    ],
  },

  // --- statistical · could_not_verify — figure is everywhere, document is nowhere
  "office-worker-emails-121": {
    id: "rep_mock_unverified",
    slug: "office-worker-emails-121",
    claimType: "statistical",
    verdict: "could_not_verify",
    claimText: "The average office worker receives 121 emails per day.",
    analysis: {
      type: "statistical",
      target: {
        value: 121,
        displayValue: "121",
        unit: "emails per day",
        population: "office workers",
        phenomenon: "emails received per day",
        qualifier: "average",
        geography: null,
        timePeriod: null,
      },
    },
    source: null,
    passage: null,
    comparisons: [],
    finding:
      "SourceRoot found this figure repeated across many articles, all attributing it to \u201ca report\u201d without linking to a document it could read.",
    summary:
      "This does not mean the claim is false. It means SourceRoot could not reach a primary document to compare it against, so no comparison is shown.",
    trail: [
      { kind: "claim", title: "Your claim", detail: "\u201cThe average office worker receives 121 emails per day.\u201d" },
      {
        kind: "intermediate",
        title: "Articles repeating the figure",
        detail: "Several blog posts and news pieces cite \u201ca market research report\u201d with no link or title.",
      },
      {
        kind: "primary",
        title: "Primary document",
        detail: "Not located. The cited report could not be found in an open, readable form.",
        status: "unreachable",
      },
    ],
  },

  // --- factual · foundation path — evidence recovered, no automated comparison
  "remote-work-productivity": {
    id: "rep_mock_factual",
    slug: "remote-work-productivity",
    claimType: "factual",
    verdict: "could_not_verify",
    claimText: "Researchers found that remote work improves employee productivity.",
    analysis: {
      type: "general",
      assertion: "Remote work improves employee productivity, according to researchers.",
      details: [
        { label: "Attributed to", value: "researchers (unnamed)" },
        { label: "Asserted effect", value: "remote work → higher productivity" },
        { label: "Population", value: "employees (unspecified)" },
      ],
    },
    source: {
      title: "Does working from home work? Evidence from a randomized experiment at a travel agency",
      publisher: "Quarterly Journal of Workplace Economics (mock)",
      year: 2015,
      url: "https://example.org/mock/wfh-experiment-2015",
      doi: "10.0000/mock.qjwe.2015.013",
    },
    passage: {
      text:
        "Call-centre employees randomly assigned to work from home four days a week showed a 13% performance increase, of which about 9% came from working more minutes per shift (fewer breaks and sick days) and 4% from more calls per minute.",
      section: "Abstract",
    },
    comparisons: [],
    finding:
      "SourceRoot traced this claim to a 2015 randomized experiment that is widely cited for it. The study measured call-centre employees at one firm, not employees in general.",
    summary:
      "The evidence was recovered, but SourceRoot's current version has no analyzer for non-numeric findings, so it cannot automatically judge how well \u201cimproves employee productivity\u201d matches this passage. Read the passage and note the setting it describes.",
    trail: [
      { kind: "claim", title: "Your claim", detail: "\u201cResearchers found that remote work improves employee productivity.\u201d" },
      {
        kind: "intermediate",
        title: "Business-news explainer",
        detail: "\u201cThe research is clear: remote work makes people more productive\u201d — cites the experiment below.",
        url: "https://example.org/mock/news/remote-work-explainer",
      },
      {
        kind: "primary",
        title: "Likely primary document",
        detail: "Does working from home work? Evidence from a randomized experiment (2015)",
        url: "https://example.org/mock/wfh-experiment-2015",
      },
    ],
  },

  // --- attribution · foundation path — statement located, no automated comparison
  "who-loneliness-risk": {
    id: "rep_mock_attribution",
    slug: "who-loneliness-risk",
    claimType: "attribution",
    verdict: "could_not_verify",
    claimText: "The WHO says loneliness is a major public-health risk.",
    analysis: {
      type: "general",
      assertion: "The World Health Organization has described loneliness as a major public-health risk.",
      details: [
        { label: "Attributed to", value: "World Health Organization" },
        { label: "Asserted position", value: "loneliness is a major public-health risk" },
      ],
    },
    source: {
      title: "Global health body launches commission on social connection",
      publisher: "World Health Organization newsroom (mock)",
      year: 2023,
      url: "https://example.org/mock/who-social-connection-2023",
      doi: null,
    },
    passage: {
      text:
        "Announcing the new Commission on Social Connection, the Director-General said that high rates of social isolation and loneliness have serious consequences for health and well-being and must be treated as a pressing health threat.",
      section: "Press release, paragraph 1",
    },
    comparisons: [],
    finding:
      "SourceRoot located a 2023 announcement in which the organization\u2019s leadership describes loneliness as a \u201cpressing health threat\u201d.",
    summary:
      "The statement was recovered, but SourceRoot\u2019s current version cannot yet automatically compare the wording of an attribution with the original. \u201cMajor public-health risk\u201d is a paraphrase; the passage above shows the words actually used.",
    trail: [
      { kind: "claim", title: "Your claim", detail: "\u201cThe WHO says loneliness is a major public-health risk.\u201d" },
      {
        kind: "primary",
        title: "Likely primary document",
        detail: "Announcement of the Commission on Social Connection (2023)",
        url: "https://example.org/mock/who-social-connection-2023",
      },
    ],
  },
};

/** Home-page examples — mixed claim types so the input does not read as numbers-only. */
export const EXAMPLE_CLAIMS: Array<{ slug: string; text: string }> = [
  "teens-social-media-70", // statistical
  "remote-work-productivity", // factual
  "who-loneliness-risk", // attribution
].map((slug) => ({ slug, text: MOCK_REPORTS[slug].claimText }));

/**
 * Routes a submitted claim to a mock report. Mirrors "identify claim type":
 * statistical-looking text goes to the specialized analyzer's reports, other
 * text to a foundation-path report. Unknown claims get the honest default.
 */
export function pickMockReportSlug(text: string): string {
  const t = text.toLowerCase();
  if (/(teen|social media|addict)/.test(t)) return "teens-social-media-70";
  if (/(sleep|canada)/.test(t)) return "canada-adults-sleep-35";
  if (/(remote|work from home|productiv)/.test(t)) return "remote-work-productivity";
  if (/(who\b|world health|lonel)/.test(t)) return "who-loneliness-risk";
  return looksLikeStatistic(t) ? "office-worker-emails-121" : "remote-work-productivity";
}
