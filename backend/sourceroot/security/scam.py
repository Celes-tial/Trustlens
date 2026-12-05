"""Scam patterns in visible text, deterministically. No model, no network, no score.

Each pattern is a short, named, readable rule; a hit becomes a ``SecuritySignal`` that quotes the words that
triggered it. One weak phrase is never a finding: "urgent" is a weak signal that on its own leaves the risk LOW, and
the risk level only rises when independent kinds of evidence agree (``aggregate.py``).

Three guards keep a rule from firing on the wrong text:

* a request pattern ("send me your password") does not fire when it is negated ("never send your password");
* text that warns about scams (a news item, a fact-check) has its content signals stepped down one level, because a
  warning is not the scam it describes;
* a well-known person's name raises a signal only next to an offer or a pitch, and not at all when the post is
  that person's own account speaking.

The text is read as given. OCR text can be wrong, so a signal read from a low-confidence line is capped at
"moderate" and carries the confidence.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from sourceroot.security.brands import BRANDS, PEOPLE, Identity
from sourceroot.security.models import (
    ClaimedIdentity,
    ScamAnalysis,
    SecuritySignal,
    UrlAnalysis,
    make_signal,
)
from sourceroot.security.qr import wallet_shape

MAX_TEXT_CHARS = 60_000
OCR_LOW_CONFIDENCE = 0.6
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"), None)
_FLAGS = re.IGNORECASE

_CRYPTO = r"(?:bitcoin|btc|ethereum|eth|ether|usdt|usdc|tether|crypto(?:currency|currencies)?|bnb|solana|doge(?:coin)?|xrp|ripple|litecoin|ltc|tokens?|coins?)"
_AMOUNT = r"\d+(?:[.,]\d+)?"


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, _FLAGS)


@dataclass(frozen=True)
class Rule:
    code: str
    pattern: re.Pattern[str]
    detail: str
    request: bool = False                       # a request aimed at the reader: negation ("never send ...") cancels it
    needs: re.Pattern[str] | None = None        # context that must also appear in the same text
    window: int = 0                             # ... within this many characters of the match (0 = anywhere in the text)


RULES: tuple[Rule, ...] = (
    Rule("CRYPTO_GIVEAWAY",
         _rx(r"\b(?:giv(?:e|ing)\s*-?away|giveaway|air-?drop|free\s+(?:btc|bitcoin|eth|ethereum|crypto|tokens?|coins?|usdt)|"
             r"(?:giving|handing|sending)\s+(?:out|away)\s+(?:free\s+)?(?:\w+\s+){0,3}?" + _CRYPTO + r")\b"),
         "a cryptocurrency giveaway", needs=_rx(r"\b" + _CRYPTO + r"\b"), window=240),
    Rule("DOUBLE_YOUR_CRYPTO",
         _rx(r"\b(?:double|triple|multiply|10x|x10|2x|5x|100x)\s+(?:your\s+)?(?:\w+\s+){0,2}?(?:" + _CRYPTO + r"|money|funds|investment|deposit)\b"),
         "promises to multiply what you send"),
    Rule("SEED_PHRASE_REQUEST",
         _rx(r"\b(?:seed\s*phrase|recovery\s*phrase|secret\s*recovery|mnemonic|(?:12|24|twelve|twenty[- ]four)[- ]words?|private\s*key|wallet\s*(?:key|phrase))\b"),
         "asks for a wallet recovery phrase or private key",
         request=True, needs=_rx(r"\b(?:enter|provide|send|share|submit|import|type|paste|confirm|verify|connect|validate|sync|restore|give)\b"), window=90),
    Rule("PASSWORD_REQUEST",
         _rx(r"\b(?:enter|provide|send|share|reply\s+with|confirm|type|submit|give\s+(?:me|us))\s+(?:me\s+|us\s+)?(?:your\s+)?(?:current\s+|account\s+|login\s+)?(?:password|passcode|passphrase|passwd|pin(?:\s+code)?)\b"),
         "asks for a password or PIN", request=True),
    Rule("MFA_CODE_REQUEST",
         _rx(r"\b(?:send|share|read|give|tell|provide|reply\s+with|enter|forward|confirm)\s+(?:me\s+|us\s+|them\s+)?(?:the\s+|your\s+)?"
             r"(?:(?:\d|six|four|eight)[- ]digit\s+)?(?:verification|security|confirmation|authentication|one[- ]time|otp|2fa|mfa|sms|login|digit)\s*(?:code|otp|passcode|pin)\b"),
         "asks for a one-time or verification code", request=True),
    Rule("GIFT_CARD_PAYMENT",
         _rx(r"\b(?:gift\s*cards?|itunes\s+cards?|google\s*play\s+cards?|steam\s+cards?|prepaid\s+cards?|vanilla\s+card)\b"),
         "asks to pay with gift cards", request=True,
         needs=_rx(r"\b(?:buy|purchase|pay|send|scratch|read\s+out|share|provide|photo|codes?)\b"), window=90),
    Rule("REMOTE_ACCESS_REQUEST",
         _rx(r"\b(?:any\s*desk|team\s*viewer|ultra\s*viewer|quick\s*support|remote\s*(?:access|desktop|control|session|support)|screen\s*shar(?:e|ing)|supremo|ammyy|rust\s*desk)\b"),
         "asks to give someone remote access to a device", request=True,
         needs=_rx(r"\b(?:install|download|open|allow|grant|give|enable|start|connect|run)\b"), window=90),
    Rule("CRYPTO_WALLET_REQUEST",
         _rx(r"\b(?:send|transfer|deposit|donate|pay)\b[^.\n]{0,80}\b(?:to|at)\s+(?:the\s+|this\s+|our\s+|my\s+)?(?:following\s+)?(?:wallet|address|account)\b"),
         "asks to send cryptocurrency to a wallet", request=True, needs=_rx(r"\b" + _CRYPTO + r"\b")),
    Rule("PRIZE_REQUIRES_PAYMENT",
         _rx(r"\b(?:won|winner|prize|reward|lottery|inheritance|grant|winnings)\b[^.\n]{0,100}\b(?:pay|fee|fees|tax|taxes|deposit|processing)\b"),
         "a prize or reward that needs a payment first", request=True),
    Rule("ADVANCE_PAYMENT",
         _rx(r"\b(?:pay|send|transfer|deposit)\b[^.\n]{0,40}\b(?:fee|fees|tax|taxes|duty|duties|insurance|processing|clearance|release)\b[^.\n]{0,60}\b(?:to\s+(?:receive|release|unlock|claim|get|collect)|before|in\s+order\s+to)\b"),
         "asks for a fee before something is released", request=True),
    Rule("CREDENTIAL_REQUEST",
         _rx(r"\b(?:log\s*in|sign\s*in|verify|confirm|validate|re-?activate|unlock|restore|secure)\s+(?:to\s+)?(?:your\s+)?(?:\w+\s+){0,2}?(?:account|identity|login|credentials|details|information|profile|wallet|payment|billing)\b"),
         "asks you to log in or verify an account", request=True,
         needs=_rx(r"\b(?:click|tap|follow|visit|use\s+the\s+link|below|here|https?://|now|immediately|today)\b"), window=160),
    Rule("CREDENTIAL_REQUEST",
         _rx(r"\b(?:verify|confirm|validate|update|log\s*in|sign\s*in)\s+(?:now|immediately|here|below|today)\b"),
         "presses you to verify or log in now", request=True),
    Rule("ACCOUNT_SUSPENSION_PRESSURE",
         _rx(r"\b(?:account|access|profile|wallet|card|service)\b[^.\n]{0,40}\b(?:suspend\w*|clos(?:ed|ure|ing)|lock(?:ed)?|disabl\w+|terminat\w+|restrict\w+|deactivat\w+|compromis\w+)\b|"
             r"\b(?:suspended|locked|disabled|restricted|deactivated|terminated)\s+(?:your\s+)?(?:account|access)\b|\bunauthori[sz]ed\s+(?:activity|access|sign-?in|login)\b|\bsuspicious\s+(?:activity|sign-?in|login)\b"),
         "threatens to suspend or close an account"),
    Rule("GUARANTEED_RETURN",
         _rx(r"\bguarantee[sd]?\b[^.\n]{0,40}\b(?:returns?|profits?|income|payouts?|paybacks?|win|earnings?)\b|\brisk[- ]?free\b|\b100\s*%\s*(?:return|profit|safe|guaranteed|legit)\b|\b(?:no|zero)\s+risk\b"),
         "promises a guaranteed return"),
    Rule("UNREALISTIC_REWARD",
         _rx(r"\byou(?:'ve|\s+have)\s+(?:won|been\s+selected)\b|\bcongratulations\b[^.\n]{0,40}\b(?:won|winner|selected)\b|\blucky\s+winner\b|\bclaim\s+your\s+(?:prize|reward|gift|bonus|winnings)\b"),
         "tells you that you won something"),
    Rule("URGENCY",
         _rx(r"\b(?:act\s+(?:now|fast|quickly)|right\s+away|urgent(?:ly)?|asap|hurry|don'?t\s+(?:wait|delay|miss)|last\s+chance|final\s+(?:notice|warning|reminder)|"
             r"expires?\s+(?:in|today|soon|tonight)|(?:offer|deal|giveaway|promotion|bonus|reward|sale)\s+(?:ends?|expires?|closes?)\s+(?:in|at|on|today|soon|tonight)|"
             r"(?:within|in)\s+(?:the\s+next\s+)?(?:\d+|one|two|three|five|ten|fifteen|thirty)\s+(?:minutes?|mins?|hours?)|only\s+\d+\s+(?:left|spots?|slots?|hours?|minutes?)|limited\s+time|immediately)\b"),
         "pressure to act quickly"),
    Rule("JOB_PAYMENT_SCAM",
         _rx(r"\b(?:job|position|hiring|employment|recruit\w*|work\s+from\s+home|remote\s+work|vacanc\w+)\b[^.\n]{0,150}\b(?:pay|deposit|purchase|buy|send)\b[^.\n]{0,60}\b(?:equipment|training|kit|registration|laptop|software|uniform|background\s+check|onboarding|starter)\b"),
         "a job that asks you to pay first", request=True),
    Rule("INVOICE_PAYMENT_SCAM",
         _rx(r"\b(?:new|updated|changed|different)\s+(?:bank|banking|account|wire|payment)\s+(?:details|information|instructions|account)\b"),
         "new payment details for an invoice", request=True),
    Rule("ROMANCE_PAYMENT_SIGNAL",
         _rx(r"\b(?:my\s+(?:love|darling|dear|sweetheart)|i\s+love\s+you|i\s+miss\s+you)\b[^.\n]{0,200}\b(?:send|need|help)\b[^.\n]{0,60}\b(?:money|funds|cash|gift\s*cards?|bitcoin|crypto|ticket|flight|visa|medical|hospital|customs)\b"),
         "an affectionate message that asks for money", request=True),
    Rule("SUPPORT_TECH_SCAM",
         _rx(r"\byour\s+(?:computer|pc|device|system|windows|mac)\b[^.\n]{0,40}\b(?:infected|hacked|compromised|virus|malware|at\s+risk|locked|blocked)\b|\b(?:virus|malware|trojan|security|system)\s+(?:alert|warning|detected|infection)\b"),
         "a fake security alert", needs=_rx(r"\b(?:call|dial|contact|phone)\b[^.\n]{0,40}(?:\+?\d[\d\s().-]{6,}|support|helpline|toll[- ]free|technician)"), window=400),
)

# A cheap pre-check per rule: the lower-cased text must contain one of these substrings before the (more costly) pattern is
# tried. Each list holds a literal that EVERY branch of its pattern needs, so skipping never hides a match; it only keeps
# a long, ordinary page from running thirty patterns that cannot match it.
_HINTS: dict[str, tuple[str, ...]] = {
    "CRYPTO_GIVEAWAY": ("giveaway", "give away", "giving away", "giving out", "handing out", "sending out", "giv", "airdrop", "air-drop", "free "),
    "DOUBLE_YOUR_CRYPTO": ("double", "triple", "multiply", "10x", "x10", "2x", "5x", "100x"),
    "SEED_PHRASE_REQUEST": ("seed", "recovery phrase", "secret recovery", "mnemonic", "word", "private key", "wallet"),
    "PASSWORD_REQUEST": ("password", "passcode", "passphrase", "passwd", "pin"),
    "MFA_CODE_REQUEST": ("code", "otp", "passcode", "pin"),
    "GIFT_CARD_PAYMENT": ("gift", "itunes", "google play", "steam", "prepaid", "vanilla"),
    "REMOTE_ACCESS_REQUEST": ("desk", "viewer", "quick support", "remote", "screen shar", "supremo", "ammyy"),
    "CRYPTO_WALLET_REQUEST": ("wallet", "address", "account"),
    "PRIZE_REQUIRES_PAYMENT": ("won", "winner", "prize", "reward", "lottery", "inheritance", "grant", "winnings"),
    "ADVANCE_PAYMENT": ("fee", "tax", "dut", "insurance", "processing", "clearance", "release"),
    "CREDENTIAL_REQUEST": ("verify", "confirm", "validate", "log in", "login", "log on", "sign in", "signin", "activate", "unlock", "restore", "secure", "update"),
    "ACCOUNT_SUSPENSION_PRESSURE": ("suspen", "clos", "lock", "disabl", "terminat", "restrict", "deactivat", "compromis", "unauthori", "suspicious"),
    "GUARANTEED_RETURN": ("guarantee", "risk-free", "risk free", "100", "no risk", "zero risk", "risk"),
    "UNREALISTIC_REWARD": ("won", "selected", "congratulations", "lucky winner", "claim your"),
    "URGENCY": ("act ", "right away", "urgent", "asap", "hurry", "don't", "dont", "last chance", "final ", "expire", "ends", "end in", "closes", "within", "in ", "only ", "limited time", "immediately"),
    "JOB_PAYMENT_SCAM": ("job", "position", "hiring", "employment", "recruit", "work from home", "remote work", "vacanc"),
    "INVOICE_PAYMENT_SCAM": ("bank", "banking", "wire", "payment", "account"),
    "ROMANCE_PAYMENT_SIGNAL": ("my love", "darling", "my dear", "sweetheart", "i love you", "i miss you"),
    "SUPPORT_TECH_SCAM": ("your computer", "your pc", "your device", "your system", "your windows", "your mac", "alert", "warning", "detected", "infection", "virus", "malware", "trojan"),
}
_AWARENESS_HINTS = ("scam", "fraud", "phishing", "beware", "don't fall", "dont fall", "con art", "fact-check", "fact check", "factcheck",
                    "debunk", "hoax", "stay safe", "how to ", "reported to", "warns", "warning")

_NEGATION = _rx(r"\b(?:never|don'?t|do\s+not|dont|won'?t|will\s+not|not|no\s+one|nobody|without|avoid|stop|beware\s+of|no\s+legitimate)\b")
_AWARENESS = _rx(
    r"\b(?:scammers?|fraudsters?|con\s*artists?|phishing|beware\s+of|don'?t\s+fall\s+for|is\s+a\s+scam|are\s+scams|"
    r"scam\s+alert|fraud\s+alert|fake\s+giveaways?|fact[- ]?check|debunk\w*|hoax|stay\s+safe|how\s+to\s+(?:spot|avoid|recognise|recognize)|"
    r"reported\s+to\s+(?:the\s+)?(?:ftc|police|fbi)|warns?\s+(?:of|about|against)|warning\s+(?:of|about|against))\b")
_DENIAL = _rx(r"\b(?:not\s+a\s+scam|no\s+scam|100\s*%\s*legit|legit(?:imate)?\s+giveaway|real\s+giveaway|not\s+fake|totally\s+real|proof\s+of\s+payment)\b")
# Wording that makes a famous name an *offer*: a giveaway, a doubling, a donation drive, a prize. A bare mention,
# or a news item about the person's business, does not contain these.
_PROMO = _rx(
    r"\b(?:giv(?:e|es|ing)\s*-?away|giveaways?|giving\s+out|handing\s+out|air-?drops?|double\s+your|triple\s+your|"
    r"donat(?:e|es|ing|ion)\w*|bonus|presale|prizes?|winners?|"
    r"free\s+(?:btc|bitcoin|eth|ethereum|crypto|tokens?|coins?|usdt|money|cash|tesla|car|iphone))\b")

_MULTIPLIER = _rx(
    r"\b(?:send|transfer|deposit|pay)\s+(?:us\s+|me\s+)?(" + _AMOUNT + r")\s*(" + _CRYPTO + r")?[^.\n]{0,60}?"
    r"\b(?:receive|get|recieve|win|earn|back|return(?:ed)?)\s+(?:back\s+)?(" + _AMOUNT + r")\s*(" + _CRYPTO + r")?")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@([A-Za-z0-9.-]{1,255}\.[A-Za-z]{2,24})")
_PHONE = re.compile(r"(?<![\w.])(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)[\s.-]?)?\d{2,4}[\s.-]\d{3,4}[\s.-]\d{3,5}(?![\w.])")
_SENDER = re.compile(r"(?im)^\s*(?:from|sender)\s*:\s*([^<\n]{2,60}?)\s*(?:<([^>\n]+)>)?\s*$")
_AMOUNTS = re.compile(r"(?:[$€£]\s?\d[\d,]*(?:\.\d+)?|\b\d+(?:\.\d+)?\s*(?:btc|eth|usdt|bitcoin|ethereum)\b)", re.I)
_WALLET_TOKENS = re.compile(r"\b(?:0x[0-9a-fA-F]{40}|(?:bc1|tb1)[ac-hj-np-z02-9]{11,71}|[13][a-km-zA-HJ-NP-Z1-9]{25,34})\b")


def normalize_text(text: str | None) -> str:
    """NFKC, zero-width characters removed, whitespace collapsed, bounded."""
    cleaned = unicodedata.normalize("NFKC", (text or "")[: MAX_TEXT_CHARS * 2]).translate(_ZERO_WIDTH)
    return re.sub(r"[ \t\r\f\v]+", " ", cleaned)[:MAX_TEXT_CHARS]


def _negated(text: str, start: int) -> bool:
    window = re.split(r"[.!?\n]", text[max(0, start - 50):start])[-1]
    return bool(_NEGATION.search(window))


def _snippet(text: str, start: int, end: int) -> str:
    return " ".join(text[max(0, start):end].split())[:160]


@dataclass
class TextSegment:
    """A piece of visible text and where it came from (post_text, ocr, transcript, page, caption ...)."""

    source: str
    text: str
    confidence: float | None = None             # how sure the reading of this text was (OCR), or None when exact
    location: str | None = None


@dataclass
class TextResult:
    signals: list[SecuritySignal] = field(default_factory=list)
    analysis: ScamAnalysis = field(default_factory=ScamAnalysis)


def _cap(strength: str, confidence: float | None) -> str:
    if confidence is not None and confidence < OCR_LOW_CONFIDENCE and strength in {"strong", "critical"}:
        return "moderate"
    return strength


def _step_down(strength: str, steps: int = 1) -> str:
    for _ in range(max(0, steps)):
        strength = {"critical": "strong", "strong": "moderate", "moderate": "weak"}.get(strength, strength)
    return strength


def _scan_rules(segment: TextSegment, text: str) -> list[SecuritySignal]:
    out: list[SecuritySignal] = []
    seen: set[str] = set()
    lowered = text.lower()
    for rule in RULES:
        if rule.code in seen:
            continue
        hints = _HINTS.get(rule.code)
        if hints and not any(hint in lowered for hint in hints):
            continue
        for match in rule.pattern.finditer(text):
            if rule.request and _negated(text, match.start()):
                continue
            if rule.needs is not None:
                lo, hi = (max(0, match.start() - rule.window), match.end() + rule.window) if rule.window else (0, len(text))
                if not rule.needs.search(text, lo, hi):
                    continue
            seen.add(rule.code)
            out.append(make_signal(
                rule.code, source=segment.source, detail=rule.detail, evidence=_snippet(text, match.start(), match.end()),
                location=segment.location or f"chars {match.start()}-{match.end()}", confidence=segment.confidence,
            ))
            break
    # "Send 0.1 BTC and receive 1 BTC back": a fixed multiple returned for money sent first.
    for match in (_MULTIPLIER.finditer(text) if any(w in lowered for w in ("send", "transfer", "deposit", "pay")) else ()):
        if _negated(text, match.start()):
            continue
        try:
            sent, back = float(match.group(1).replace(",", ".")), float(match.group(3).replace(",", "."))
        except ValueError:
            continue
        if sent > 0 and back >= 2 * sent:
            span = _snippet(text, match.start(), match.end())
            where = segment.location or f"chars {match.start()}-{match.end()}"
            for code, detail in (
                ("SEND_MONEY_FIRST", f"asks you to send {match.group(1)} first"),
                ("UNREALISTIC_RETURN", f"promises {back / sent:g} times what you send"),
                ("GUARANTEED_RETURN", "promises a fixed amount back"),
            ):
                if code not in seen:
                    seen.add(code)
                    out.append(make_signal(code, source=segment.source, detail=detail, evidence=span, location=where,
                                           confidence=segment.confidence))
            break
    if "SEND_MONEY_FIRST" not in seen and ("first" in lowered or "before" in lowered):
        for match in re.finditer(r"\b(?:first|before)\s+(?:you\s+)?(?:send|pay|deposit|transfer)\b", text, _FLAGS):
            if not _negated(text, match.start()):
                seen.add("SEND_MONEY_FIRST")
                out.append(make_signal("SEND_MONEY_FIRST", source=segment.source, detail="asks you to pay before anything arrives",
                                       evidence=_snippet(text, match.start(), match.end() + 40),
                                       location=segment.location or f"chars {match.start()}-{match.end()}", confidence=segment.confidence))
                break
    return out


# --- identity ----------------------------------------------------------------------------------------------------------


def _name_pattern(identity: Identity) -> re.Pattern[str]:
    names = sorted({identity.name.lower(), *identity.aliases}, key=len, reverse=True)
    return re.compile(r"(?<![\w@])@?(?:" + "|".join(re.escape(n) for n in names) + r")(?![\w])", _FLAGS)


_CLAIM_SUFFIX = (r"(?:security|support|team|service|services|account|accounts|billing|notifications?|alerts?|helpdesk|help\s+desk|"
                 r"customer\s+(?:care|service|support)|compliance|fraud|risk|verification|no[- ]?reply|admin|official|payments?|rewards|recruitment)")
_NAME_PATTERNS: dict[str, re.Pattern[str]] = {}


def _mentioned(identity: Identity, lowered: str) -> bool:
    """A plain substring check, so the (costlier) patterns only run for names that are in the text at all."""
    return identity.name.lower() in lowered or any(alias in lowered for alias in identity.aliases)


def _claims(identity: Identity, text: str) -> str | None:
    """The words by which the text speaks AS this brand, or None when it merely mentions it."""
    name = _NAME_PATTERNS.setdefault(identity.name, _name_pattern(identity))
    nm = name.pattern
    patterns = (
        rf"(?:^|\n|\bfrom\s*:?\s*|\bsender\s*:?\s*)\s*(?:{nm})\s+{_CLAIM_SUFFIX}\b",
        rf"\b(?:{nm})\s+{_CLAIM_SUFFIX}\b",
        rf"\b(?:your|the)\s+(?:{nm})\s+(?:account|id|wallet|order|package|delivery|subscription|payment|password|profile|membership|device|storage|mailbox|email|card)\b",
        rf"\b(?:we(?:'re|\s+are)|this\s+is|i(?:'m|\s+am)|here\s+is|official)\s+(?:the\s+|an\s+)?(?:official\s+)?(?:{nm})\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text, _FLAGS)
        if match:
            return _snippet(text, match.start(), match.end())
    return None


def _person_mention(identity: Identity, text: str, author_handle: str | None) -> str | None:
    """A well-known person named next to an offer or pitch. A bare name is not a signal, and neither is the person's
    own account speaking."""
    handle = (author_handle or "").lower().lstrip("@")
    own = {alias.replace(" ", "") for alias in identity.aliases} | {identity.name.lower().replace(" ", "")}
    if handle and handle in own:
        return None
    name = _NAME_PATTERNS.setdefault(identity.name, _name_pattern(identity))
    for match in name.finditer(text):
        window = text[max(0, match.start() - 160):match.end() + 160]
        if _PROMO.search(window):
            return _snippet(text, match.start(), match.end())
    return None


def find_claimed_identities(text: str, *, author_handle: str | None = None) -> list[tuple[ClaimedIdentity, str]]:
    found: list[tuple[ClaimedIdentity, str]] = []
    lowered = text.lower()
    for identity in BRANDS:
        words = _claims(identity, text) if _mentioned(identity, lowered) else None
        if words:
            found.append((ClaimedIdentity(name=identity.name, kind="organization" if identity.kind == "organization" else "brand",
                                          official_domains=list(identity.domains), evidence=words), "claim"))
    for identity in PEOPLE:
        words = _person_mention(identity, text, author_handle) if _mentioned(identity, lowered) else None
        if words:
            found.append((ClaimedIdentity(name=identity.name, kind="person", official_domains=list(identity.domains),
                                          evidence=words), "person"))
    return found


def _message_fields(text: str) -> dict[str, list[str]]:
    fields: dict[str, list[str]] = {}
    # Addresses and numbers are read from the text WITHOUT its links: "https://user:secret@host" is a URL carrying a
    # password, not a sender address, and must never be copied into a result.
    text = re.sub(r"\b[a-z][a-z0-9+.-]{0,20}://\S+", " ", text, flags=re.I)

    def put(key: str, values: list[str], limit: int = 5) -> None:
        unique = list(dict.fromkeys(v.strip() for v in values if v and v.strip()))[:limit]
        if unique:
            fields[key] = unique

    senders = _SENDER.findall(text)
    put("sender_name", [name for name, _ in senders])
    put("sender_address", [addr for _, addr in senders if addr] or [m.group(0) for m in _EMAIL.finditer(text)][:3])
    put("phone_numbers", _PHONE.findall(text)[:5])
    put("wallet_like", [w for w in _WALLET_TOKENS.findall(text) if wallet_shape(w)][:5])
    put("payment_amounts", _AMOUNTS.findall(text)[:5])
    return fields


def _registrable_of(url: UrlAnalysis) -> str | None:
    return url.registrable_domain


# --- the entry point ---------------------------------------------------------------------------------------------------


def analyze_text(
    segments: list[TextSegment], *, urls: list[UrlAnalysis] | None = None, author_handle: str | None = None,
) -> TextResult:
    """Scam-pattern signals for the visible text, plus who it claims to be and where it points."""
    urls = urls or []
    result = TextResult()
    scanned: list[str] = []
    chars = 0
    per_segment: list[tuple[TextSegment, str]] = []
    for segment in segments:
        text = normalize_text(segment.text)
        if not text.strip():
            continue
        per_segment.append((segment, text))
        chars += len(text)
        if segment.source not in scanned:
            scanned.append(segment.source)
    if not per_segment:
        result.analysis = ScamAnalysis(sources_scanned=scanned, text_chars=0)
        return result

    whole = "\n".join(text for _, text in per_segment)
    # Two or more distinct "this is about scams" cues (a warning from an agency AND talk of scammers) mean the text is
    # about the scam, not an instance of it: two steps down. One cue is weaker evidence: one step.
    lowered_whole = whole.lower()
    cues = {m.group(0).lower() for m in _AWARENESS.finditer(whole)} if any(h in lowered_whole for h in _AWARENESS_HINTS) else set()
    awareness = bool(cues) and not _DENIAL.search(whole)
    steps = 2 if len(cues) >= 2 else 1
    for segment, text in per_segment:
        for signal in _scan_rules(segment, text):
            strength = _cap(signal.strength, segment.confidence)
            if awareness:
                strength = _step_down(strength, steps)
            result.signals.append(signal.model_copy(update={"strength": strength}))

    present = {s.code for s in result.signals}
    claims: list[ClaimedIdentity] = []
    mismatch = False
    observed = list(dict.fromkeys(d for d in (_registrable_of(u) for u in urls) if d))
    # sender addresses are domains the message shows, so they are observed too
    fields = _message_fields(whole)
    for address in fields.get("sender_address", []):
        domain = address.rsplit("@", 1)[-1].lower() if "@" in address else None
        if domain and domain not in observed:
            observed.append(domain)

    ask_signals = {"CREDENTIAL_REQUEST", "PASSWORD_REQUEST", "MFA_CODE_REQUEST", "SEED_PHRASE_REQUEST", "CRYPTO_WALLET_REQUEST",
                   "SEND_MONEY_FIRST", "ADVANCE_PAYMENT", "PRIZE_REQUIRES_PAYMENT", "GIFT_CARD_PAYMENT", "ACCOUNT_SUSPENSION_PRESSURE"}
    asks = bool(present & ask_signals) or any(
        s.code in {"SUSPICIOUS_LOGIN_PATH", "LOOKALIKE_DOMAIN", "CONFUSABLE_DOMAIN"} for u in urls for s in u.signals
    )
    promo_scam = bool(present & {"CRYPTO_GIVEAWAY", "SEND_MONEY_FIRST", "ADVANCE_PAYMENT", "PRIZE_REQUIRES_PAYMENT", "DOUBLE_YOUR_CRYPTO",
                                 "CRYPTO_WALLET_REQUEST", "UNREALISTIC_RETURN"})
    identity_signals: list[SecuritySignal] = []
    for claimed, kind in find_claimed_identities(whole, author_handle=author_handle):
        claims.append(claimed)
        official = next((i for i in (*BRANDS, *PEOPLE) if i.name == claimed.name), None)
        non_official = [d for d in observed if official is not None and not official.owns(d)]
        if kind == "claim":
            code = "IMPERSONATION_SIGNAL"
            strength = _step_down("moderate", steps) if awareness else "moderate"
            identity_signals.append(make_signal(code, source="post_text", detail=f"the text speaks as {claimed.name}",
                                                evidence=claimed.evidence, strength=strength))
            if non_official and asks and not awareness:
                mismatch = True
                identity_signals.append(make_signal(
                    "IDENTITY_DOMAIN_MISMATCH", source="post_text",
                    detail=f"speaks as {claimed.name} but points to {non_official[0]}, which is not one of its domains",
                    evidence=non_official[0]))
        else:
            strength = "weak" if awareness else "moderate"
            identity_signals.append(make_signal("PUBLIC_FIGURE_IMPERSONATION", source="post_text",
                                                detail=f"{claimed.name} is named next to an offer", evidence=claimed.evidence,
                                                strength=strength))
            neutral = [d for d in non_official if not d.endswith((".gov", ".edu", ".mil")) and ".gov." not in d]
            if neutral and promo_scam and not awareness:
                mismatch = True
                identity_signals.append(make_signal(
                    "SUSPICIOUS_EXTERNAL_DESTINATION", source="post_text",
                    detail=f"an offer attributed to {claimed.name} leads to {neutral[0]}, which is not one of their sites",
                    evidence=neutral[0]))
    result.signals.extend(identity_signals)
    # One signal per (code, source): the same phrase read twice (post text and image text) is two sources, not two hits.
    result.signals = list({(s.code, s.source): s for s in result.signals}.values())

    wallets = [w for w in _WALLET_TOKENS.findall(whole) if wallet_shape(w)]
    if wallets and (re.search(r"\b" + _CRYPTO + r"\b", whole, _FLAGS)):
        result.signals.append(make_signal(
            "CRYPTO_WALLET_ADDRESS", source="post_text", detail="a wallet-like address appears in the text",
            evidence=wallets[0][:12] + "…", strength="weak" if awareness else None))
        if "CRYPTO_WALLET_REQUEST" not in present and re.search(r"\b(?:send|transfer|deposit|donate)\b", whole, _FLAGS) and not awareness:
            result.signals.append(make_signal(
                "CRYPTO_WALLET_REQUEST", source="post_text", detail="asks to send cryptocurrency to a wallet address",
                evidence=wallets[0][:12] + "…"))

    result.analysis = ScamAnalysis(
        patterns=list(dict.fromkeys(s.code for s in result.signals if s.layer == "content")),
        claimed_identities=claims, observed_domains=observed[:20], identity_domain_mismatch=mismatch,
        sources_scanned=scanned, text_chars=chars, awareness_context=awareness, message_fields=fields,
    )
    return result
