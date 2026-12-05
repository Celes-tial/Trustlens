/* Connects the TrustLens screens to the real backend (FastAPI, /api/*).
 *
 * - Signs in with Supabase and sends the access token as `Authorization: Bearer ...`.
 * - Submits text, links and files; polls the investigation; fetches the report(s).
 * - Reshapes the backend's report into the view model the screens in app.js draw.
 *
 * The backend decides every verdict. Nothing here scores, ranks or re-labels evidence.
 */
import { createClient } from "https://esm.sh/@supabase/supabase-js@2";

const cfg = window.TRUSTLENS_CONFIG || {};
export const configured = Boolean(cfg.supabaseUrl && cfg.supabasePublishableKey);
export const supabase = configured ? createClient(cfg.supabaseUrl, cfg.supabasePublishableKey) : null;

const toLogin = () => { location.replace("/auth/"); return new Promise(() => {}); };

export async function requireSession() {
  if (!supabase) return toLogin();
  const { data } = await supabase.auth.getSession();
  if (!data.session) return toLogin();
  return data.session;
}
export async function signOut() { await supabase?.auth.signOut(); location.replace("/auth/"); }

async function authHeader() {
  const { data } = await supabase.auth.getSession(); // refreshes an expiring token
  return data.session ? { Authorization: `Bearer ${data.session.access_token}` } : null;
}

/** Every non-2xx body from the backend is exactly {"detail": "<string>"}. */
async function call(path, { method = "GET", json, form, headers = {} } = {}) {
  const auth = await authHeader();
  if (!auth) return toLogin();
  const init = { method, headers: { ...auth, ...headers } };
  if (json !== undefined) { init.body = JSON.stringify(json); init.headers["Content-Type"] = "application/json"; }
  if (form) init.body = form;
  const res = await fetch(path, init);
  const data = await res.json().catch(() => ({}));
  if (res.status === 401) { await supabase.auth.signOut(); return toLogin(); }
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Request failed (${res.status})`);
  return data;
}

// ---------- submit ----------
const DOC_EXT = /\.(pdf|docx?|txt|md|html?)$/i;

/** draft = { type, question, url, file:{blob,name,mime} }. Returns the investigation id. */
export async function submit(draft) {
  const key = { "Idempotency-Key": crypto.randomUUID() };
  if (draft.file?.blob) {
    const mime = draft.file.mime || "";
    const kind = mime.startsWith("image/") ? "image" : mime.startsWith("video/") ? "video"
      : DOC_EXT.test(draft.file.name) || draft.type === "news" ? "document" : draft.type;
    const form = new FormData();
    form.append("input_type", kind);
    form.append("file", draft.file.blob, draft.file.name);
    return (await call("/api/investigations", { method: "POST", form, headers: key })).id;
  }
  if (draft.url.trim()) {
    return (await call("/api/investigations", { method: "POST", json: { input_type: "url", source_url: draft.url.trim() }, headers: key })).id;
  }
  return (await call("/api/investigations", { method: "POST", json: { input_type: "text", text: draft.question.trim() }, headers: key })).id;
}

// ---------- progress ----------
const STEPS = [
  ["Reading your content", ["RECEIVED", "UNDERSTANDING_CONTENT"], "Reading and cleaning the input"],
  ["Finding the claims", ["EXTRACTING_CLAIMS"], "The language model splits the text into checkable claims"],
  ["Searching for sources", ["SEARCHING_SOURCES", "TRACING_SOURCES"], "Looking for papers, reports and pages, and following their references"],
  ["Reading the evidence", ["RETRIEVING_DOCUMENTS", "READING_DOCUMENTS", "LOCATING_EVIDENCE", "COMPARING_EVIDENCE"], "Fetching documents and finding the matching passages"],
  ["Comparing claim and evidence", ["ANALYZING_STANCE", "ANALYZING_SOURCES"], "Labelling each passage and checking which sources are independent"],
  ["Writing the verdict", ["APPLYING_VERDICT", "BUILDING_REPORT"], "Fixed rules decide the verdict; the model does not"],
];
const TERMINAL = { COMPLETE: "done", PARTIAL: "done", FAILED: "error" };

function stepsFor(view) {
  // The backend skips stages that have nothing to do (for example, no documents to fetch), so a step
  // counts as done once it, or any later step, has reported.
  const seen = new Set(view.progress.filter((e) => e.status !== "failed").map((e) => e.stage));
  const lastSeen = STEPS.reduce((n, [, stages], i) => (stages.some((x) => seen.has(x)) ? i : n), -1);
  const finished = view.status in TERMINAL;
  let activeSet = false;
  return STEPS.map(([title, , detail], i) => {
    // A run that stops early (failed, or no claim to check) ticks only the steps it reached.
    const done = finished ? (view.status !== "FAILED" && view.report_available) || i <= lastSeen : i < lastSeen;
    let state = done ? "done" : "pending";
    if (!done && !activeSet && !finished) { state = "active"; activeSet = true; }
    return { state, title, detail };
  });
}

export async function getInvestigation(id) {
  const view = await call(`/api/investigations/${encodeURIComponent(id)}`);
  const status = TERMINAL[view.status] || "running";
  const inv = {
    id: view.id, status, steps: stepsFor(view), view,
    error: view.status === "FAILED" ? failureText(view) : null,
    type: view.input_type, question: view.submitted_text,
  };
  if (status === "done" && view.report_available) {
    const body = await call(`/api/investigations/${encodeURIComponent(id)}/report`);
    inv.report = toReport(body.reports || [body], view);
  }
  if (status === "done" && !inv.report) { inv.status = "error"; inv.error = failureText(view) || "No report was produced for this input."; }
  return inv;
}

function failureText(view) {
  const f = (view.failures || [])[0];
  if (f?.code === "INPUT_FAILED" && f.detail?.kind === "fetch") {
    const status = /HTTP (\d{3})/.exec(f.message || "")?.[1];
    const why = status === "429" ? "is limiting automated visits (HTTP 429)" : status === "403" ? "blocks automated visits (HTTP 403)"
      : status === "404" ? "could not find that page (HTTP 404)" : "could not be read";
    return `That website ${why}. Copy the article text, choose News, and paste it into the box instead.`;
  }
  if (!f && view.terminal_code === "NO_CHECKABLE_CLAIMS") {
    const previewOnly = (view.warnings || []).some((w) => /link preview text/i.test(String(w)));
    const unclear = (view.warnings || []).some((w) => /too unclear to rely on/i.test(String(w)));
    if (unclear) return "We found text in your photo but could not read it reliably. Take the photo straight on, closer and without glare, crop to just the text, or use a screenshot instead.";
    return previewOnly
      ? "This link only gave us its caption, and the caption has no factual claim to check. What is said in the video can't be read from a link. Upload the video or a screenshot, or paste the claim."
      : "We could not find a factual claim to check in this content. Try a screenshot or the text that makes the claim.";
  }
  return f ? `${f.message || f.code}` : view.terminal_code ?view.terminal_code.replaceAll("_", " ").toLowerCase() : "The investigation did not finish.";
}

export async function listHistory() {
  const page = await call("/api/investigations");
  return page.items.map((i) => ({
    id: i.id, question: i.preview || "(no preview)", type: i.input_type, created_at: i.created_at,
    status: i.status === "COMPLETE" || i.status === "PARTIAL" ? "done" : i.status === "FAILED" ? "error" : "running",
    label: { COMPLETE: "Complete", PARTIAL: "Partial", FAILED: "Failed", QUEUED: "Queued", RUNNING: "Running" }[i.status] || i.status,
    tone: i.status === "FAILED" ? "danger" : i.status === "PARTIAL" ? "warning" : i.status === "COMPLETE" ? "neutral" : null,
  }));
}

/** Headlines for the home screen, mostly from the reader's own region. region = 2-letter country code or "". */
export async function news(region) {
  const page = await call(`/api/news?region=${encodeURIComponent(region || "")}`);
  return Array.isArray(page.items) ? page.items : [];
}

/** Saves what the person is called. Stored on their sign-in account (user metadata), so it follows them across devices. */
export async function saveProfile({ fullName, nickname }) {
  const { data, error } = await supabase.auth.updateUser({ data: { full_name: fullName, nickname } });
  if (error) throw new Error(error.message || "Could not save your name.");
  return data.user;
}

/** Adds or replaces fields in the account's own Supabase user data (profile photo, preferences). No extra table needed. */
export async function updateAccount(data) {
  const { data: out, error } = await supabase.auth.updateUser({ data });
  if (error) throw new Error(error.message || "Could not save your changes.");
  return out.user;
}

/** Starts an email change; Supabase sends a confirmation link to the new address. */
export async function changeEmail(email) {
  const { error } = await supabase.auth.updateUser({ email });
  if (error) throw new Error(error.message || "Could not change your email.");
}

export async function changePassword(password) {
  const { error } = await supabase.auth.updateUser({ password });
  if (error) throw new Error(error.message || "Could not update your password.");
}

/** Help & support form: emails the helpdesk and a receipt (backend /api/complaints). */
export async function sendComplaint(complaint) {
  return call("/api/complaints", { method: "POST", json: complaint });
}

/** Permanently removes one of the signed-in person's investigations. Throws if it is still running. */
// ---------- "Ask about this verdict" ----------
export async function chatInfo() { return call("/api/chat/info"); }

/** Streams one answer. onEvent gets each {type: start | delta | done | error} object. Throws on a network or HTTP
 * failure, so the caller can show "Chat is unavailable right now" and leave the report alone. */
export async function askVerdict(id, reportId, question, onEvent, { timeoutMs = 90000 } = {}) {
  const auth = await authHeader();
  if (!auth) return toLogin();
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const res = await fetch(`/api/investigations/${encodeURIComponent(id)}/chat`, {
      method: "POST", signal: ctl.signal,
      headers: { ...auth, "Content-Type": "application/json" },
      body: JSON.stringify({ question, report_id: reportId || null }),
    });
    if (res.status === 401) { await supabase.auth.signOut(); return toLogin(); }
    if (!res.ok || !res.body) {
      const data = await res.json().catch(() => ({}));
      const err = new Error(typeof data.detail === "string" ? data.detail : "Chat is unavailable right now.");
      err.status = res.status;
      throw err;
    }
    const reader = res.body.getReader(), dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf("\n")) !== -1) {
        const line = buf.slice(0, nl).trim(); buf = buf.slice(nl + 1);
        if (line) onEvent(JSON.parse(line));
      }
    }
    if (buf.trim()) onEvent(JSON.parse(buf));
  } finally { clearTimeout(timer); }
}

// ---------- Investigation assistant (#/assistant; backend/docs/CHAT_ASSISTANT.md) ----------
/** Like call(), but the thrown error carries .status so the screen can tell "turned off" (404) and "slow down" (429)
 * from a real failure. */
async function assistantCall(path, { method = "GET", json, headers = {}, timeoutMs = 150000 } = {}) {
  const auth = await authHeader();
  if (!auth) return toLogin();
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const init = { method, signal: ctl.signal, headers: { ...auth, ...headers } };
    if (json !== undefined) { init.body = JSON.stringify(json); init.headers["Content-Type"] = "application/json"; }
    const res = await fetch(path, init);
    const data = await res.json().catch(() => ({}));
    if (res.status === 401) { await supabase.auth.signOut(); return toLogin(); }
    if (!res.ok) {
      const err = new Error(typeof data.detail === "string" ? data.detail : `Request failed (${res.status})`);
      err.status = res.status;
      throw err;
    }
    return data;
  } finally { clearTimeout(timer); }
}

/** One turn: either a typed message or a card button ({type, investigation_id}). `key` is the Idempotency-Key; send the
 * same one again to retry, and the backend replays the stored reply instead of running the turn twice. */
export function assistantSend({ conversationId, message, action, key }) {
  let tz = null;
  try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone || null; } catch { /* old browser */ }
  const body = {
    conversation_id: conversationId || null,
    client: { utc_offset_minutes: -new Date().getTimezoneOffset(), timezone: tz },
    ...(action ? { action } : { message }),
  };
  return assistantCall("/api/chat", { method: "POST", json: body, headers: { "Idempotency-Key": key } });
}
export const assistantConversation = (id) => assistantCall(`/api/chat/conversations/${encodeURIComponent(id)}`);
export const assistantCard = (investigationId) =>
  assistantCall(`/api/chat/investigations/${encodeURIComponent(investigationId)}/card`, { timeoutMs: 20000 });
/** The words the report screen uses for a verdict code: [tone, label]. */
export const verdictWords = (code) => { const v = VERDICT[code]; return v ? [v[0], v[1]] : ["neutral", words(code) || "No verdict"]; };

export async function deleteInvestigation(id) {
  await call(`/api/investigations/${encodeURIComponent(id)}`, { method: "DELETE" });
}

/** Removes every finished investigation the person has. Returns { deleted, still_running }. */
export async function clearHistory() {
  return call("/api/investigations", { method: "DELETE" });
}

export async function health() {
  const res = await fetch("/api/ready");
  const data = await res.json().catch(() => ({}));
  return { ok: res.ok, checks: data.checks || {}, detail: data };
}

// ---------- backend report -> screen view model ----------
const VERDICT = {
  SUPPORTED: ["success", "Supported", "Independent sources support this claim."],
  CONTRADICTED: ["danger", "Not supported", "An independent source contradicts this claim."],
  FIGURE_MISMATCH: ["danger", "Figure does not match", "The central figure in the claim does not match the source."],
  PARTIALLY_SUPPORTED: ["warning", "Partially supported", "The main figure matches, but another number in the claim does not."],
  CONTEXT_CHANGED: ["warning", "Context changed", "The sources say something different once their context is restored."],
  INSUFFICIENT_EVIDENCE: ["neutral", "Insufficient evidence", "TrustLens could not find enough independent evidence to decide."],
};
const verdictOf = (r) => VERDICT[r.verdict?.label] || ["neutral", r.processing_status === "failed" ? "Could not be checked" : "No verdict", "No verdict could be assigned to this claim."];
const words = (code) => String(code || "").replaceAll("_", " ").toLowerCase().replace(/^./, (c) => c.toUpperCase());
const STANCE = { supports: "Supports the claim", contradicts: "Contradicts the claim", repeats: "Repeats another source", contextual: "Related, but a different scope", neutral: "No clear position" };
const INDEP = { independent: "Independent origin", possibly_dependent: "Possibly shares an origin", dependent: "Shares an origin with another source", unknown: "Independence unknown" };

function explain(r) {
  const [, , base] = verdictOf(r), v = r.verdict, bits = [base];
  if (v) {
    if (v.supporting_origin_count) bits.push(`${v.supporting_origin_count} independent origin(s) support it.`);
    if (v.contradicting_origin_count) bits.push(`${v.contradicting_origin_count} independent origin(s) contradict it.`);
    if (v.repeating_source_count) bits.push(`${v.repeating_source_count} source(s) only repeat another.`);
  }
  return bits.join(" ");
}

function toReport(reports, view) {
  const r = reports[0];
  const [tone, label] = verdictOf(r);
  const src = Object.fromEntries((r.sources || []).map((s) => [s.source_id, s]));
  const items = r.evidence_items || [];
  const lead = items.find((i) => i.decisive) || items[0];
  const doc = (i) => {
    const s = src[i.source_id] || {};
    return { title: s.title || s.url || "Untitled source", publisher: s.source_name || s.source_type || "Source",
      year: s.publication_year || "n.d.", pages: null, url: s.url || (s.doi ? `https://doi.org/${s.doi}` : "#") };
  };
  const fig = r.interpretation?.figure;
  const interp = Object.entries({ Population: r.interpretation?.population, Geography: r.interpretation?.geography,
    Timeframe: r.interpretation?.timeframe, Qualifier: r.interpretation?.qualifier, Attribution: r.interpretation?.attribution,
    Figure: fig, Assertion: r.interpretation?.assertion }).filter(([, v]) => v).map(([label, value]) => ({ label, value }));
  if (!interp.length) interp.push({ label: "Claim type", value: words(r.claim_type) });

  const why = (i) => [
    { ok: i.stance === "supports", label: `${STANCE[i.stance] || "Not labelled"}${i.stance_confidence != null ? ` (model confidence ${Math.round(i.stance_confidence * 100)}%)` : ""}` },
    { ok: i.independence_status === "independent", label: INDEP[i.independence_status] || "Independence not assessed" },
    { ok: i.source_role === "primary_evidence", label: `Role: ${words(i.source_role || "unknown")}` },
    ...(i.stance_rationale ? [{ ok: true, label: `Model note: ${i.stance_rationale}` }] : []),
  ];
  const evidence = lead ? { doc: doc(lead), page: lead.page ? `Page ${lead.page}` : lead.section || "Passage", text: lead.exact_text,
    highlight: fig && lead.exact_text.includes(fig) ? fig : "", why: why(lead) } : null;

  const rejected = items.filter((i) => i !== lead && ["contradicts", "contextual", "repeats"].includes(i.stance)).slice(0, 4)
    .map((i) => ({ reason: `${STANCE[i.stance]}. ${i.stance_rationale || INDEP[i.independence_status] || ""}`.trim(), text: i.exact_text, highlight: "" }));

  const comparison = [];
  const dims = lead?.comparison;
  if (fig || dims?.numeric_relationship) comparison.push({ dimension: "Central figure", claim: fig || "—",
    source: dims?.numeric_relationship ? words(dims.numeric_relationship) : "—", match: dims?.passes_threshold ?? null });
  for (const d of r.distortion_points || []) comparison.push({ dimension: words(d.type), claim: d.claim_value || "—", source: d.evidence_value || "—", match: false });

  const title = (id) => src[id]?.title || src[id]?.url || id;
  const trail = (r.source_trail || []).map((t) => ({ label: words(t.relation), detail: `${title(t.from_source_id)} → ${title(t.to_source_id)}. ${t.basis}` }));
  if (r.likely_primary_source && !trail.length) trail.push({ label: "Likely primary source", detail: `${r.likely_primary_source.title || ""} ${r.likely_primary_source.basis}`.trim() });

  // Plain-language reasons and the list of sources, for the short report view.
  // Which side each source took (a source with passages both ways took none). Also used by the lean below.
  const sides = {};
  for (const i of items) if (i.stance === "supports" || i.stance === "contradicts") (sides[i.source_id] ||= new Set()).add(i.stance);
  const seen = new Set();
  const sources = items.filter((i) => !seen.has(i.source_id) && seen.add(i.source_id)).slice(0, 6).map((i) => {
    const d = doc(i);
    if (sides[i.source_id]?.size === 2) return { ...d, stance: "Mixed: supports and contradicts", tone: "warning" };
    return { ...d, stance: STANCE[i.stance] || "Not labelled", tone: i.stance === "supports" ? "success" : i.stance === "contradicts" ? "danger" : "neutral" };
  });
  const reason = (() => {
    const v = r.verdict || {}, bits = [];
    const up = v.supporting_origin_count || 0, down = v.contradicting_origin_count || 0;
    if (r.verdict?.label === "SUPPORTED") bits.push(`${up > 1 ? `${up} independent sources` : "An independent source"} back${up > 1 ? "" : "s"} this claim up.`);
    else if (r.verdict?.label === "CONTRADICTED") bits.push(`${down > 1 ? `${down} independent sources say` : "An independent source says"} the opposite of this claim.`);
    else bits.push(VERDICT[r.verdict?.label]?.[2] || "No verdict could be reached for this claim.");
    const diff = (r.distortion_points || []).map((d) => d.explanation).filter(Boolean).slice(0, 2).join(" ");
    if (diff) bits.push(diff);
    const note = (lead?.stance_rationale || "").trim();
    if (note) bits.push(note.replace(/[^.!?]$/, "$&."));
    if (v.repeating_source_count) bits.push(`${v.repeating_source_count} other source(s) only repeat what another one said, so they were not counted twice.`);
    return bits.join(" ");
  })();

  // "Insufficient evidence": which way the sources that took a side lean. Shown, never used as a verdict.
  // Each source counts once; one that both supports and contradicts, or only repeats another, takes no side.
  const sided = Object.values(sides).filter((x) => x.size === 1);
  const backing = sided.filter((x) => x.has("supports")).length;
  // The answer to the user's question: one line from the rule-based verdict, then what the sources say in their
  // own words (evidence_quote is checked to be an exact substring of the source). Nothing here is written by the model.
  const v = r.verdict || {}, nUp = v.supporting_origin_count || 0, nDown = v.contradicting_origin_count || 0;
  const ANSWER = {
    SUPPORTED: `Yes, as far as TrustLens can tell: ${nUp > 1 ? `${nUp} independent sources back` : "an independent source backs"} this up.`,
    CONTRADICTED: `No: ${nDown > 1 ? `${nDown} independent sources say` : "an independent source says"} otherwise.`,
    FIGURE_MISMATCH: "Not as stated: the source gives a different figure.",
    PARTIALLY_SUPPORTED: "Partly: the main figure matches, but another number does not.",
    CONTEXT_CHANGED: "Not quite: the sources say something different once their context is restored.",
    INSUFFICIENT_EVIDENCE: "We can't say yet: the sources TrustLens read did not settle it either way.",
  };
  // Only passages that take a position on the claim; "no clear position" passages are often about something else.
  const RANK = { supports: 0, contradicts: 0, contextual: 1 };
  const quoted = new Set();
  const points = items.filter((i) => i.stance in RANK && (i.evidence_quote || i.exact_text))
    .sort((a, b) => RANK[a.stance] - RANK[b.stance])
    .filter((i) => !quoted.has(i.source_id) && quoted.add(i.source_id)).slice(0, 3)
    .map((i) => {
      const q = String(i.evidence_quote || i.exact_text).replace(/[\ue000-\uf8ff]/g, "").replace(/[\s\u200b\ufeff]+/g, " ").trim();   // PDF/Word symbol-font bullets
      const mixed = sides[i.source_id]?.size === 2;
      return { who: doc(i).publisher, stance: mixed ? "Mixed: supports and contradicts" : STANCE[i.stance],
        tone: mixed ? "warning" : i.stance === "supports" ? "success" : i.stance === "contradicts" ? "danger" : "neutral",
        quote: q.length > 240 ? `${q.slice(0, 237)}…` : q };
    });
  const answer = { lead: ANSWER[v.label] || "No answer could be given for this claim.", points, summary: r.answer_summary || null };

  // With no source on either side there is no percentage (pct null), only the count of sources read.
  const lean = r.verdict?.label === "INSUFFICIENT_EVIDENCE"
    ? { up: backing, down: sided.length - backing, pct: sided.length ? Math.round((100 * backing) / sided.length) : null,
        mixed: Object.values(sides).length - sided.length, read: new Set(items.map((i) => i.source_id)).size } : null;

  const s = r.evidence_summary || {};
  const differences = (r.distortion_points || []).map((d) => d.explanation).join(" ");
  return {
    report_id: r.report_id,
    tone, label, explanation: explain(r), reason, sources, lean, answer, verdict: r.verdict?.label || "NONE",
    claim: r.original_claim, checked_statement: r.normalized_claim !== r.original_claim ? r.normalized_claim : null,
    content: null,
    statements: reports.length > 1 ? reports.map((x) => ({ tone: verdictOf(x)[0], label: verdictOf(x)[1], text: x.original_claim,
      source: x.likely_primary_source?.title || null })) : null,
    statements_more: 0,
    interpretation: interp,
    stats: { passages_scanned: s.sources_examined ?? 0, candidates: items.length, origins: (s.independent_support_origins ?? 0) + (s.independent_contradiction_origins ?? 0) },
    evidence, rejected, comparison, trail,
    flags: [...(r.warnings || []), ...(r.limitations || [])],
    trace: r.verdict?.rule_trace || [],
    summary: {
      claim: r.original_claim,
      found: lead ? lead.exact_text.slice(0, 220) + (lead.exact_text.length > 220 ? "…" : "") : null,
      found_label: lead ? "Found in source" : null,
      difference: differences || null,
    },
  };
}
