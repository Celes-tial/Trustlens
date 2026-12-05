/* TrustLens frontend. Vanilla JS, hash router, no build step. Talks to the FastAPI backend through backend.js. */
import * as backend from "/backend.js?v=assist8";   // bump with the ?v= tags in index.html

await backend.requireSession();   // not signed in -> /auth/

// What the app calls the signed-in person: their nickname if they set one, else the first name they signed up with,
// else the start of their email address.
const displayName = (user) => {
  const m = user?.user_metadata || {};
  const nick = String(m.nickname || "").trim();
  if (nick) return nick;
  const full = String(m.full_name || m.name || m.display_name || "").trim();
  if (full) return full.split(/\s+/)[0];
  const local = ((user?.email || "").match(/^[A-Za-z]{2,}/) || [""])[0];
  return local ? local[0].toUpperCase() + local.slice(1).toLowerCase() : "";
};
let me = await (async () => {
  try { const { data } = await backend.supabase.auth.getSession(); return data?.session?.user || null; } catch { return null; }
})();
let firstName = displayName(me);

(() => {
  "use strict";

  // ---------- icons ----------
  const p = (d, extra = "") => `<svg ${extra} width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
  const I = {
    sidebar: p('<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M9.5 4.5v15"/>'),
    logout: p('<path d="M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3M10 16l-4-4 4-4M6 12h10"/>'),
    lock: p('<rect x="5" y="10.5" width="14" height="9.5" rx="2"/><path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5"/>'),
    bell: p('<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15zM10 20.5a2.2 2.2 0 0 0 4 0"/>'),
    help: p('<circle cx="12" cy="12" r="8.5"/><path d="M9.6 9.5a2.5 2.5 0 0 1 4.8 1c0 1.7-2.4 2-2.4 3.5M12 17v.5"/>'),
    bookmark: p('<path d="M7 4h10v16l-5-3.5L7 20z"/>'),
    bookmarkOn: p('<path d="M7 4h10v16l-5-3.5L7 20z" fill="currentColor"/>'),
    shield: p('<path d="M12 3 4.5 6v5.5c0 4.6 3.2 8.4 7.5 9.5 4.3-1.1 7.5-4.9 7.5-9.5V6z"/><circle cx="12" cy="11.5" r="3"/>'),
    menu: p('<path d="M4 7h16M4 12h16M4 17h16"/>'),
    camera: p('<path d="M4 8h3l1.5-2h7L17 8h3a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V9a1 1 0 0 1 1-1z"/><circle cx="12" cy="13" r="3.5"/>'),
    flip: p('<path d="M4 9a8 8 0 0 1 14-3l2 2M20 15a8 8 0 0 1-14 3l-2-2M20 4v4h-4M4 20v-4h4"/>'),
    user: p('<circle cx="12" cy="8" r="3.5"/><path d="M5 20c1.2-3.5 4-5 7-5s5.8 1.5 7 5"/>'),
    back: p('<path d="m15 5-7 7 7 7"/>'),
    image: p('<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><circle cx="9" cy="10" r="1.8"/><path d="m20 16-4.5-4.5L7 19.5"/>'),
    news: p('<rect x="4" y="4" width="16" height="16" rx="2.5"/><path d="M8 8h8M8 12h3.5v4H8zM14.5 12H16M14.5 16H16"/>'),
    link: p('<path d="M10 14a4 4 0 0 0 5.66 0l3-3a4 4 0 0 0-5.66-5.66l-1 1"/><path d="M14 10a4 4 0 0 0-5.66 0l-3 3a4 4 0 0 0 5.66 5.66l1-1"/>'),
    play: p('<path d="M9 7.5v9l7.5-4.5z" fill="currentColor"/>'),
    cloud: p('<path d="M7 18a4.5 4.5 0 0 1-.5-9A6 6 0 0 1 18 9.5a4.3 4.3 0 0 1-.5 8.5"/><path d="M12 12v8M9 15l3-3 3 3"/>', 'width="34" height="34"'),
    x: p('<path d="M6 6l12 12M18 6 6 18"/>'),
    check: p('<path d="m5 12.5 4.5 4.5L19 7.5"/>'),
    checkBold: p('<path d="m5 12.5 4.5 4.5L19 7.5"/>', 'stroke-width="3"'),
    alert: p('<path d="M12 7v6M12 16.5v.5"/>', 'stroke-width="3"'),
    minus: p('<path d="M7 12h10"/>'),
    doc: p('<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 13h6M9 17h6"/>'),
    ext: p('<path d="M14 4h6v6M20 4l-9 9M18 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4"/>', 'width="15" height="15"'),
    arrow: p('<path d="M5 12h14M13 6l6 6-6 6"/>', 'width="18" height="18"'),
    chev: p('<path d="m9 6 6 6-6 6"/>', 'width="18" height="18"'),
    home: p('<path d="M4 11 12 4l8 7v8.5a1 1 0 0 1-1 1h-4.5V15h-5v5.5H5a1 1 0 0 1-1-1z"/>', 'width="22" height="22"'),
    reports: p('<rect x="5" y="3" width="14" height="18" rx="2.5"/><path d="M9 8h6M9 12h6M9 16h3"/>', 'width="22" height="22"'),
    gear: p('<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>', 'width="22" height="22"'),
    info: p('<path d="M12 3 4.5 6v5.5c0 4.6 3.2 8.4 7.5 9.5 4.3-1.1 7.5-4.9 7.5-9.5V6z"/><path d="M12 11v4M12 8v.5"/>'),
    scale: p('<path d="M12 4v16M5 20h14M6 8h12M6 8l-3 6a3 3 0 0 0 6 0zM18 8l-3 6a3 3 0 0 0 6 0z"/>'),
    trail: p('<circle cx="6" cy="6" r="2.5"/><circle cx="18" cy="18" r="2.5"/><path d="M8.5 6H15a3 3 0 0 1 0 6H9a3 3 0 0 0 0 6h6.5"/>'),
    plus: p('<path d="M12 5v14M5 12h14"/>'),
    chat: p('<path d="M5 5h14a1.5 1.5 0 0 1 1.5 1.5v9A1.5 1.5 0 0 1 19 17H10l-4.5 3.5V17H5a1.5 1.5 0 0 1-1.5-1.5v-9A1.5 1.5 0 0 1 5 5z"/><path d="M8 10h8M8 13h5"/>', 'width="22" height="22"'),
    share: p('<circle cx="18" cy="5" r="2.5"/><circle cx="6" cy="12" r="2.5"/><circle cx="18" cy="19" r="2.5"/><path d="m8.2 10.8 7.6-4.5M8.2 13.2l7.6 4.5"/>'),
    trash: p('<path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/>'),
    reportBig: p('<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 12h6M9 16h4"/>', 'width="52" height="52" stroke-width="1.6"'),
  };
  const TONE_ICON = { success: I.checkBold, danger: I.alert, warning: I.alert, neutral: I.minus };

  // ---------- helpers ----------
  const $app = document.getElementById("app");
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const withMark = (text, hl) => {
    const t = esc(text), h = esc(hl);
    return h && t.includes(h) ? t.replace(h, `<mark>${h}</mark>`) : t;
  };
  const fmtSize = (b) => (b > 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`);
  const go = (hash) => { location.hash = hash; };
  const toast = (msg) => {
    const el = document.createElement("div");
    el.className = "toast"; el.textContent = msg;
    document.querySelector(".phone").appendChild(el);
    setTimeout(() => el.remove(), 2200);
  };
  // A small "are you sure" box inside the app. Resolves true on the confirm button, false on cancel or a tap outside.
  const confirmBox = ({ title, text, confirm = "Delete" }) => new Promise((resolve) => {
    const host = document.querySelector(".phone");
    const bg = document.createElement("div"); bg.className = "confirm-bg";
    bg.innerHTML = `<div class="confirm" role="alertdialog" aria-modal="true" aria-labelledby="cf-title">
      <h2 id="cf-title">${esc(title)}</h2><p class="lede">${esc(text)}</p>
      <button class="btn danger-solid" data-yes>${esc(confirm)}</button>
      <button class="btn secondary" data-no>Cancel</button></div>`;
    const done = (v) => { bg.remove(); document.removeEventListener("keydown", onKey); resolve(v); };
    const onKey = (e) => { if (e.key === "Escape") done(false); };
    bg.onclick = (e) => { if (e.target === bg || e.target.closest("[data-no]")) done(false); else if (e.target.closest("[data-yes]")) done(true); };
    document.addEventListener("keydown", onKey);
    host.append(bg);
    bg.querySelector("[data-no]").focus();
  });


  const TYPES = {
    image: { label: "Images", desc: "Upload a picture or take a photo to check.", icon: I.image, accept: "image/*" },
    news: { label: "News", desc: "Verify claims from news articles or reports.", icon: I.news, accept: ".pdf,.docx,.txt,.md,.html,.htm" },
    link: { label: "Link", desc: "Investigate a claim from a website or URL.", icon: I.link, accept: "" },
    video: { label: "Video", desc: "Analyze the source and content of a video.", icon: I.play, accept: "video/mp4,video/quicktime,video/webm,.mp4,.mov,.m4v,.webm" },
  };
  // A bigger pool than the screen shows: a few are picked at random and swapped now and then.
  const EXAMPLES = [
    ["news", "Livestock supply chains account for 14.5% of anthropogenic greenhouse gas emissions."],
    ["news", "Global average temperature increased by 2.5°C since 1900."],
    ["image", "Does this image show a real photo of a factory emission event from 2023?"],
    ["link", "Are the air pollution statistics on this page correct?",
      "https://www.who.int/news-room/fact-sheets/detail/ambient-(outdoor)-air-quality-and-health"],
    ["news", "Humans only use 10% of their brains."],
    ["news", "Lightning never strikes the same place twice."],
    ["news", "The Great Wall of China is visible from space with the naked eye."],
    ["news", "Cracking your knuckles causes arthritis."],
    ["news", "Goldfish have a three-second memory."],
    ["news", "The Earth is about 4.5 billion years old."],
    ["news", "Vitamin C prevents the common cold."],
    ["video", "Is this footage real, and when was it recorded?"],
    ["image", "Was this photo edited or made by AI?"],
    ["link", "Adults should do at least 150 minutes of moderate activity a week. Is that right?",
      "https://www.who.int/news-room/fact-sheets/detail/physical-activity"],
    ["link", "Does this page say adults should eat less than 5 grams of salt a day?",
      "https://www.who.int/news-room/fact-sheets/detail/healthy-diet"],
  ];
  const SHOWN = 4;
  const pick = (arr, n) => [...arr].sort(() => Math.random() - .5).slice(0, n);

  // ---------- region and headlines ----------
  const REGION_CHOICES = [["", "Worldwide"], ["US", "United States"], ["CA", "Canada"], ["MX", "México"], ["GB", "United Kingdom"],
    ["IE", "Ireland"], ["AU", "Australia"], ["IN", "India"], ["DE", "Germany"], ["FR", "France"], ["ES", "España"], ["BR", "Brasil"],
    ["GH", "Ghana"], ["NG", "Nigeria"], ["ZA", "South Africa"], ["KE", "Kenya"], ["JP", "Japan"], ["BT", "Bhutan"]];
  const TZ_REGION = { "America/Mexico_City": "MX", "America/Monterrey": "MX", "America/Tijuana": "MX", "America/Cancun": "MX", "America/Merida": "MX",
    "America/New_York": "US", "America/Chicago": "US", "America/Denver": "US", "America/Los_Angeles": "US", "America/Phoenix": "US",
    "America/Anchorage": "US", "Pacific/Honolulu": "US", "America/Toronto": "CA", "America/Vancouver": "CA", "America/Edmonton": "CA",
    "America/Halifax": "CA", "Europe/London": "GB", "Europe/Dublin": "IE", "Europe/Berlin": "DE", "Europe/Paris": "FR", "Europe/Madrid": "ES",
    "America/Sao_Paulo": "BR", "Asia/Kolkata": "IN", "Asia/Calcutta": "IN", "Africa/Accra": "GH", "Africa/Lagos": "NG",
    "Africa/Johannesburg": "ZA", "Africa/Nairobi": "KE", "Asia/Tokyo": "JP", "Asia/Thimphu": "BT" };
  const savedRegion = () => { try { return localStorage.getItem("trustlens.region"); } catch { return null; } };
  const saveRegion = (r) => { try { localStorage.setItem("trustlens.region", r); } catch { /* private mode: just not remembered */ } };
  // Where the reader is, without asking a location service: a choice they made, else their time zone, else their language setting.
  function detectRegion() {
    const saved = savedRegion(); if (saved !== null) return saved;
    let tz = ""; try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch { /* old browser */ }
    if (TZ_REGION[tz]) return TZ_REGION[tz];
    if (tz.startsWith("Australia/")) return "AU";
    for (const l of navigator.languages || [navigator.language || ""]) {
      const m = /^[a-z]{2,3}[-_]([A-Za-z]{2})$/.exec(l); if (m) return m[1].toUpperCase();
    }
    return "";
  }
  const regionName = (code) => {
    const known = REGION_CHOICES.find(([c]) => c === code); if (known) return known[1];
    try { return new Intl.DisplayNames(["en"], { type: "region" }).of(code) || code; } catch { return code; }
  };
  const ago = (secs) => {
    if (!secs) return "";
    const mins = Math.round((Date.now() / 1000 - secs) / 60);
    if (mins < 1) return "just now"; if (mins < 60) return `${mins} min ago`;
    if (mins < 1440) return `${Math.round(mins / 60)} h ago`; return `${Math.round(mins / 1440)} d ago`;
  };
  const safeImage = (u) => { try { const x = new URL(u); return x.protocol === "https:" ? x.href : ""; } catch { return ""; } };
  const safeUrl = (u) => { try { const x = new URL(u); return /^https?:$/.test(x.protocol) ? x.href : ""; } catch { return ""; } };

  // Greeting lines. {name} is the signed-in person's first name; each line has a version without it.
  const GREETINGS = [
    ["Hey {name}, not sure about something? Ask away!", "Aren't sure about something? Ask away!"],
    ["Hi {name}! Got a claim that sounds a bit fishy?", "Got a claim that sounds a bit fishy?"],
    ["{name}, what are we fact-checking today?", "What are we fact-checking today?"],
    ["Spotted something suspicious, {name}? Let's dig in.", "Spotted something suspicious? Let's dig in."],
    ["Welcome back, {name}! Ready to separate fact from fiction?", "Ready to separate fact from fiction?"],
    ["Heard it somewhere, {name}? Let's find out if it's true.", "Heard it somewhere? Let's find out if it's true."],
    ["Hello, {name}! Drop in anything you'd like checked.", "Hello! Drop in anything you'd like checked."],
    ["Curious, {name}? Let's go find the evidence.", "Curious? Let's go find the evidence."],
    ["That screenshot looks wild, {name}. Is it true?", "That screenshot looks wild. Is it true?"],
    ["Too good to be true, {name}? Let's check it.", "Too good to be true? Let's check it."],
  ];
  const LEDES = [
    "Choose what you want to check and TrustLens will look for the evidence.",
    "Pick a type below, add your question, and we'll compare it with real sources.",
    "An image, an article, a link or a video: tap one to get started.",
    "Tap a type to begin, or try one of the examples below.",
  ];
  const MAX_FILE = 50 * 1024 * 1024;

  // draft investigation, kept across Home -> Upload
  const draft = { type: "image", question: "", url: "", file: null };
  const cache = {};       // id -> investigation
  let pollTimer = null;
  let homeTimer = null;   // rotates the home greeting
  let sliderTimer = null; // advances the news slider
  let camStop = null;     // closes the camera if the person leaves the page
  let layoutSlider = null; // re-places the slider after the window changes size

  // ---------- chrome ----------
  const topbar = ({ back, brand = true } = {}) => `
    <header class="topbar">
      ${back ? `<button class="icon-btn" data-back="${esc(back)}" aria-label="Back">${I.back}</button>`
             : `<button class="icon-btn" data-menu aria-label="Menu">${I.menu}</button>`}
      <div class="brand">${brand ? I.shield : ""}TrustLens</div>
      <button class="icon-btn avatar" aria-label="Account" data-go="#/account/profile">${I.user}</button>
    </header>`;
  const tabbar = (on) => `
    <nav class="tabbar">
      ${[["home", "#/", I.home, "Home"], ["reports", "#/reports", I.reports, "Reports"], ["assistant", "#/assistant", I.chat, "Assistant"], ["settings", "#/settings", I.gear, "Settings"]]
        .map(([k, h, ic, l]) => `<button class="tab ${on === k ? "on" : ""}" data-go="${h}">${ic}${l}</button>`).join("")}
    </nav>`;
  const render = (html) => { clearInterval(homeTimer); clearInterval(sliderTimer); if (camStop) camStop(); $app.innerHTML = html; $app.querySelector(".scroll")?.scrollTo(0, 0); };

  // ---------- 1. Home ----------
  function home() {
    const line = () => { const [named, plain] = pick(GREETINGS, 1)[0]; return esc(firstName ? named.replace("{name}", firstName) : plain); };
    let region = detectRegion();
    let pool = [];      // headlines fetched for this region
    let at = 0;         // which slide is showing

    // The picture slides sideways; the headline and the teaser stay where they are and float up with each new story.
    const copyOf = (n) => {
      const lang = n.lang && n.lang !== "en" ? ` · ${esc(n.lang.toUpperCase())}` : "";
      const href = esc(safeUrl(n.url));
      return {
        href: safeUrl(n.url),
        title: `<h3 class="ns-title">${esc(n.title)}</h3>`,
        panel: `<p class="ns-kicker">${region ? `Latest · ${esc(regionName(region))}` : "Latest · Worldwide"}</p>
          <p class="ns-meta"><b>${esc(n.source)}${lang}</b>${n.published ? ` · ${esc(ago(n.published))}` : ""}</p>
          ${n.summary ? `<p class="ns-summary">${esc(n.summary)}</p>` : ""}
          <a class="ns-more" href="${href}" target="_blank" rel="noopener noreferrer">Read more <span aria-hidden="true">↗</span></a>`,
      };
    };
    const picture = (n, i) => {
      const img = safeImage(n.image);
      return `<div class="ns-img">${img ? `<img class="ns-bg" src="${esc(img)}" alt="" ${i === 0 ? "" : 'loading="lazy"'} decoding="async" referrerpolicy="no-referrer" draggable="false">` : ""}</div>`;
    };
    const slider = (rows) => { const first = copyOf(rows[0]); return `<div class="news-slider" id="slider" tabindex="0" role="region" aria-roledescription="carousel" aria-label="Latest news">
      <div class="ns-stage">
        <div class="ns-media">
          <div class="ns-images"><div class="ns-track" id="ns-track">${rows.map(picture).join("")}</div></div>
          <span class="ns-shade"></span>
          <a class="ns-link" id="ns-link" href="${esc(first.href)}" target="_blank" rel="noopener noreferrer" aria-label="Open story: ${esc(rows[0].title)}"><span class="ns-titlebox float" id="ns-titlebox">${first.title}</span></a>
        </div>
        <div class="ns-panel"><div class="ns-copy float" id="ns-copy" aria-live="off">${first.panel}</div></div>
      </div>
      <button class="ns-arrow prev" data-ns="-1" aria-label="Previous story">${I.back}</button>
      <button class="ns-arrow next" data-ns="1" aria-label="Next story">${I.chev}</button>
      ${rows.length > 1 ? `<div class="ns-dots" id="ns-dots" role="group" aria-label="Choose a story"><div class="ns-dots-win"><div class="ns-dots-track" id="ns-dots-track">
        ${rows.map((_, i) => `<button class="ns-dot" data-dot="${i}" aria-label="Story ${i + 1} of ${rows.length}"></button>`).join("")}
      </div></div></div>` : ""}</div>`; };
    const exampleChip = ([k, q, u]) => `<button class="chip" data-example="${EXAMPLES.findIndex((e) => e[1] === q)}"><b class="chip-type">${TYPES[k].label}</b>“${esc(q)}”${u ? `<span class="chip-url">${esc(new URL(u).hostname)}</span>` : ""}</button>`;
    const regionOptions = () => {
      const list = REGION_CHOICES.some(([c]) => c === region) ? REGION_CHOICES : [[region, regionName(region)], ...REGION_CHOICES];
      return list.map(([c, n]) => `<option value="${esc(c)}"${c === region ? " selected" : ""}>${esc(n)}</option>`).join("");
    };

    render(`${topbar()}
      <div class="scroll"><section class="screen">
        <div class="swap" id="hello">
          <h1 id="hello-title">${line()}</h1>
          <p class="lede" id="hello-lede">${pick(LEDES, 1)[0]}</p>
        </div>
        <div class="type-grid" role="group" aria-label="Content type">
          ${Object.entries(TYPES).map(([k, t]) => `
            <button class="type-card" data-type="${k}">
              <div class="type-icon">${t.icon}</div><strong>${t.label}</strong><span>${t.desc}</span>
            </button>`).join("")}
        </div>
        <div class="examples">
          <div class="news-head"><h3 id="news-title">Latest news</h3>
            <label class="region-pick"><span class="sr">Region</span><select id="region" aria-label="News region">${regionOptions()}</select></label></div>
          <div class="chips" id="chips"><p class="muted small news-note">Loading headlines…</p></div>
        </div>
      </section></div>
      `);
    // tapping a type opens the upload page straight away
    $app.querySelectorAll("[data-type]").forEach((b) => b.onclick = () => {
      draft.type = b.dataset.type;
      go("#/upload");
    });
    const chipsEl = () => $app.querySelector("#chips");
    const bindExamples = () => $app.querySelectorAll("[data-example]").forEach((b) => b.onclick = () => {
      const [k, q, u = ""] = EXAMPLES[+b.dataset.example];
      Object.assign(draft, { type: k, question: q, url: u, file: null });
      go("#/upload");
    });
    // Five dots are visible at a time: the story being viewed in the middle with a dot either side, then a small dot at each edge.
    // The strip slides so the viewed dot stays in the middle; dots further out shrink away and new small ones grow in.
    const dots = () => {
      const track = $app.querySelector("#ns-dots-track"); if (!track) return;
      track.style.transform = `translateX(${(2 - at) * 16}px)`;
      track.querySelectorAll(".ns-dot").forEach((d, i) => {
        const gap = Math.abs(i - at);
        d.dataset.d = gap > 2 ? "x" : String(gap);
        d.tabIndex = gap > 2 ? -1 : 0;
        if (i === at) d.setAttribute("aria-current", "true"); else d.removeAttribute("aria-current");
      });
    };
    let floatTimer = 0;
    const showWords = () => {
      const n = pool[at]; if (!n) return;
      const c = copyOf(n), link = $app.querySelector("#ns-link"), tb = $app.querySelector("#ns-titlebox"), cp = $app.querySelector("#ns-copy");
      if (!link || !tb || !cp) return;
      link.href = c.href; link.setAttribute("aria-label", `Open story: ${n.title}`);
      tb.innerHTML = c.title; cp.innerHTML = c.panel;
      // start just below, with no transition, then let go: the words rise slowly into place
      [tb, cp].forEach((el) => { el.classList.remove("leaving"); el.classList.add("pre"); });
      void cp.offsetWidth;
      [tb, cp].forEach((el) => el.classList.remove("pre"));
    };
    // The track moves by whole pixels so pictures are never drawn half-way between two pixels (that is what makes them look soft).
    const place = () => {
      const track = $app.querySelector("#ns-track"), media = $app.querySelector(".ns-media"); if (!track || !media) return;
      const w = media.clientWidth;
      track.style.setProperty("--sw", `${w}px`);   // every slide is a whole number of pixels wide
      track.style.transform = `translate3d(${-at * w}px, 0, 0)`;
    };
    // A picture narrower than the space it fills would be stretched and look blurry, so it is hidden and the gradient shows instead.
    const sharpen = () => {
      const media = $app.querySelector(".ns-media"); if (!media) return;
      const need = media.clientWidth * 0.9;
      $app.querySelectorAll(".ns-bg").forEach((im) => im.classList.toggle("soft", im.naturalWidth > 0 && im.naturalWidth < need));
    };
    const go1 = (to) => {
      const track = $app.querySelector("#ns-track"); if (!track) return;
      const total = pool.length, prev = at; at = (to + total) % total;
      place();   // only the picture slides
      dots();
      if (at === prev) return;
      const tb = $app.querySelector("#ns-titlebox"), cp = $app.querySelector("#ns-copy");
      clearTimeout(floatTimer);
      if (matchMedia("(prefers-reduced-motion: reduce)").matches) return showWords();
      [tb, cp].forEach((el) => el && el.classList.add("leaving"));   // the old words fade away quickly
      floatTimer = setTimeout(showWords, 520);
    };
    const paint = () => {
      const el = chipsEl(); if (!el) return;
      pool = pool.filter((n) => safeUrl(n.url));
      if (pool.length) {
        at = 0; el.innerHTML = slider(pool);
        const strip = el.querySelector("#ns-dots-track");
        if (strip) { strip.style.transition = "none"; dots(); void strip.offsetWidth; strip.style.transition = ""; }
        // a picture that will not load (blocked or removed) simply disappears; the slide keeps its headline
        el.querySelectorAll(".ns-bg").forEach((im) => { im.addEventListener("error", () => im.remove()); im.addEventListener("load", sharpen); });
        layoutSlider = () => {
          const t = $app.querySelector("#ns-track"); if (!t) return;
          t.style.transition = "none"; place(); sharpen(); void t.offsetWidth; t.style.transition = "";
        };
        layoutSlider();
        const box = el.querySelector("#slider"), viewport = el.querySelector(".ns-media");
        let paused = false, restart = 0;
        const hold = () => { paused = true; }, release = () => { paused = false; };
        box.addEventListener("pointerenter", hold); box.addEventListener("pointerleave", release);
        box.addEventListener("focusin", hold); box.addEventListener("focusout", release);
        box.querySelectorAll("[data-ns]").forEach((b) => b.onclick = () => { go1(at + +b.dataset.ns); restart = Date.now(); });
        box.querySelectorAll("[data-dot]").forEach((d) => d.onclick = () => { go1(+d.dataset.dot); restart = Date.now(); });
        box.addEventListener("keydown", (e) => {
          if (e.key === "ArrowRight") { go1(at + 1); restart = Date.now(); } else if (e.key === "ArrowLeft") { go1(at - 1); restart = Date.now(); }
        });
        // swipe or drag sideways to change story; a tap still opens the article
        let x0 = null, moved = false;
        viewport.addEventListener("pointerdown", (e) => { x0 = e.clientX; moved = false; });
        viewport.addEventListener("pointermove", (e) => { if (x0 !== null && Math.abs(e.clientX - x0) > 8) moved = true; });
        viewport.addEventListener("pointerup", (e) => {
          if (x0 === null) return;
          const dx = e.clientX - x0; x0 = null;
          if (Math.abs(dx) > 45) { go1(at + (dx < 0 ? 1 : -1)); restart = Date.now(); }
        });
        viewport.addEventListener("pointercancel", () => { x0 = null; });
        viewport.addEventListener("click", (e) => { if (moved) { e.preventDefault(); moved = false; } }, true);
        // slides advance by themselves, unless the pointer or focus is on the slider, the tab is hidden, or motion is reduced
        clearInterval(sliderTimer);
        const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
        if (!calm && pool.length > 1) sliderTimer = setInterval(() => {
          if (!$app.querySelector("#slider")) return clearInterval(sliderTimer);
          if (paused || document.hidden || Date.now() - restart < 12000) return;
          go1(at + 1);
        }, 8500);
        return;
      }
      // no headlines (offline, or every feed failed): fall back to a few things worth checking
      $app.querySelector("#news-title").textContent = "Need an example?";
      el.innerHTML = pick(EXAMPLES, SHOWN).map(exampleChip).join(""); bindExamples();
    };
    const load = async () => {
      $app.querySelector("#news-title").textContent = region ? `Latest news · ${regionName(region)}` : "Latest news · Worldwide";
      try { pool = await backend.news(region); } catch { pool = []; }
      paint();
    };
    $app.querySelector("#region").onchange = (e) => { region = e.target.value; saveRegion(region); load(); };
    load();

    // every so often the greeting changes (not while the pointer is on it, or the tab is hidden)
    const fadeSwap = (el, apply) => { el.classList.add("out"); setTimeout(() => { apply(); el.classList.remove("out"); }, 260); };
    homeTimer = setInterval(() => {
      const hello = $app.querySelector("#hello");
      if (!hello) return clearInterval(homeTimer);
      if (document.hidden || hello.matches(":hover")) return;
      fadeSwap(hello, () => {
        hello.querySelector("#hello-title").innerHTML = line();
        hello.querySelector("#hello-lede").textContent = pick(LEDES, 1)[0];
      });
    }, 12000);
  }

  // ---------- 2. Upload & Ask ----------
  const HINTS = {
    image: "Supports: JPG, PNG, WEBP", news: "Supports: PDF, DOCX, TXT, HTML",
    video: "Supports: MP4, MOV, WEBM", link: "",
  };
  const PLACEHOLDER = {
    image: "e.g. Is this photo real or AI-generated?",
    news: "e.g. Is this article accurate? — or paste a statement with a figure to check",
    link: "e.g. Are the statistics on this page correct?",
    video: "e.g. Is this footage real, and when was it recorded?",
  };
  // ---------- camera ----------
  // A live camera sheet: preview, shutter, switch camera. The photo goes to the same place as a chosen file.
  function openCamera({ onPhoto, onFallback, onError }) {
    if (!navigator.mediaDevices?.getUserMedia || !window.isSecureContext) return onFallback();   // no live camera here: use the file picker's camera
    const host = document.querySelector(".phone");
    let stream = null, facing = "environment", closed = false;
    const sheet = document.createElement("div"); sheet.className = "cam"; sheet.setAttribute("role", "dialog"); sheet.setAttribute("aria-modal", "true"); sheet.setAttribute("aria-label", "Take a photo");
    sheet.innerHTML = `<video class="cam-video" autoplay playsinline muted></video>
      <button class="cam-btn cam-close" aria-label="Close camera">${I.x}</button>
      <button class="cam-btn cam-flip" aria-label="Switch camera" hidden>${I.flip}</button>
      <p class="cam-note" id="cam-note">Starting the camera…</p>
      <button class="cam-shutter" aria-label="Take photo" disabled></button>`;
    host.append(sheet);
    const video = sheet.querySelector("video"), shutter = sheet.querySelector(".cam-shutter"), note = sheet.querySelector("#cam-note");
    const stop = () => { stream?.getTracks().forEach((t) => t.stop()); stream = null; };
    const close = () => { if (closed) return; closed = true; stop(); sheet.remove(); document.removeEventListener("keydown", onKey); if (camStop === close) camStop = null; };
    const onKey = (e) => { if (e.key === "Escape") close(); };
    document.addEventListener("keydown", onKey); camStop = close;
    const start = async () => {
      stop(); note.hidden = false; note.textContent = "Starting the camera…"; shutter.disabled = true;
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: false, video: { facingMode: { ideal: facing }, width: { ideal: 1920 }, height: { ideal: 1080 } } });
        if (closed) return stop();
        video.srcObject = stream; await video.play().catch(() => {});
        video.classList.toggle("mirror", stream.getVideoTracks()[0]?.getSettings?.().facingMode === "user");
        note.hidden = true; shutter.disabled = false;
        const cams = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput");
        sheet.querySelector(".cam-flip").hidden = cams.length < 2;
      } catch (e) {
        close();
        if (e?.name === "NotAllowedError" || e?.name === "SecurityError") onError("Camera access is blocked. Allow it in your browser's address bar, or choose a file instead.");
        else if (e?.name === "NotFoundError" || e?.name === "OverconstrainedError") onFallback();
        else onError("The camera could not start. You can choose a file instead.");
      }
    };
    sheet.querySelector(".cam-close").onclick = close;
    sheet.querySelector(".cam-flip").onclick = () => { facing = facing === "user" ? "environment" : "user"; start(); };
    shutter.onclick = () => {
      if (!video.videoWidth) return;
      const canvas = document.createElement("canvas"); canvas.width = video.videoWidth; canvas.height = video.videoHeight;
      canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);   // the saved photo is never mirrored
      canvas.toBlob((blob) => {
        if (!blob) return onError("Could not save that photo. Try again.");
        const d = new Date(), pad = (n) => String(n).padStart(2, "0");
        close();
        onPhoto(new File([blob], `photo-${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}-${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}.jpg`, { type: "image/jpeg" }));
      }, "image/jpeg", 0.92);
    };
    start();
  }

  // ---------- crop ----------
  // After a photo is taken or chosen: drag and resize a rectangle, then send only that area (or the whole photo).
  // The box is kept in fractions of the image (0..1), so it does not depend on the screen size.
  function openCrop(file, { onDone }) {
    const src = URL.createObjectURL(file);
    const host = document.querySelector(".phone");
    let box = { x: 0.1, y: 0.1, w: 0.8, h: 0.8 }, closed = false;
    const MIN = 0.06;
    const sheet = document.createElement("div"); sheet.className = "crop"; sheet.setAttribute("role", "dialog"); sheet.setAttribute("aria-modal", "true"); sheet.setAttribute("aria-label", "Crop the photo");
    sheet.innerHTML = `<div class="crop-top">
        <button class="cam-btn crop-close" aria-label="Cancel">${I.x}</button>
        <p class="crop-title">Drag the box over the part to check</p></div>
      <div class="crop-area"><div class="crop-stage">
        <img class="crop-img" alt="Photo to crop" draggable="false">
        <div class="crop-box" tabindex="0" role="group" aria-label="Crop area. Arrow keys move it, Shift and arrow keys resize it.">
          ${["nw", "ne", "sw", "se"].map((h) => `<span class="crop-h crop-${h}" data-h="${h}"></span>`).join("")}
        </div></div></div>
      <div class="crop-actions">
        <button type="button" class="btn secondary" id="crop-whole">Use whole photo</button>
        <button type="button" class="btn" id="crop-use" disabled>Use this area</button></div>`;
    host.append(sheet);
    const img = sheet.querySelector(".crop-img"), stage = sheet.querySelector(".crop-stage"), el = sheet.querySelector(".crop-box"), use = sheet.querySelector("#crop-use");
    const close = () => { if (closed) return; closed = true; URL.revokeObjectURL(src); sheet.remove(); document.removeEventListener("keydown", onKey); if (camStop === close) camStop = null; };
    const finish = (f) => { close(); onDone(f); };
    const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
    const draw = () => Object.assign(el.style, { left: `${box.x * 100}%`, top: `${box.y * 100}%`, width: `${box.w * 100}%`, height: `${box.h * 100}%` });
    // mode "move" shifts the box; a corner ("nw", "se", ...) moves only that corner's two edges
    const apply = (start, dx, dy, mode) => {
      if (mode === "move") return { ...start, x: clamp(start.x + dx, 0, 1 - start.w), y: clamp(start.y + dy, 0, 1 - start.h) };
      let l = start.x, t = start.y, r = start.x + start.w, b = start.y + start.h;
      if (mode.includes("w")) l = clamp(l + dx, 0, r - MIN);
      if (mode.includes("e")) r = clamp(r + dx, l + MIN, 1);
      if (mode.includes("n")) t = clamp(t + dy, 0, b - MIN);
      if (mode.includes("s")) b = clamp(b + dy, t + MIN, 1);
      return { x: l, y: t, w: r - l, h: b - t };
    };
    el.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      const mode = e.target.dataset.h || "move", start = { ...box }, sx = e.clientX, sy = e.clientY, rect = stage.getBoundingClientRect();
      el.setPointerCapture(e.pointerId); el.classList.add("dragging");
      const move = (ev) => { box = apply(start, (ev.clientX - sx) / rect.width, (ev.clientY - sy) / rect.height, mode); draw(); };
      const up = () => { el.classList.remove("dragging"); el.removeEventListener("pointermove", move); el.removeEventListener("pointerup", up); el.removeEventListener("pointercancel", up); };
      el.addEventListener("pointermove", move); el.addEventListener("pointerup", up); el.addEventListener("pointercancel", up);
    });
    el.addEventListener("keydown", (e) => {
      const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
      if (!d) return;
      e.preventDefault();
      box = apply(box, d[0] * 0.02, d[1] * 0.02, e.shiftKey ? "se" : "move"); draw();
    });
    const onKey = (e) => { if (e.key === "Escape") close(); else if (e.key === "Enter" && document.activeElement === el && !use.disabled) use.click(); };
    document.addEventListener("keydown", onKey); camStop = close;
    sheet.querySelector(".crop-close").onclick = close;
    sheet.querySelector("#crop-whole").onclick = () => finish(file);
    use.onclick = () => {
      const W = img.naturalWidth, H = img.naturalHeight;
      const sx = Math.round(box.x * W), sy = Math.round(box.y * H), sw = Math.max(1, Math.round(box.w * W)), sh = Math.max(1, Math.round(box.h * H));
      const canvas = document.createElement("canvas"); canvas.width = sw; canvas.height = sh;
      canvas.getContext("2d").drawImage(img, sx, sy, sw, sh, 0, 0, sw, sh);
      const png = file.type === "image/png", type = png ? "image/png" : "image/jpeg";
      canvas.toBlob((blob) => {
        if (!blob) return finish(file);   // could not encode: keep the whole photo rather than lose it
        const base = file.name.replace(/\.[^.]+$/, "") || "photo";
        finish(new File([blob], `${base}-crop.${png ? "png" : "jpg"}`, { type }));
      }, type, 0.92);
    };
    img.onload = () => { use.disabled = false; draw(); el.focus({ preventScroll: true }); };
    img.onerror = () => finish(file);   // a format this browser cannot show (e.g. HEIC): send it as it is
    img.src = src;
  }

  function upload() {
    const t = TYPES[draft.type];
    const kind = draft.type, isLink = kind === "link", canLink = kind !== "image";
    const urlInput = (ph) => `<input class="input" id="url" type="url" inputmode="url" placeholder="${ph}" value="${esc(draft.url)}">`;
    render(`${topbar({ back: "#/" })}
      <div class="scroll"><section class="screen">
        <h2>Upload your content</h2>
        <p class="lede">${isLink ? "Paste a link to the page you want to investigate." : canLink ? "Add a file or paste a link." : "Add an image file, or take a photo."} Then type your question or statement below.</p>
        ${isLink ? urlInput("https://example.com/article") : `
          <label class="dropzone" id="drop">
            ${I.cloud}<div>Drag &amp; drop files here</div><span class="or">or</span>
            <span class="link-btn">Choose file</span>
            <span class="hint">${HINTS[kind]} · max 50 MB</span>
            <input type="file" id="file" accept="${t.accept}" hidden>
          </label>
          ${kind === "image" ? `<button type="button" class="btn secondary camera-btn" id="take-photo">${I.camera}Take a photo</button>
          <input type="file" id="photo-fallback" accept="image/*" capture="environment" hidden>` : ""}
          <div id="filecard"></div>
          ${canLink ? `<div class="or-row"><span>or paste a link</span></div>${urlInput(kind === "video" ? "YouTube, Vimeo or TikTok link" : "https://news-site.com/article")}` : ""}`}
        <label class="field-label" for="q">Your question or statement</label>
        <div class="textarea-wrap">
          <textarea id="q" maxlength="500" placeholder="${PLACEHOLDER[kind]}">${esc(draft.question)}</textarea>
          <div class="counter"><span id="count">${draft.question.length}</span>/500</div>
        </div>
        ${(draft.file || draft.url.trim()) && !isLink ? `<p class="page-ref" style="margin:8px 0 0">With a file or link, TrustLens finds the claims in the content itself. Your question is not used to pick them.</p>` : ""}
        <div class="error-text" id="err" role="alert"></div>
      </section></div>
      <div class="footer"><button class="btn" id="start">Start Investigation ${I.arrow}</button></div>`);

    const q = $app.querySelector("#q"), start = $app.querySelector("#start"), err = $app.querySelector("#err");
    const url = $app.querySelector("#url");
    const sync = () => { start.disabled = !q.value.trim() || (isLink && !draft.url.trim()); };
    q.oninput = () => { draft.question = q.value; $app.querySelector("#count").textContent = q.value.length; sync(); };
    if (url) url.oninput = () => { draft.url = url.value; sync(); };
    sync();

    if (!isLink) {
      const drop = $app.querySelector("#drop"), input = $app.querySelector("#file");
      const showFile = () => {
        const f = draft.file, card = $app.querySelector("#filecard");
        if (!f) { card.innerHTML = ""; return; }
        const img = f.mime.startsWith("image/"), vid = f.mime.startsWith("video/");
        card.innerHTML = `<div class="file-card">
          <div class="file-thumb" style="${img ? `background-image:url('${f.data}')` : ""}">${img ? "" : vid ? I.play : I.doc}</div>
          <div class="file-meta"><div>${esc(f.name)}</div><div class="muted small">${fmtSize(f.size)}</div></div>
          <button class="icon-btn" id="rm" aria-label="Remove file">${I.x}</button></div>`;
        card.querySelector("#rm").onclick = () => { draft.file = null; showFile(); };
      };
      const keep = (file) => {
        err.textContent = "";
        if (!file) return;
        if (file.size > MAX_FILE) { err.textContent = "That file is larger than 50 MB."; return; }
        const r = new FileReader();
        r.onload = () => { draft.file = { name: file.name, size: file.size, mime: file.type, data: r.result, blob: file }; showFile(); };
        r.readAsDataURL(file);
      };
      // photos (taken or chosen) go through the crop sheet first
      const take = (file) => {
        err.textContent = "";
        if (!file) return;
        if (file.size > MAX_FILE) { err.textContent = "That file is larger than 50 MB."; return; }
        if (kind === "image" && file.type.startsWith("image/")) openCrop(file, { onDone: keep });
        else keep(file);
      };
      // clear the picker so choosing the same file again (after cancelling the crop) still fires
      input.onchange = () => { take(input.files[0]); input.value = ""; };
      const shot = $app.querySelector("#take-photo");
      if (shot) {
        // phones without a usable live camera fall back to the phone's own camera app
        const fallback = $app.querySelector("#photo-fallback");
        fallback.onchange = () => { take(fallback.files[0]); fallback.value = ""; };
        shot.onclick = () => openCamera({
          onPhoto: take, onFallback: () => fallback.click(), onError: (m) => { err.textContent = m; },
        });
      }
      ["dragenter", "dragover"].forEach((e) => drop.addEventListener(e, (ev) => { ev.preventDefault(); drop.classList.add("drag"); }));
      ["dragleave", "drop"].forEach((e) => drop.addEventListener(e, (ev) => { ev.preventDefault(); drop.classList.remove("drag"); }));
      drop.addEventListener("drop", (ev) => take(ev.dataTransfer.files[0]));
      showFile();
    }

    start.onclick = async () => {
      start.disabled = true; err.textContent = "";
      try {
        const id = await backend.submit(draft);
        Object.assign(draft, { question: "", url: "", file: null });
        go(`#/progress/${id}`);
      } catch (e) { err.textContent = e.message; start.disabled = false; }
    };
  }

  // ---------- 3. Investigation progress ----------
  function progress(id) {
    render(`${topbar({ back: "#/", brand: false })}
      <div class="scroll"><section class="screen">
        <h2>Investigating your content</h2>
        <p class="lede">This may take a few moments. We'll keep you updated on the progress.</p>
        <ol class="steps" id="steps"></ol>
        <div class="error-text" id="err" role="alert"></div>
      </section></div>
      <div class="footer"><div class="note">${I.info}The local language model runs on your computer, so this can take a few minutes.</div></div>`);
    const tick = async () => {
      try {
        const inv = await backend.getInvestigation(id);
        cache[id] = inv;
        const list = $app.querySelector("#steps");
        if (!list) return;
        list.innerHTML = inv.steps.map((s) => `
          <li class="step ${s.state}"><div class="dot">${s.state === "done" ? I.check : ""}</div>
          <div><strong>${esc(s.title)}</strong><span>${esc(s.detail)}…</span></div></li>`).join("");
        if (inv.status === "done") return setTimeout(() => go(`#/report/${id}`), 500);
        if (inv.status === "error") return ($app.querySelector("#err").textContent = `Investigation failed: ${inv.error}`);
        pollTimer = setTimeout(tick, 1500);
      } catch (e) { $app.querySelector("#err").textContent = e.message; }
    };
    tick();
  }

  async function load(id) {
    if (cache[id]?.status === "done") return cache[id];
    const inv = await backend.getInvestigation(id);
    cache[id] = inv;
    if (inv.status === "error") throw new Error(`This investigation failed: ${inv.error}`);
    if (inv.status !== "done") { go(`#/progress/${id}`); return null; }
    return inv;
  }

  // "Insufficient evidence" is not "false": say plainly that the claim is unconfirmed either way.
  const CAUTION = "Don't rely on this yet. We could not confirm or disprove this claim.";
  const caution = (r) => r.verdict === "INSUFFICIENT_EVIDENCE" ? CAUTION : "";
  const banner = (r, big = false) => `
    <div class="banner tone-${r.tone} ${big ? "big" : ""}">
      <div class="b-icon">${TONE_ICON[r.tone]}</div>
      <div><strong>${esc(r.label)}</strong>${caution(r) ? `<p class="caution">${esc(caution(r))}</p>` : ""}<p>${esc(big ? shortExplain(r) : r.explanation)}</p></div>
    </div>`;
  const shortExplain = (r) => r.tone === "danger" ? "The claim does not match the evidence from the recovered source."
    : r.tone === "success" ? "The claim matches the evidence from the recovered source." : r.explanation;
  const matchIcon = (m) => m === true ? `<span class="ok">${I.checkBold}</span>` : m === false ? `<span class="bad">${I.x}</span>` : `<span class="dash">${I.minus}</span>`;

  const KIND = { ai: ["bad", I.alert], camera: ["ok", I.check], edit: ["dash", I.doc], info: ["dash", I.info] };
  const CONTENT_META = {
    image: [I.image, "Image Provenance", "TrustLens reads what the file records about its origin. It does not judge pixels, so a missing marker never proves an image is authentic."],
    video: [I.play, "Video Details", "Metadata shows how a file was made or uploaded. It can't prove footage is authentic, and platforms strip it on upload."],
    document: [I.news, "Document", ""],
    webpage: [I.link, "Web Page", "These signals describe the page, not whether its claims are true. Its statements are checked separately."],
  };
  const media = (c, big = false) => {
    const cls = `preview${big ? " big" : ""}`;
    if (c.preview && c.preview_kind === "video") return `<video class="${cls}" src="${esc(c.preview)}" controls preload="metadata"></video>`;
    const src = c.preview || c.thumbnail;
    return src ? `<img class="${cls}" src="${esc(src)}" alt="" referrerpolicy="no-referrer" onerror="this.remove()">` : "";
  };
  const contentCard = (c) => {
    const [ic, title] = CONTENT_META[c.kind] || CONTENT_META.document;
    return `<div class="card">
      <div class="card-title">${ic}${title}</div>
      ${c.title ? `<p class="content-title">${safeUrl(c.url) ? `<a href="${esc(safeUrl(c.url))}" target="_blank" rel="noopener noreferrer">${esc(c.title)}</a>` : esc(c.title)}</p>` : ""}
      ${c.subtitle ? `<p class="page-ref" style="margin:0 0 12px">${esc(c.subtitle)}</p>` : ""}
      ${c.fields.length ? `<dl class="kv">${c.fields.map((f) => `<dt>${esc(f.label)}</dt><dd class="wrap">${esc(f.value)}</dd>`).join("")}</dl>` : ""}
      ${c.signals.length ? `<ul class="checks" style="margin-top:12px">${c.signals.map((x) => `<li><span class="${(KIND[x.kind] || KIND.info)[0]}">${(KIND[x.kind] || KIND.info)[1]}</span>${esc(x.text)}</li>`).join("")}</ul>` : ""}
      ${c.note ? `<p class="flag" style="display:block;line-height:1.5">${esc(c.note)}</p>` : ""}
    </div>`;
  };
  const checksCard = (c) => !c.checked || !c.checked.length ? "" : `
    <div class="card">
      <div class="card-title">What we checked</div>
      <ul class="checks">${c.checked.map((x) => `<li>${x.found ? `<span class="ok">${I.check}</span>` : `<span class="dash">${I.minus}</span>`}${esc(x.label)}<span style="flex:1"></span><span class="small ${x.found ? "ok" : "muted"}">${x.found ? "found" : "not present"}</span></li>`).join("")}</ul>
      ${CONTENT_META[c.kind]?.[2] ? `<p class="page-ref" style="margin:10px 0 0">${CONTENT_META[c.kind][2]}</p>` : ""}
    </div>`;
  const statementsCard = (r) => !r.statements ? "" : `
    <div class="card">
      <div class="card-title">${I.news}Statements checked (${r.statements.length})</div>
      <ul class="stmts">${r.statements.map((st) => `<li><span class="pill tone-${st.tone}">${esc(st.label)}</span>
        <p>“${esc(st.text)}”</p>${st.source ? `<span class="page-ref">Compared with ${esc(st.source)}</span>` : `<span class="page-ref">No primary source in the library</span>`}</li>`).join("")}</ul>
      ${r.statements_more ? `<p class="page-ref" style="margin:8px 0 0">+ ${r.statements_more} more statements with figures, not shown</p>` : ""}
    </div>`;
  const excerptCard = (c) => !c.excerpt || c.kind === "image" ? "" : `
    <div class="card"><div class="card-title">${I.doc}Extracted text</div><p class="quote small excerpt">${esc(c.excerpt)}…</p></div>`;

  // ---------- 4 & 6. Final report ----------
  async function report(id) {
    const inv = await load(id); if (!inv) return;
    const r = inv.report, e = r.evidence, s = r.stats, c = r.content;
    const imageOnly = c && !r.statements && r.interpretation[0].value === "—";
    const pic = c ? media(c, true) : "";
    const srcs = r.sources && r.sources.length ? r.sources : e ? [{ ...e.doc, stance: "Closest source", tone: "neutral" }] : [];
    const verdictWord = r.tone === "success" ? "Supported" : r.tone === "danger" ? "Not supported" : r.label;
    render(`${topbar({ back: "#/reports" })}
      <div class="scroll"><section class="screen">
        <div class="page-head"><h2>Final Report</h2>${saveButton(id)}</div>
        <div class="verdict-hero tone-${r.tone}">
          <div class="b-icon">${TONE_ICON[r.tone]}</div>
          <strong>${esc(verdictWord)}</strong>
          ${caution(r) ? `<p class="caution">${esc(caution(r))}</p>` : ""}
          ${r.lean ? (() => {
            const { up, down, pct, mixed, read } = r.lean, n = up + down;
            if (pct === null) return `<div class="lean">
              <div class="lean-head"><span>No lean either way</span><b>— <small>· ${read} source${read === 1 ? "" : "s"} read</small></b></div>
              <div class="lean-bar none" role="img" aria-label="No source supported or contradicted the claim"></div>
              <p>${read ? `TrustLens read ${read} source${read === 1 ? "" : "s"}, but none ${read === 1 ? "" : "of them "}clearly supported or contradicted the claim${mixed ? ` (${mixed} said both)` : ""}.` : "TrustLens found no source to read for this claim."} Try asking about one specific statement, or add a link to where you saw it.</p>
            </div>`;
            const head = pct > 50 ? "Leans towards supported" : pct < 50 ? "Leans towards not supported" : "Sources are split";
            return `<div class="lean">
              <div class="lean-head"><span>${head}</span><b>${pct}% support <small>· ${n} source${n > 1 ? "s" : ""}</small></b></div>
              <div class="lean-bar" role="img" aria-label="${up} of ${n} sources support the claim, ${down} contradict it"><span style="width:${pct}%"></span></div>
              <p>${up} of ${n} source${n > 1 ? "s" : ""} that took a side support${up === 1 ? "s" : ""} the claim${mixed ? ` (${mixed} more said both, so ${mixed > 1 ? "they are" : "it is"} not counted)` : ""}. That is too few independent sources for a verdict, so treat this as a hint, not an answer.</p>
            </div>`;
          })() : ""}
        </div>
        <div class="card claim-card">
          ${pic}
          ${safeUrl(inv.url) ? `<p class="page-ref" style="margin:0 0 8px">Link: <a href="${esc(safeUrl(inv.url))}" target="_blank" rel="noopener noreferrer">${esc(inv.url)}</a></p>` : ""}
          ${inv.attachment ? `<p class="page-ref" style="margin:0 0 8px">Attached: ${esc(inv.attachment.name)} · ${fmtSize(inv.attachment.size)}</p>` : ""}
          <div class="card-title">${I.doc}${c ? "Your question" : "Your claim"}</div>
          <p class="quote">“${esc(r.claim)}”</p>
          ${r.checked_statement ? `<p class="page-ref" style="margin:12px 0 4px">Claim we checked</p><blockquote class="quote">“${esc(r.checked_statement)}”</blockquote>` : ""}
        </div>
        <div class="card answer">
          <div class="card-title">${I.check}Answer to your question</div>
          <p class="answer-lead">${esc(r.answer.lead)}</p>
          ${r.answer.summary ? `<p class="answer-summary">${esc(r.answer.summary)}</p>
          <p class="page-ref" style="margin:4px 0 0">Summary written by the language model from the quotes below. The answer above comes from fixed rules, not the model.</p>` : ""}
          ${r.answer.points.length ? `<p class="page-ref" style="margin:12px 0 6px">What the sources say</p>
          <ul class="answer-points">${r.answer.points.map((x) => `<li>
            <div class="answer-who"><b>${esc(x.who)}</b><span class="pill tone-${x.tone}">${esc(x.stance)}</span></div>
            <blockquote class="quote">“${esc(x.quote)}”</blockquote></li>`).join("")}</ul>`
          : `<p class="page-ref" style="margin:8px 0 0">None of the sources TrustLens read clearly supported or contradicted this claim.</p>`}
        </div>
        <div class="card">
          <div class="card-title">${I.info}Why</div>
          <p class="why-text">${esc(r.reason || r.explanation)}</p>
        </div>
        <div class="card chat" id="chat">
          <div class="card-title">${I.help}Ask about this verdict</div>
          <p class="page-ref" style="margin:0 0 10px">Short answers from the sources in this report only. The verdict above stays as the rules decided it.</p>
          <div class="chat-suggest" id="chat-suggest"></div>
          <ol class="chat-log" id="chat-log" aria-live="polite"></ol>
          <form class="chat-form" id="chat-form" autocomplete="off">
            <label class="sr-only" for="chat-q">Your question</label>
            <input id="chat-q" type="text" maxlength="300" placeholder="Ask a question about this verdict" enterkeyhint="send">
            <button class="btn-sm chat-send" type="submit" aria-label="Ask">${I.arrow}</button>
          </form>
          <p class="page-ref chat-note" id="chat-note" hidden></p>
        </div>
        <div class="card">
          <div class="card-title">${I.doc}Sources</div>
          ${srcs.length ? `<ul class="src-list">${srcs.map((d) => `<li>
            <div class="source-meta"><b>${esc(d.title)}</b>
              <span class="muted">${esc(d.publisher)}${d.year && d.year !== "n.d." ? ` · ${esc(String(d.year))}` : ""}</span></div>
            <span class="pill tone-${d.tone}">${esc(d.stance)}</span>
            ${safeUrl(d.url) ? `<a class="btn-sm" href="${esc(safeUrl(d.url))}" target="_blank" rel="noopener noreferrer">View ${I.ext}</a>` : ""}
          </li>`).join("")}</ul>` : `<div class="empty" style="padding:14px">No source was recovered for this claim.</div>`}
        </div>
        <button class="btn secondary" id="read-more" aria-expanded="false">Read more</button>
        <div id="more" class="more" hidden>
          ${c ? contentCard(c) : ""}
          ${statementsCard(r)}
          ${imageOnly ? "" : `<div class="card">
            <div class="card-title">${I.info}SourceRoot Interpretation</div>
            <dl class="kv">${r.interpretation.map((x) => `<dt>${esc(x.label)}</dt><dd>${esc(x.value)}</dd>`).join("")}</dl>
          </div>
          <div class="card">
            <div class="card-title">${I.scale}Evidence Funnel</div>
            <div class="stats">
              <div class="stat"><b>${s.passages_scanned}</b><span>sources examined</span></div><span class="arrow">${I.chev}</span>
              <div class="stat"><b>${s.candidates}</b><span>evidence passages</span></div><span class="arrow">${I.chev}</span>
              <div class="stat"><b>${s.origins}</b><span>independent origins with evidence</span></div>
            </div>
          </div>`}
          <div class="card">
            <details class="trace" open><summary>How this verdict was reached</summary>
              <code>Verdict: ${esc(r.verdict)}<br>${r.trace.map(esc).join("<br>")}</code>
              ${r.flags.map((f) => `<span class="flag">⚑ ${esc(f)}</span>`).join(" ")}
            </details>
          </div>
          <button class="btn" data-go="#/evidence/${id}">See evidence &amp; comparison ${I.arrow}</button>
        </div>
        <button class="btn secondary danger" id="delete-report" style="margin-top:12px">${I.trash}Delete this report</button>
      </section></div>`);
    wireSave(id);
    wireChat(id, r);
    const more = $app.querySelector("#more"), rm = $app.querySelector("#read-more");
    rm.onclick = () => {
      const open = more.hidden;
      more.hidden = !open; rm.setAttribute("aria-expanded", String(open));
      rm.textContent = open ? "Show less" : "Read more";
      if (open) more.scrollIntoView({ behavior: "smooth", block: "start" });
    };
    $app.querySelector("#delete-report").onclick = async () => {
      const ok = await confirmBox({ title: "Delete this report?", text: "It will be removed from your history for good. This can't be undone." });
      if (!ok) return;
      try { await backend.deleteInvestigation(id); go("#/reports"); toast("Report deleted"); }
      catch { toast("Could not delete that report."); }
    };
  }

  // ---------- "Ask about this verdict" ----------
  // Answers come from the backend, which checks every citation against this report's stored sources. Links are
  // built here from that list ([S1] -> the source's own URL), never from the model's text. A failure only affects
  // the chat card; the report above is never touched.
  const CHAT_DOWN = "Chat is unavailable right now.";
  function wireChat(id, r) {
    const box = $app.querySelector("#chat"); if (!box) return;
    const log = box.querySelector("#chat-log"), form = box.querySelector("#chat-form"), input = box.querySelector("#chat-q");
    const suggest = box.querySelector("#chat-suggest"), note = box.querySelector("#chat-note");
    let busy = false;
    const setNote = (text) => { note.textContent = text; note.hidden = !text; };
    const cite = (refs, text) => esc(text).replace(/\[(S\d{1,2}|R)\]/g, (m, tag) => {
      const ref = refs[tag]; if (!ref) return "";
      if (tag === "R") return `<button type="button" class="cite" data-rules>Verdict rules</button>`;
      const url = safeUrl(ref.url || "");
      return url ? `<a class="cite" href="${esc(url)}" target="_blank" rel="noopener noreferrer" title="${esc(ref.title || ref.name)}">${esc(ref.name)}</a>`
        : `<span class="cite">${esc(ref.name)}</span>`;
    });
    const sourcesList = (refs, used) => {
      const list = used.filter((tag) => tag !== "R" && refs[tag]).map((tag) => refs[tag]);
      return list.length ? `<ul class="chat-sources">${list.map((x) => `<li>${safeUrl(x.url || "")
        ? `<a href="${esc(safeUrl(x.url))}" target="_blank" rel="noopener noreferrer">${esc(x.name)} ${I.ext}</a>` : esc(x.name)}
        <span class="muted">${esc(x.stance || "")}</span></li>`).join("")}</ul>` : "";
    };
    backend.chatInfo().then((info) => {
      suggest.innerHTML = (info.suggestions || []).map((q) => `<button type="button" class="chip" data-q="${esc(q)}">${esc(q)}</button>`).join("");
      if (!info.available) setNote(CHAT_DOWN);
      else if (info.cloud) setNote("Answers use a cloud AI model. Only this claim and its stored evidence are sent, never your account details.");
      else if (info.cloud_fallback) setNote("Answers use TrustLens's own model. If it is busy, a cloud AI model may answer; it gets only this claim and its evidence.");
    }).catch(() => setNote(CHAT_DOWN));
    box.addEventListener("click", (ev) => {
      const chip = ev.target.closest("[data-q]");
      if (chip) return ask(chip.dataset.q);
      if (ev.target.closest("[data-rules]")) {
        const more = $app.querySelector("#more"), rm = $app.querySelector("#read-more");
        if (more?.hidden) rm?.click();
        $app.querySelector(".trace")?.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    });
    form.onsubmit = (ev) => { ev.preventDefault(); ask(input.value); };
    async function ask(q) {
      q = String(q || "").trim();
      if (!q || busy) return;
      busy = true; input.value = ""; form.classList.add("busy");
      const item = document.createElement("li");
      item.innerHTML = `<p class="chat-q">${esc(q)}</p><div class="chat-a"><p class="typing">Thinking…</p></div>`;
      log.append(item); item.scrollIntoView({ behavior: "smooth", block: "nearest" });
      const out = item.querySelector(".chat-a");
      let refs = {}, text = "";
      try {
        await backend.askVerdict(id, r.report_id, q, (e) => {
          if (e.type === "start") {
            refs = Object.fromEntries((e.refs || []).map((x) => [x.ref, x]));
            if (e.cloud) setNote("This answer was written by a cloud AI model. Only this claim and its stored evidence were sent.");
          } else if (e.type === "delta") {
            text += e.text; out.innerHTML = `<p>${cite(refs, text)}</p>`;
          } else if (e.type === "done") {
            out.innerHTML = `<p>${cite(refs, e.text)}</p>${sourcesList(refs, e.citations || [])}${e.note ? `<p class="chat-fin">${esc(e.note)}</p>` : ""}`;
            if (typeof e.remaining === "number" && e.remaining <= 3) setNote(e.remaining ? `${e.remaining} question${e.remaining === 1 ? "" : "s"} left for this claim.` : "That was the last question for this claim.");
          } else if (e.type === "error") {
            out.innerHTML = `<p class="chat-err">${esc(e.detail || CHAT_DOWN)}</p>`;
          }
        });
        if (out.querySelector(".typing")) out.innerHTML = `<p class="chat-err">${CHAT_DOWN}</p>`;
      } catch (err) {
        out.innerHTML = `<p class="chat-err">${esc(err.status === 429 || err.status === 400 ? err.message : CHAT_DOWN)}</p>`;
      } finally { busy = false; form.classList.remove("busy"); }
    }
  }

  // ---------- 5 & 7. Evidence & comparison ----------
  async function evidence(id) {
    const inv = await load(id); if (!inv) return;
    const r = inv.report, e = r.evidence, c = r.content;
    const provBlock = c ? `${media(c, true)}${checksCard(c)}${contentCard(c)}${excerptCard(c)}` : "";
    const body = !e && !r.rejected.length && c ? statementsCard(r) + provBlock
      : !e && !r.rejected.length
      ? `<div class="card empty">${I.doc}<div>No evidence passage was recovered for this claim.</div><p class="small">${esc(r.explanation)}</p></div>`
      : `
        ${e ? `<div class="card">
          <div class="card-title">${I.doc}Evidence</div>
          <div class="page-ref">${esc(e.doc.publisher)} · ${esc(e.page)}</div>
          <blockquote class="quote">“${withMark(e.text, e.highlight)}”</blockquote>
        </div>` : ""}
        ${r.rejected.map((x) => `<div class="card reject">
          <div class="card-title">${I.alert}Why this source was not used</div>
          <p>${esc(x.reason)}</p>
          <blockquote class="quote" style="border-color:var(--red-line)">“${withMark(x.text, x.highlight)}”</blockquote>
        </div>`).join("")}
        ${e ? `<div class="card">
          <div class="card-title">Why this passage was selected</div>
          <ul class="checks">${e.why.map((w) => `<li>${w.ok ? `<span class="ok">${I.check}</span>` : `<span class="bad">${I.x}</span>`}${esc(w.label)}</li>`).join("")}</ul>
        </div>
        <a class="row-link" href="${esc(safeUrl(e.doc.url) || "#")}" target="_blank" rel="noopener noreferrer">${I.doc}<span>View full document</span>${I.chev}</a>
        <div class="card">
          <div class="card-title">${I.scale}Claim vs Evidence</div>
          <table class="cmp"><thead><tr><th>Dimension</th><th>Claim</th><th>Source</th><th>Match</th></tr></thead><tbody>
            ${r.comparison.map((c) => `<tr><td>${esc(c.dimension)}</td><td class="${c.match === false ? "miss" : ""}">${esc(c.claim)}</td><td>${esc(c.source)}</td><td>${matchIcon(c.match)}</td></tr>`).join("")}
          </tbody></table>
        </div>
        <div class="card">
          <div class="card-title">${I.trail}Source Trail</div>
          <ol class="trail">${r.trail.map((t) => `<li><b>${esc(t.label)}</b><span>${esc(t.detail)}</span></li>`).join("")}</ol>
        </div>` : ""}
        ${e || r.rejected.length ? statementsCard(r) + provBlock : ""}`;
    render(`${topbar({ back: `#/report/${id}`, brand: false })}
      <div class="scroll"><section class="screen">${body}</section></div>
      <div class="footer"><button class="btn" data-go="#/summary/${id}">View summary ${I.arrow}</button></div>`);
  }

  // ---------- 8. Report summary ----------
  async function summary(id) {
    const inv = await load(id); if (!inv) return;
    const r = inv.report, s = r.summary;
    const rows = [
      [I.doc, "var(--blue-100)", "var(--blue)", "Your claim", s.claim],
      s.found && [I.check, "var(--blue)", "#fff", s.found_label || "Found in source", s.found],
      s.difference && [I.scale, "var(--amber)", "#fff", "Difference", s.difference],
      [TONE_ICON[r.tone], `var(--${{ success: "green", danger: "red", warning: "amber", neutral: "muted" }[r.tone]})`, "#fff", "Verdict", caution(r) ? `${r.label}. ${caution(r)}` : r.label],
    ].filter(Boolean);
    render(`${topbar({ back: `#/evidence/${id}` })}
      <div class="scroll"><section class="screen">
        ${banner(r, true)}
        <div class="card">
          <div class="card-title">Quick Summary</div>
          <ul class="summary-list">${rows.map(([ic, bg, fg, t, v], i) => `
            <li><div class="s-icon" style="background:${bg};color:${fg}">${ic}</div>
            <div><b>${t}</b><span ${i === rows.length - 1 ? `style="color:${bg};font-weight:600"` : ""}>${esc(v)}</span></div></li>`).join("")}
          </ul>
        </div>
        <button class="btn" data-go="#/report/${id}">View Full Report ${I.arrow}</button>
        <button class="btn secondary" data-go="#/complete/${id}">Finish</button>
      </section></div>
      ${tabbar("reports")}`);
  }

  // ---------- 9. End state ----------
  async function complete(id) {
    const inv = await load(id); if (!inv) return;
    render(`${topbar({ brand: true })}
      <div class="scroll"><section class="screen complete">
        <div class="complete-icon">${I.reportBig}<div class="badge">${I.checkBold}</div></div>
        <h1>Investigation Complete</h1>
        <p class="lede">Your report has been generated successfully.<br>You can view, share, or start a new investigation.</p>
        <button class="btn" data-go="#/report/${id}">View Full Report</button>
        <button class="btn secondary" id="share">${I.share} Share Report</button>
        <button class="btn secondary" data-go="#/">${I.plus} New Investigation</button>
      </section></div>
      ${tabbar("reports")}`);
    $app.querySelector("#share").onclick = async () => {
      const url = `${location.origin}/#/report/${id}`;
      const r = inv.report;
      const text = `TrustLens verdict: ${r.label} — “${r.claim}”${caution(r) ? ` ${caution(r)}` : ""}`;
      try {
        if (navigator.share) await navigator.share({ title: "TrustLens report", text, url });
        else { await navigator.clipboard.writeText(`${text}\n${url}`); toast("Report link copied"); }
      } catch { /* share sheet dismissed */ }
    };
  }

  // ---------- Reports list ----------
  async function reports() {
    render(`${topbar()}<div class="scroll"><section class="screen"><h2>Reports</h2><p class="lede">Your past investigations, newest first. Saved reports are kept in this browser.</p>
      <div class="seg compact tabs" role="group" aria-label="Show"><button data-f="all" aria-pressed="true">All</button><button data-f="saved" aria-pressed="false">Saved</button></div><div id="list"></div></section></div>${tabbar("reports")}`);
    let items = await backend.listHistory();
    let filter = "all";
    const shown = () => (filter === "saved" ? items.filter((i) => savedIds().includes(i.id)) : items);
    const list = $app.querySelector("#list"); if (!list) return;
    const TYPE_LABEL = { text: "Text", url: "Link", document: "News", image: "Images", video: "Video" };
    const empty = () => `<div class="empty">${I.reportBig}<div>No investigations yet.</div><br><button class="btn" data-go="#/">Start one</button></div>`;
    const row = (i) => `
      <div class="report-row" data-row="${esc(i.id)}">
        <button class="report-item" data-go="#/${i.status === "done" ? "report" : "progress"}/${i.id}">
          <p>“${esc(i.question)}”</p>
          <div class="meta"><span class="pill tone-${i.tone || "running"}">${esc(i.label || i.status)}</span>
          <span>${TYPE_LABEL[i.type] || ""} · ${new Date(i.created_at).toLocaleDateString(undefined, { month: "short", day: "numeric" })}</span></div>
        </button>
        <button class="icon-btn trash" data-delete="${esc(i.id)}" aria-label="Delete this report" title="Delete this report">${I.trash}</button>
      </div>`;
    const paint = (rows) => {
      list.innerHTML = rows.length ? rows.map(row).join("")
        : filter === "saved" ? `<div class="empty">${I.bookmark}<div>No saved reports yet. Use Save on any report to keep it here.</div></div>` : empty();
      const old = $app.querySelector("#clear-all"); if (old) old.remove();
      if (rows.length && filter === "all") list.insertAdjacentHTML("afterend", `<button class="btn secondary danger" id="clear-all">Clear all history</button>`);
      list.querySelectorAll("[data-delete]").forEach((b) => b.onclick = async () => {
        const ok = await confirmBox({ title: "Delete this report?", text: "It will be removed from your history for good. This can't be undone." });
        if (!ok) return;
        try {
          await backend.deleteInvestigation(b.dataset.delete);
          items = items.filter((x) => x.id !== b.dataset.delete); paint(shown()); toast("Report deleted");
        } catch (e) { toast(/still running/i.test(e.message) ? "Still running. Try again when it finishes." : "Could not delete that report."); }
      });
      const clear = $app.querySelector("#clear-all");
      if (clear) clear.onclick = async () => {
        const ok = await confirmBox({ title: "Clear all history?", text: "Every finished report will be removed for good. This can't be undone.", confirm: "Clear all" });
        if (!ok) return;
        try {
          const out = await backend.clearHistory();
          items = await backend.listHistory(); paint(shown());
          toast(out.still_running ? `Deleted ${out.deleted}. ${out.still_running} still running.` : "History cleared");
        } catch { toast("Could not clear your history."); }
      };
    };
    $app.querySelectorAll("[data-f]").forEach((b) => b.onclick = () => {
      filter = b.dataset.f;
      $app.querySelectorAll("[data-f]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      paint(shown());
    });
    paint(shown());
  }

  // ---------- Settings ----------
  const cleanName = (v, max) => String(v || "").replace(/[\u0000-\u001f\u007f]/g, "").replace(/\s+/g, " ").trim().slice(0, max);
  // Theme (Akua's design): "system" follows the device; "light" or "dark" is stored per browser. index.html applies it
  // before the first paint so a dark page never flashes white.
  const themeChoice = () => { try { return localStorage.getItem("tl-theme") || "system"; } catch { return "system"; } };
  const applyTheme = (t) => {
    if (t === "light" || t === "dark") document.documentElement.dataset.theme = t; else delete document.documentElement.dataset.theme;
    try { localStorage.setItem("tl-theme", t); } catch { /* private mode: the choice lasts this visit */ }
  };

  async function settings() {
    const { data: { session } } = await backend.supabase.auth.getSession();
    const meta = session?.user?.user_metadata || {};
    const realName = String(meta.full_name || meta.name || "");
    render(`${topbar()}<div class="scroll"><section class="screen">
      <h2>Settings</h2><p class="lede">Account and system status.</p>
      <div class="card">${infoRow(I.user, "Your name and photo", "Edit them on your profile.", `<button class="quiet-link" data-go="#/account/profile">Open profile</button>`)}</div>
      <div class="card"><div class="card-title">${I.gear}Appearance</div>
        <p class="page-ref" style="margin:0 0 10px">System follows your device's light or dark setting.</p>
        <div class="theme-choice" role="group" aria-label="Theme">${["system", "light", "dark"].map((t) =>
          `<button type="button" class="btn secondary" data-theme-choice="${t}" aria-pressed="${themeChoice() === t}">${t[0].toUpperCase() + t.slice(1)}</button>`).join("")}</div>
      </div>
      <div class="card"><div class="card-title">${I.bell}Product updates</div>
        ${toggleRow("pref-updates", "TrustLens news", "New features and occasional product tips.", prefs().productUpdates)}</div>
      <div class="card"><div class="card-title">${I.user}Account</div><dl class="kv"><dt>Signed in as</dt><dd class="wrap">${esc(session?.user?.email || "")}</dd></dl></div>
      <div class="card"><div class="card-title">${I.info}Backend</div><dl class="kv" id="health"><dt>Status</dt><dd>Checking…</dd></dl></div>
      <div class="card"><div class="card-title">${I.scale}Verdict engine</div>
        <p class="quote small">The language model only labels language: it splits text into claims and says whether a passage supports, contradicts or repeats a claim. Fixed rules decide which sources are independent and what the verdict is, and every report carries the rule trace.</p></div>
      <div class="card">${infoRow(I.gear, "Reset preferences", "Restore theme, updates and notification choices to their defaults.", `<button class="quiet-link danger" id="reset-prefs">Reset</button>`)}</div>
      <button class="btn secondary" id="signout">Sign out</button>
    </section></div>${tabbar("settings")}`);
    $app.querySelector("#pref-updates").onchange = (e) => savePrefs({ productUpdates: e.target.checked });
    $app.querySelector("#reset-prefs").onclick = async () => {
      const ok = await confirmBox({ title: "Reset your preferences?", text: "Theme, product updates and notification choices go back to their defaults.", confirm: "Reset" });
      if (!ok) return;
      applyTheme("system"); await savePrefs({ ...DEFAULT_PREFS }, "Preferences reset"); settings();
    };
    $app.querySelectorAll("[data-theme-choice]").forEach((btn) => btn.onclick = () => {
      applyTheme(btn.dataset.themeChoice);
      $app.querySelectorAll("[data-theme-choice]").forEach((x) => x.setAttribute("aria-pressed", String(x === btn)));
    });
    try {
      const h = await backend.health();
      $app.querySelector("#health").innerHTML = h.ok
        ? `<dt>Status</dt><dd><span class="ok">●</span> Online</dd>${Object.entries(h.checks).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}`
        : `<dt>Status</dt><dd class="bad">Backend is up but a dependency is down</dd>${Object.entries(h.detail).filter(([k]) => k !== "status").map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}`;
    } catch { $app.querySelector("#health").innerHTML = `<dt>Status</dt><dd class="bad">Offline</dd>`; }
    $app.querySelector("#signout").onclick = () => backend.signOut();
  }

  // ---------- drawer ----------
  function drawer() {
    const phone = document.querySelector(".phone");
    const bg = document.createElement("div"); bg.className = "drawer-bg";
    const d = document.createElement("nav"); d.className = "drawer";
    d.innerHTML = NAV.map(([h, ic, l]) => `<button data-go="${h}">${ic}${l}</button>`).join("")
      + `<button id="drawer-logout">${I.logout}Log out</button>`;
    d.querySelector("#drawer-logout").onclick = () => backend.signOut();
    const close = () => { bg.remove(); d.remove(); };
    bg.onclick = close; d.onclick = close;
    phone.append(bg, d);
  }

  // ---------- router ----------
  // ================= Account area, sidebar and saved reports (ported from Akua's unified app, 2026-11-13) =============
  // Preferences live in the account's own Supabase user data (no extra table); saved reports are bookmarks in this
  // browser, per account. The sidebar shows from 900px wide; phones keep the top-bar menu and the bottom tab bar.
  const NAV = [
    ["#/", I.home, "New investigation"], ["#/reports", I.reports, "Reports"], ["#/assistant", I.chat, "Assistant"],
    ["#/account/profile", I.user, "Profile"], ["#/settings", I.gear, "Settings"], ["#/account/security", I.lock, "Security & privacy"],
    ["#/account/notifications", I.bell, "Notifications"], ["#/account/help", I.help, "Help & support"],
  ];
  const DEFAULT_PREFS = { productUpdates: true, securityAlerts: true, email: true, inApp: true };
  const prefs = () => ({ ...DEFAULT_PREFS, ...(me?.user_metadata?.preferences || {}) });
  async function savePrefs(patch, msg = "Saved") {
    try { me = await backend.updateAccount({ preferences: { ...prefs(), ...patch } }); toast(msg); }
    catch (e) { toast(e.message || "Could not save."); }
  }
  const toggleRow = (id, title, desc, checked) => `
    <label class="pref-row"><span class="pref-copy"><b>${esc(title)}</b><small>${esc(desc)}</small></span>
      <span class="toggle"><input type="checkbox" id="${id}" ${checked ? "checked" : ""}><i></i></span></label>`;
  const infoRow = (icon, title, desc, right = "") => `
    <div class="info-row"><span class="info-icon">${icon}</span><div><b>${esc(title)}</b><p>${esc(desc)}</p></div>${right}</div>`;
  const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
  const fieldError = (id, msg) => { const el = $app.querySelector(`#${id}-err`); if (el) el.textContent = msg; return !msg; };
  const initials = (user) => (displayName(user) || user?.email || "?").split(/\s+/).map((w) => w[0]).join("").slice(0, 2).toUpperCase();
  const photoOf = (user) => safeUrl(String(user?.user_metadata?.avatar_url || ""));
  const whoAvatar = (user, size = "") => {
    const photo = photoOf(user);
    return `<span class="who-avatar ${size}"><b>${esc(initials(user))}</b>${photo ? `<img src="${esc(photo)}" alt="" referrerpolicy="no-referrer" onerror="this.remove()">` : ""}</span>`;
  };

  // ---------- saved reports ----------
  const savedKey = () => `tl-saved.${me?.id || "anon"}`;
  const savedIds = () => { try { return JSON.parse(localStorage.getItem(savedKey()) || "[]"); } catch { return []; } };
  const toggleSaved = (id) => {
    const list = savedIds(), i = list.indexOf(id);
    if (i >= 0) list.splice(i, 1); else list.unshift(id);
    try { localStorage.setItem(savedKey(), JSON.stringify(list)); } catch { /* private mode */ }
    return i < 0;
  };
  const saveButton = (id) => {
    const on = savedIds().includes(id);
    return `<button class="btn secondary save-btn" id="save-report" aria-pressed="${on}">${on ? I.bookmarkOn : I.bookmark}<span>${on ? "Saved" : "Save"}</span></button>`;
  };
  const wireSave = (id) => {
    const b = $app.querySelector("#save-report"); if (!b) return;
    b.onclick = () => {
      const on = toggleSaved(id);
      b.setAttribute("aria-pressed", String(on));
      b.innerHTML = `${on ? I.bookmarkOn : I.bookmark}<span>${on ? "Saved" : "Save"}</span>`;
      toast(on ? "Saved to your reports" : "Removed from saved");
    };
  };

  // ---------- sidebar (900px and wider) ----------
  const SB_KEY = "tl-sidebar-collapsed";
  const sbCollapsed = () => { try { return localStorage.getItem(SB_KEY) === "1"; } catch { return false; } };
  function mountSidebar() {
    const phone = document.querySelector(".phone");
    if (!phone || document.getElementById("sidebar")) return;
    const sb = document.createElement("aside");
    sb.className = "sidebar"; sb.id = "sidebar"; sb.setAttribute("aria-label", "Primary");
    phone.insertBefore(sb, document.getElementById("app"));
    paintSidebar();
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "b" && matchMedia("(min-width: 900px)").matches) {
        e.preventDefault(); toggleSidebar();
      }
    });
  }
  function paintSidebar() {
    const sb = document.getElementById("sidebar"); if (!sb) return;
    const collapsed = sbCollapsed();
    document.querySelector(".phone").dataset.sb = collapsed ? "collapsed" : "open";
    const item = ([h, ic, l]) => `<a class="nav-item" href="${h}" data-text="${esc(l)}" ${collapsed ? `title="${esc(l)}"` : ""}>${ic}<span>${esc(l)}</span></a>`;
    sb.innerHTML = `
      <div class="sb-head"><span class="sb-brand">${I.shield}<span>TrustLens</span></span>
        <button class="icon-btn" id="sb-toggle" aria-controls="sidebar" aria-expanded="${!collapsed}"
          aria-label="${collapsed ? "Expand" : "Collapse"} sidebar" title="${collapsed ? "Expand" : "Collapse"} sidebar (Ctrl/⌘+B)">${I.sidebar}</button></div>
      <nav class="sb-nav">
        <div class="nav-group">${NAV.slice(0, 3).map(item).join("")}</div>
        <div class="nav-group"><div class="nav-label">Account</div>${NAV.slice(3).map(item).join("")}</div>
      </nav>
      <div class="sb-foot">
        <a class="profile-btn" href="#/account/profile" title="${esc(me?.email || "")}">${whoAvatar(me)}
          <span class="who"><b>${esc(displayName(me) || "Your account")}</b><small>${esc(me?.email || "")}</small></span></a>
        <button class="nav-item sb-logout" id="sb-logout" data-text="Log out" ${collapsed ? 'title="Log out"' : ""}>${I.logout}<span>Log out</span></button>
      </div>`;
    sb.querySelector("#sb-toggle").onclick = toggleSidebar;
    sb.querySelector("#sb-logout").onclick = () => backend.signOut();
    markSidebar();
  }
  function toggleSidebar() {
    try { localStorage.setItem(SB_KEY, sbCollapsed() ? "0" : "1"); } catch { /* private mode */ }
    paintSidebar();
  }
  function markSidebar() {
    const h = location.hash || "#/";
    const section = /^#\/assistant/.test(h) ? "#/assistant"
      : /^#\/(report|evidence|summary|complete|reports)/.test(h) ? "#/reports"
      : /^#\/account\/settings/.test(h) ? "#/settings"
      : /^#\/(account\/[a-z]+|settings)/.test(h) ? h.match(/^#\/(account\/[a-z]+|settings)/)[0] : "#/";
    document.querySelectorAll("#sidebar .nav-item[href]").forEach((a) => {
      if (a.getAttribute("href") === section) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    });
  }
  const accountShell = (title, lede, body) => `${topbar()}<div class="scroll"><section class="screen account">
      <div class="eyebrow">Account</div><h2>${esc(title)}</h2><p class="lede">${esc(lede)}</p>${body}</section></div>${tabbar("settings")}`;

  // ---------- Profile ----------
  async function profile() {
    const meta = me?.user_metadata || {};
    render(accountShell("My profile", "Keep your personal details up to date.", `
      <form class="card" id="profile-form" novalidate>
        <div class="avatar-edit">${whoAvatar(me, "xl")}<div><b>Profile photo</b><small>Shown in the sidebar. Your initials appear when no photo is set.</small></div></div>
        <div class="form-grid">
          <div class="field"><label class="field-label tight" for="real-name">Full name</label>
            <input class="input" id="real-name" maxlength="60" autocomplete="name" placeholder="Your full name" value="${esc(String(meta.full_name || meta.name || ""))}"></div>
          <div class="field"><label class="field-label tight" for="nickname">Nickname</label>
            <input class="input" id="nickname" maxlength="30" autocomplete="nickname" placeholder="Optional" value="${esc(String(meta.nickname || ""))}"></div>
        </div>
        <p class="page-ref call-you" id="call-you" aria-live="polite"></p>
        <div class="field"><label class="field-label tight" for="email">Email address</label>
          <input class="input" id="email" type="email" autocomplete="email" value="${esc(me?.email || "")}"><div class="err" id="email-err" role="alert"></div></div>
        <div class="field"><label class="field-label tight" for="photo">Photo link</label>
          <input class="input" id="photo" type="url" placeholder="https://example.com/photo.jpg" value="${esc(String(meta.avatar_url || ""))}">
          <small class="help">Paste a link to an image (https).</small><div class="err" id="photo-err" role="alert"></div></div>
        <div class="form-actions"><button class="btn" type="submit">Save changes</button></div>
      </form>`));
    const real = $app.querySelector("#real-name"), nick = $app.querySelector("#nickname"), call = $app.querySelector("#call-you");
    const preview = () => {
      const who = displayName({ user_metadata: { full_name: cleanName(real.value, 60), nickname: cleanName(nick.value, 30) }, email: me?.email });
      call.innerHTML = who ? `The app will call you <b>${esc(who)}</b>.` : "";
    };
    real.oninput = nick.oninput = preview; preview();
    $app.querySelector("#profile-form").onsubmit = async (e) => {
      e.preventDefault();
      const email = $app.querySelector("#email").value.trim(), photo = $app.querySelector("#photo").value.trim();
      let ok = fieldError("email", EMAIL_RE.test(email) ? "" : "Enter a complete email address.");
      ok = fieldError("photo", !photo || /^https:\/\//i.test(photo) ? "" : "Use a link that starts with https://") && ok;
      if (!ok) return;
      const btn = e.submitter || $app.querySelector("#profile-form .btn"); btn.disabled = true;
      try {
        me = await backend.updateAccount({ full_name: cleanName(real.value, 60), nickname: cleanName(nick.value, 30), avatar_url: photo });
        firstName = displayName(me);
        if (email.toLowerCase() !== (me?.email || "").toLowerCase()) {
          await backend.changeEmail(email);
          toast("Confirm the new email using the link we sent you.");
        } else toast("Profile saved");
        paintSidebar(); profile();
      } catch (err) { toast(err.message || "Could not save."); btn.disabled = false; }
    };
  }

  // ---------- Security & privacy ----------
  async function security() {
    render(accountShell("Security & privacy", "Control account access and personal data.", `
      <form class="card" id="pw-form" novalidate>
        <div class="card-title">${I.lock}Change password</div>
        <div class="form-grid">
          <div class="field"><label class="field-label tight" for="npw">New password</label>
            <input class="input" id="npw" type="password" autocomplete="new-password" placeholder="At least 8 characters"><div class="err" id="npw-err" role="alert"></div></div>
          <div class="field"><label class="field-label tight" for="npw2">Confirm new password</label>
            <input class="input" id="npw2" type="password" autocomplete="new-password"><div class="err" id="npw2-err" role="alert"></div></div>
        </div>
        <div class="form-actions"><button class="btn" type="submit">Update password</button></div>
      </form>
      <div class="card"><div class="card-title">${I.check}Sessions & alerts</div>
        ${infoRow(I.check, "Active session", "This device is currently signed in.", `<span class="status-label">This device</span>`)}
        ${toggleRow("pref-alerts", "Security alerts", "Receive important account security notices.", prefs().securityAlerts)}
        <div class="form-actions"><button class="btn secondary" id="logout">${I.logout} Log out</button></div></div>
      <div class="card danger-zone"><div class="card-title">${I.trash}Delete account</div>
        <p class="quote small">Deleting an account needs a secure server-side step, so our team handles it. Send a data request and we will confirm by email.</p>
        <div class="form-actions"><button class="btn secondary danger" id="delete-req">Request account deletion</button></div></div>`));
    $app.querySelector("#pw-form").onsubmit = async (e) => {
      e.preventDefault();
      const a = $app.querySelector("#npw").value, b = $app.querySelector("#npw2").value;
      let ok = fieldError("npw", a.length >= 8 ? "" : "Use at least 8 characters.");
      ok = fieldError("npw2", a === b ? "" : "The passwords don't match.") && ok;
      if (!ok) return;
      const btn = e.submitter || $app.querySelector("#pw-form .btn"); btn.disabled = true;
      try { await backend.changePassword(a); e.target.reset(); toast("Password updated"); }
      catch (err) { toast(err.message || "Could not update your password."); }
      btn.disabled = false;
    };
    $app.querySelector("#pref-alerts").onchange = (e) => savePrefs({ securityAlerts: e.target.checked });
    $app.querySelector("#logout").onclick = () => backend.signOut();
    $app.querySelector("#delete-req").onclick = () => { helpPrefill = { type: "Privacy or data request", subject: "Account deletion request" }; go("#/account/help"); };
  }

  // ---------- Notifications ----------
  async function notifications() {
    const pr = prefs();
    render(accountShell("Notifications", "Choose how TrustLens reaches you.", `
      <div class="card"><div class="card-title">${I.bell}Channels</div>
        ${toggleRow("n-email", "Email notifications", "Updates about your account and investigations.", pr.email)}
        ${toggleRow("n-app", "In-app notifications", "Alerts and status updates inside TrustLens.", pr.inApp)}
        <p class="page-ref" style="margin:8px 0 0">TrustLens does not send these yet; your choices are saved for when it does.</p></div>
      <div class="card">${infoRow(I.bell, "Security alerts", "Important sign-in and safety notices stay on for your account.", `<span class="status-label">Always on</span>`)}</div>`));
    $app.querySelector("#n-email").onchange = (e) => savePrefs({ email: e.target.checked });
    $app.querySelector("#n-app").onchange = (e) => savePrefs({ inApp: e.target.checked });
  }

  // ---------- Help & support ----------
  let helpPrefill = null;
  const TOPICS = ["Account access", "Incorrect or harmful result", "Privacy or data request", "Accessibility issue", "Other"];
  const complaintForm = (pre) => `
    <div class="support-layout">
      <form class="card" id="complaint-form" novalidate>
        <div class="card-title">${I.help}Send a complaint</div>
        <p class="quote small">Tell us what went wrong. We will email you a receipt with a reference number.</p>
        <div class="form-grid">
          <div class="field"><label class="field-label tight" for="cname">Your name</label>
            <input class="input" id="cname" maxlength="120" value="${esc(String(me?.user_metadata?.full_name || displayName(me) || ""))}"><div class="err" id="cname-err" role="alert"></div></div>
          <div class="field"><label class="field-label tight" for="cemail">Reply-to email</label>
            <input class="input" id="cemail" type="email" value="${esc(me?.email || "")}"><div class="err" id="cemail-err" role="alert"></div></div>
        </div>
        <div class="field"><label class="field-label tight" for="ctype">Complaint type</label>
          <select class="input" id="ctype"><option value="">Choose a topic</option>${TOPICS.map((t) => `<option ${pre.type === t ? "selected" : ""}>${t}</option>`).join("")}</select>
          <div class="err" id="ctype-err" role="alert"></div></div>
        <div class="field"><label class="field-label tight" for="csubject">Subject</label>
          <input class="input" id="csubject" maxlength="120" placeholder="A short summary of the issue" value="${esc(pre.subject || "")}"><div class="err" id="csubject-err" role="alert"></div></div>
        <div class="field"><label class="field-label tight" for="cmessage">What happened?</label>
          <textarea class="input area" id="cmessage" maxlength="5000" rows="6" placeholder="Include the details our team needs to understand and resolve your complaint."></textarea>
          <div class="field-footer"><small>Do not include passwords or payment card numbers.</small><small id="ccount">0 / 5000</small></div>
          <div class="err" id="cmessage-err" role="alert"></div></div>
        <div class="notice" id="cnotice" role="status"></div>
        <button class="btn" id="csubmit" type="submit">Submit complaint ${I.arrow}</button>
        <div id="receipt"></div>
      </form>
      <aside class="card support-note"><span class="support-badge">${I.help}</span><div class="card-title">What happens next?</div>
        <ol class="mini-steps"><li><b>We receive your complaint</b><span>It goes to the TrustLens helpdesk.</span></li>
        <li><b>You get a receipt</b><span>We email you a reference number.</span></li>
        <li><b>Our team follows up</b><span>We reply to the address you give.</span></li></ol></aside>
    </div>`;
  const faq = () => `<div class="card faq">
    <details open><summary>How do I get a receipt for my complaint?</summary><p>Submit the form with a valid reply-to email. We email your reference number when the helpdesk receives it.</p></details>
    <details><summary>Can I change my account email?</summary><p>Open <a href="#/account/profile">My profile</a> and save the new address. You confirm the change from a link sent to your email.</p></details>
    <details><summary>Where is my investigation history stored?</summary><p>On the TrustLens server, visible only to your account. Saved-report bookmarks stay in this browser.</p></details>
    <details><summary>How do I report a problem with a result?</summary><p>Choose "Incorrect or harmful result" in the complaint form and include the claim and any source you can share.</p></details>
    <details><summary>Does TrustLens decide whether a claim is true?</summary><p>No model decides that. The language model only labels language; fixed rules decide the verdict, and every report shows the rule trace.</p></details></div>`;
  async function help() {
    const pre = helpPrefill || {}; helpPrefill = null;
    render(accountShell("Help & support", "Get a hand from the TrustLens team.", `
      <div class="seg compact tabs" role="group" aria-label="Support"><button data-tab="complaint" aria-pressed="true">Submit a complaint</button><button data-tab="faq" aria-pressed="false">FAQ</button></div>
      <div id="support">${complaintForm(pre)}</div>`));
    const wire = () => {
      const form = $app.querySelector("#complaint-form"); if (!form) return;
      const msg = $app.querySelector("#cmessage");
      msg.oninput = () => { $app.querySelector("#ccount").textContent = `${msg.value.length} / 5000`; };
      form.onsubmit = submit;
    };
    $app.querySelectorAll("[data-tab]").forEach((b) => b.onclick = () => {
      $app.querySelectorAll("[data-tab]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      $app.querySelector("#support").innerHTML = b.dataset.tab === "faq" ? faq() : complaintForm({});
      wire();
    });
    wire();
    async function submit(e) {
      e.preventDefault();
      const v = (id) => $app.querySelector(`#${id}`).value.trim();
      const d = { name: v("cname"), email: v("cemail"), type: v("ctype"), subject: v("csubject"), message: v("cmessage") };
      let ok = fieldError("cname", d.name ? "" : "Enter your name.");
      ok = fieldError("cemail", !d.email ? "Enter your email address." : EMAIL_RE.test(d.email) ? "" : "Enter a valid email address.") && ok;
      ok = fieldError("ctype", d.type ? "" : "Choose a complaint type.") && ok;
      ok = fieldError("csubject", d.subject ? "" : "Enter a subject.") && ok;
      ok = fieldError("cmessage", d.message.length >= 10 ? "" : "Add at least 10 characters so we can understand the issue.") && ok;
      if (!ok) return;
      const btn = $app.querySelector("#csubmit"), notice = $app.querySelector("#cnotice"), idle = btn.innerHTML;
      btn.disabled = true; btn.textContent = "Sending to the helpdesk…"; notice.className = "notice";
      try {
        const r = await backend.sendComplaint(d);
        e.target.querySelectorAll(".field, .form-grid, .quote, #csubmit, #cnotice").forEach((n) => { n.hidden = true; });
        $app.querySelector("#receipt").innerHTML = `<div class="receipt" role="status"><div class="receipt-check">${I.checkBold}</div>
          <div class="eyebrow">Complaint received</div><h3>Your complaint is with our team.</h3>
          <p>A receipt and reference number were emailed to <b>${esc(r.email)}</b>.</p>
          <div class="receipt-ref"><span>Reference number</span><b>${esc(r.reference)}</b></div>
          <small>Submitted ${esc(r.receivedAt)}</small><br><button type="button" class="quiet-link" id="again">Submit another complaint</button></div>`;
        $app.querySelector("#again").onclick = () => help();
      } catch (err) {
        notice.textContent = err.message || "Could not send your complaint. Please try again."; notice.className = "notice on";
        btn.disabled = false; btn.innerHTML = idle;
      }
    }
  }

  // ================= Investigation assistant (#/assistant) ==========================================================
  // A chat front door to the same investigation system (backend/docs/CHAT_ASSISTANT.md). The backend decides everything;
  // this screen only draws the typed blocks it returns. Every server string goes through esc(), only http(s) links are
  // clickable, and a button's route is chosen here from its typed action, never from text the server sent.
  const AS_KEY = () => `tl-assistant.${me?.id || "anon"}`;
  const AS_SUGGEST = ["What can you do?", "Show my recent investigations", "Explain my latest report",
    "Investigate: Bats make up about 20% of all mammal species."];
  const STAGE_WORDS = {
    RECEIVED: "Received", UNDERSTANDING_CONTENT: "Reading your content", EXTRACTING_CLAIMS: "Finding the claims",
    SEARCHING_SOURCES: "Searching for sources", TRACING_SOURCES: "Tracing sources", RETRIEVING_DOCUMENTS: "Fetching documents",
    READING_DOCUMENTS: "Reading documents", LOCATING_EVIDENCE: "Finding the evidence", COMPARING_EVIDENCE: "Comparing evidence",
    ANALYZING_STANCE: "Comparing claim and evidence", ANALYZING_SOURCES: "Checking which sources are independent",
    APPLYING_VERDICT: "Writing the verdict", BUILDING_REPORT: "Building the report",
  };
  const STATUS_WORDS = { QUEUED: "Waiting to start", RUNNING: "Running", COMPLETE: "Finished", PARTIAL: "Partly finished",
    FAILED: "Could not finish", SECURITY_BLOCKED: "Stopped for safety" };
  const STANCE_WORDS = { supports: "Supports", contradicts: "Contradicts", repeats: "Repeats another source",
    contextual: "Different scope", neutral: "No clear position" };
  const plain = (code) => String(code || "").replaceAll("_", " ").toLowerCase().replace(/^./, (c) => c.toUpperCase());
  const when = (iso) => { const d = new Date(iso); return isNaN(d) ? "" : d.toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" }); };
  const paras = (text) => String(text || "").split(/\n{2,}/).map((t) => `<p>${esc(t).replaceAll("\n", "<br>")}</p>`).join("");
  const verdictPill = (code) => { if (!code) return ""; const [tone, word] = backend.verdictWords(code); return `<span class="pill tone-${tone}">${esc(word)}</span>`; };
  const statusPill = (s) => `<span class="pill tone-${s === "FAILED" || s === "SECURITY_BLOCKED" ? "danger" : s === "COMPLETE" ? "success" : "running"}">${esc(STATUS_WORDS[s] || plain(s))}</span>`;
  // Limitation and reason codes come as SOURCE_FETCH_FAILED; show them as words.
  const wordy = (t) => /^[A-Z0-9_]+$/.test(String(t)) ? plain(t) : t;
  const list = (items, cls = "as-list") => items?.length ? `<ul class="${cls}">${items.map((t) => `<li>${esc(wordy(t))}</li>`).join("")}</ul>` : "";
  const actionBtns = (actions) => actions?.length ? `<div class="as-actions">${actions.map((a) =>
    `<button class="chip as-act" data-act="${esc(a.type)}" data-inv="${esc(a.investigation_id || "")}">${esc(a.label)}</button>`).join("")}</div>` : "";
  const sourceLink = (title, url) => { const u = safeUrl(url || ""); const t = esc(title || "Untitled source");
    return u ? `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${t} ${I.ext}</a>` : `<b>${t}</b>`; };

  const BLOCKS = {
    investigation_card: (b) => `<div class="as-card">
      <div class="as-card-head">${b.verdict?.label ? verdictPill(b.verdict.label) : statusPill(b.status)}
        ${b.reused ? `<span class="as-tag">Earlier result</span>` : ""}${b.restated ? `<span class="as-tag">Restated as a claim</span>` : ""}</div>
      <h4>${esc(b.claim || b.title)}</h4>
      ${b.evidence ? `<p class="as-meta">${b.evidence.sources_examined} sources read · ${b.evidence.independent_support_origins} independent support · ${b.evidence.independent_contradiction_origins} independent contradiction</p>` : ""}
      ${b.claim_count > 1 ? `<p class="as-meta">${b.claim_count} claims in this investigation</p>` : ""}
      ${b.security?.blocked ? `<p class="as-warn">${esc(b.security.headline || "Stopped for safety.")}</p>` : ""}
      ${b.terminal_code && b.status === "FAILED" ? `<p class="as-warn">${esc(plain(b.terminal_code))}</p>` : ""}
      ${list(b.limitations)}${actionBtns(b.actions)}</div>`,
    investigation_progress: (b) => `<div class="as-card as-progress" data-poll="${esc(b.investigation_id)}" data-poll-ms="${Number(b.poll_after_ms) || 3000}">
      <div class="as-card-head">${statusPill(b.status)}${b.restated ? `<span class="as-tag">Restated as a claim</span>` : ""}</div>
      <h4>${esc(b.title)}</h4>
      <p class="as-meta"><span class="as-spin" aria-hidden="true"></span>${esc(STAGE_WORDS[b.current_stage] || plain(b.current_stage))}…</p>
      ${actionBtns(b.actions)}</div>`,
    history_results: (b) => `<div class="as-card">
      ${b.query?.date_label || b.query?.topic ? `<p class="as-meta">${esc([b.query.topic, b.query.date_label].filter(Boolean).join(" · "))}</p>` : ""}
      ${b.items?.length ? `<ol class="as-history">${b.items.map((it) => `<li>
        <div class="as-h-top"><span class="as-num">${it.ordinal}</span><b>${esc(it.title)}</b></div>
        <div class="as-h-meta">${it.verdict_label ? verdictPill(it.verdict_label) : statusPill(it.status)}<span>${esc(when(it.created_at))}</span></div>
        ${actionBtns(it.actions)}</li>`).join("")}</ol>` : `<p class="as-meta">Nothing matched.</p>`}
      ${b.truncated ? `<p class="as-meta">Showing the first ${b.items?.length || 0}. Ask with more detail to narrow it down.</p>` : ""}
      ${b.prompt ? `<p class="as-meta">${esc(b.prompt)}</p>` : ""}</div>`,
    report_summary: (b) => `<div class="as-card">
      <div class="as-card-head">${verdictPill(b.verdict?.label)}</div>
      ${b.claim ? `<h4>${esc(b.claim)}</h4>` : ""}
      ${list(b.highlights)}
      ${b.evidence?.length ? `<div class="as-sub">Evidence</div><ul class="as-ev">${b.evidence.map((e) => `<li>
        <div>${sourceLink(e.source_title, e.source_url)} ${e.stance ? `<span class="as-tag">${esc(STANCE_WORDS[e.stance] || plain(e.stance))}</span>` : ""}${e.decisive ? `<span class="as-tag">Decisive</span>` : ""}</div>
        ${e.quote ? `<q>${esc(e.quote)}</q>` : ""}</li>`).join("")}</ul>` : ""}
      ${b.source_trail?.length ? `<div class="as-sub">Source trail</div><ul class="as-list">${b.source_trail.map((t) =>
        `<li>${esc(t.from_source || "A source")} <i>${esc(plain(t.relation).toLowerCase())}</i> ${esc(t.to_source || "another source")}</li>`).join("")}</ul>` : ""}
      ${b.limitations?.length ? `<div class="as-sub">Limits</div>${list(b.limitations)}` : ""}
      ${b.claims_total > 1 ? `<p class="as-meta">This covers 1 of ${b.claims_total} claims.</p>` : ""}
      ${actionBtns(b.actions)}</div>`,
    comparison_card: (b) => {
      const side = (s) => `<div class="as-side"><h4>${esc(s.title)}</h4>${s.verdict_label ? verdictPill(s.verdict_label) : statusPill(s.status)}
        <p class="as-meta">${s.sources_examined} sources · ${s.independent_support_origins} support · ${s.independent_contradiction_origins} contradict</p></div>`;
      return `<div class="as-card"><div class="as-compare">${side(b.left)}${side(b.right)}</div>
        ${b.differences?.length ? `<div class="as-sub">Differences</div><table class="as-diff"><tbody>${b.differences.map((d) =>
          `<tr><th>${esc(plain(d.field))}</th><td>${esc(d.left ?? "—")}</td><td>${esc(d.right ?? "—")}</td></tr>`).join("")}</tbody></table>` : ""}
        ${b.same?.length ? `<p class="as-meta">Same: ${esc(b.same.map(plain).join(", "))}</p>` : ""}${actionBtns(b.actions)}</div>`;
    },
    security_summary: (b) => `<div class="as-card">
      <div class="card-title">${I.shield}Security check</div>
      ${b.available ? `<div class="as-card-head"><span class="pill tone-${b.blocked ? "danger" : /HIGH|CRITICAL/.test(b.risk_level || "") ? "warning" : "neutral"}">${esc(plain(b.risk_level || b.status))}</span></div>
        ${b.headline ? `<h4>${esc(b.headline)}</h4>` : ""}${list(b.why)}
        ${b.recommended_action ? `<p class="as-meta">${esc(b.recommended_action)}</p>` : ""}
        ${b.blocked ? `<p class="as-meta">${b.destinations_opened ? "" : "No link in it was opened."}</p>` : ""}`
        : `<p class="as-meta">No security check was run for this investigation.</p>`}
      <p class="as-note">${esc(b.note)}</p>${actionBtns(b.actions)}</div>`,
    media_authenticity_summary: (b) => `<div class="as-card">
      <div class="card-title">${I.image}Media authenticity</div>
      ${b.available ? `<div class="as-card-head"><span class="pill tone-neutral">${esc(plain(b.assessment || b.status))}</span></div>
        ${list(b.summary)}${list(b.warnings)}` : `<p class="as-meta">No media check was run for this investigation.</p>`}
      <p class="as-note">${esc(b.note)}</p>${actionBtns(b.actions)}</div>`,
    navigation_action: (b) => actionBtns([{ type: b.action, investigation_id: b.investigation_id, label: b.label }]),
  };
  const blockHtml = (b) => (BLOCKS[b.type] || (() => ""))(b);
  const assistantBubble = (m) => `<li class="as-msg as-${m.role === "user" ? "user" : "bot"}">
    ${m.text ? `<div class="as-bubble">${paras(m.text)}</div>` : ""}
    ${(m.blocks || []).map((b) => `<div class="as-block">${blockHtml(b)}</div>`).join("")}</li>`;

  async function assistant() {
    let convId = null;
    try { convId = localStorage.getItem(AS_KEY()); } catch { /* private mode */ }
    render(`${topbar()}<div class="scroll as-scroll" id="as-scroll"><section class="screen assistant">
        <div class="as-head"><div><div class="eyebrow">Assistant</div><h2>Ask TrustLens</h2></div>
          <button class="btn secondary btn-sm" id="as-new">${I.plus}<span>New chat</span></button></div>
        <p class="lede">Start an investigation, find an old one, or ask about a result. It only uses what TrustLens has
          stored for you. It never answers from its own memory.</p>
        <ol class="as-log" id="as-log" aria-live="polite"></ol>
        <div class="chat-suggest" id="as-suggest">${AS_SUGGEST.map((s) => `<button class="chip" data-say="${esc(s)}">${esc(s)}</button>`).join("")}</div>
      </section></div>
      <form class="as-composer" id="as-form" autocomplete="off">
        <label class="sr-only" for="as-q">Message the assistant</label>
        <textarea id="as-q" rows="1" maxlength="2000" placeholder="Ask TrustLens something"></textarea>
        <button class="btn chat-send" type="submit" aria-label="Send">${I.arrow}</button>
      </form>${tabbar("assistant")}`);
    const log = $app.querySelector("#as-log"), form = $app.querySelector("#as-form"), q = $app.querySelector("#as-q");
    const scroller = $app.querySelector("#as-scroll"), suggest = $app.querySelector("#as-suggest");
    const toBottom = () => scroller.scrollTo({ top: scroller.scrollHeight, behavior: "smooth" });
    const alive = () => log.isConnected && /^#\/assistant/.test(location.hash);
    let busy = false;

    const setConv = (id) => { convId = id; try { id ? localStorage.setItem(AS_KEY(), id) : localStorage.removeItem(AS_KEY()); } catch { /* private */ } };
    const append = (html) => { log.insertAdjacentHTML("beforeend", html); suggest.hidden = true; startPolls(); toBottom(); };

    // Progress cards refresh themselves from the stored investigation until it is done. One loop per investigation,
    // however many cards show it; a deleted or foreign investigation (404) stops the loop.
    const polling = new Set();
    function startPolls() {
      log.querySelectorAll(".as-progress[data-poll]").forEach((el) => {
        const id = el.dataset.poll;
        if (polling.has(id)) return;
        polling.add(id);
        const cards = () => [...log.querySelectorAll(".as-progress[data-poll]")].filter((x) => x.dataset.poll === id);
        const tick = async (wait) => {
          await new Promise((r) => setTimeout(r, wait));
          if (!alive() || !cards().length) { polling.delete(id); return; }
          let b;
          try { b = (await backend.assistantCard(id)).blocks?.[0]; }
          catch (e) {
            if (e.status === 404) {
              polling.delete(id);
              cards().forEach((x) => { x.querySelector(".as-meta").textContent = "This investigation is no longer available."; x.removeAttribute("data-poll"); });
              return;
            }
            return tick(Math.min(wait * 2, 15000));
          }
          if (!b) { polling.delete(id); return; }
          cards().forEach((x) => { x.parentElement.innerHTML = blockHtml(b); });
          if (b.type === "investigation_progress") return tick(Number(b.poll_after_ms) || 3000);
          polling.delete(id);
        };
        tick(Number(el.dataset.pollMs) || 3000);
      });
    }

    // `gen` changes when the person starts a new chat; a reply that arrives for the old one is dropped.
    let gen = 0;
    const setBusy = (on) => { busy = on; form.classList.toggle("busy", on); };
    function errorText(e) {
      if (e.status === 404 && /chat is not available/.test(e.message)) return "The assistant is turned off on this server.";
      if (e.status === 404 && /conversation/.test(e.message)) return "That chat was not found. Start a new one.";
      if (e.status === 429) return e.message === "too many messages" ? "You're sending messages quickly. Wait a moment and try again." : e.message;
      if (e.status >= 400 && e.status < 500 && e.message) return e.message.replace(/^./, (c) => c.toUpperCase()).replace(/([^.])$/, "$1.");
      return e.name === "AbortError" ? "The assistant took too long to answer." : "The assistant is unavailable right now.";
    }

    async function turn({ message, action }) {
      if (busy) return;
      setBusy(true);
      const mine = gen;
      // An older failed turn can no longer be retried: its reply would arrive out of order.
      log.querySelectorAll(".as-retry").forEach((btn) => { btn.outerHTML = `<small class="as-note">Not sent.</small>`; });
      if (message) append(assistantBubble({ role: "user", text: message }));
      const key = crypto.randomUUID();   // a retry reuses it, so the backend replays the stored reply, not the turn
      log.insertAdjacentHTML("beforeend", `<li class="as-msg as-bot"><div class="as-bubble"><p class="typing">Thinking…</p></div></li>`);
      const wait = log.lastElementChild;
      toBottom();
      const send = async () => {
        try {
          const r = await backend.assistantSend({ conversationId: convId, message, action, key });
          if (mine !== gen) return;
          wait.remove();
          setConv(r.conversation_id);
          append(assistantBubble(r.message));
          if (r.degraded) append(`<li class="as-msg as-bot"><p class="as-note">The assistant's language model isn't available right now. You can still start an investigation from Home.</p></li>`);
        } catch (e) {
          if (mine !== gen) return;
          if (e.status === 404 && /conversation/.test(e.message)) setConv(null);
          const retryable = !(e.status >= 400 && e.status < 500) || e.status === 429;
          wait.innerHTML = `<div class="as-bubble"><p class="chat-err">${esc(errorText(e))}</p>${retryable ? `<button class="chip as-retry">Try again</button>` : ""}</div>`;
          const retry = wait.querySelector(".as-retry");
          if (retry) retry.onclick = () => {
            if (busy || mine !== gen) return;
            setBusy(true);
            wait.innerHTML = `<div class="as-bubble"><p class="typing">Thinking…</p></div>`;
            send();
          };
        } finally { if (mine === gen) setBusy(false); }
      };
      await send();
    }

    form.onsubmit = (e) => {
      e.preventDefault();
      const text = q.value.trim();
      if (!text || busy) return;
      q.value = ""; q.style.height = "";
      turn({ message: text });
    };
    q.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); } });
    q.addEventListener("input", () => { q.style.height = ""; q.style.height = `${Math.min(q.scrollHeight, 140)}px`; });
    $app.querySelector(".assistant").addEventListener("click", (e) => {
      const say = e.target.closest("[data-say]");
      if (say) return turn({ message: say.dataset.say });
      const a = e.target.closest("[data-act]");
      if (!a) return;
      const type = a.dataset.act, inv = a.dataset.inv;
      if (type === "OPEN_REPORT" && inv) return go(`#/report/${encodeURIComponent(inv)}`);
      if (type === "OPEN_NEW_INVESTIGATION") return go("#/");
      if (inv) turn({ action: { type, investigation_id: inv } });
    });
    $app.querySelector("#as-new").onclick = () => {
      gen += 1; setBusy(false); setConv(null);
      log.innerHTML = ""; suggest.hidden = false; q.focus();
    };

    // Reopen the last conversation, if there is one. Sending waits until it is drawn, so nothing lands above it.
    if (convId) {
      const mine = gen;
      setBusy(true);
      log.innerHTML = `<li class="as-msg as-bot"><p class="as-note">Loading your last chat…</p></li>`;
      suggest.hidden = true;
      try {
        const { messages } = await backend.assistantConversation(convId);
        if (!alive() || mine !== gen) return;
        log.innerHTML = "";
        if (messages?.length) append(messages.map(assistantBubble).join("")); else suggest.hidden = false;
      } catch (e) {
        if (mine !== gen) return;
        log.innerHTML = "";
        suggest.hidden = false;
        if (e.status === 404) setConv(null);
        else log.innerHTML = `<li class="as-msg as-bot"><p class="as-note">Your last chat couldn't be loaded. You can start a new one.</p></li>`;
      } finally { if (mine === gen) setBusy(false); }
    }
  }

  const routes = [
    [/^#\/assistant$/, assistant],
    [/^#?\/?$/, home], [/^#\/upload$/, upload], [/^#\/progress\/([^/]+)$/, progress],
    [/^#\/report\/([^/]+)$/, report], [/^#\/evidence\/([^/]+)$/, evidence], [/^#\/summary\/([^/]+)$/, summary],
    [/^#\/complete\/([^/]+)$/, complete], [/^#\/reports$/, reports], [/^#\/settings$/, settings],
    [/^#\/account\/profile$/, profile], [/^#\/account\/security$/, security], [/^#\/account\/notifications$/, notifications],
    [/^#\/account\/help$/, help], [/^#\/account\/settings$/, settings],
  ];
  async function route() {
    clearTimeout(pollTimer);
    markSidebar();
    for (const [re, fn] of routes) {
      const m = location.hash.match(re);
      if (m) {
        try { await fn(m[1]); } catch (e) {
          render(`${topbar({ back: "#/" })}<div class="scroll"><div class="empty">${esc(e.message)}</div></div>`);
        }
        return;
      }
    }
    go("#/");
  }
  document.addEventListener("click", (e) => {
    const t = e.target.closest("[data-go],[data-back],[data-menu]");
    if (!t) return;
    if (t.dataset.menu !== undefined) return drawer();
    go(t.dataset.go || t.dataset.back);
  });
  window.addEventListener("hashchange", route);
  mountSidebar();
  window.addEventListener("resize", () => { if (layoutSlider) layoutSlider(); });
  const clock = document.getElementById("clock");
  const setClock = () => { clock.textContent = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }).replace(/\s?[AP]M/i, ""); };
  setClock(); setInterval(setClock, 30000);
  route();
})();
