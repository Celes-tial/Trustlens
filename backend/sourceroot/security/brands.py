"""Names that scams borrow, and the domains that really belong to them.

Used for two deterministic checks: is a host a look-alike of one of these brands, and does a text that claims to be
one of them point somewhere that is not theirs. The list is small on purpose and easy to extend; it is not a
reputation database and a name missing from it just means "not checked", never "safe".
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Identity:
    name: str                                   # the brand or person as shown to the user
    kind: str                                   # brand | organization | person
    domains: tuple[str, ...]                    # registrable domains that really belong to it
    aliases: tuple[str, ...] = ()               # other spellings to look for in text (lower case)
    # google.de, amazon.co.uk: the same label under another country suffix is also theirs.
    cctld: bool = False
    # Brand names (letters only) a host may imitate. Defaults to the name itself.
    host_labels: tuple[str, ...] = field(default=())

    @property
    def labels(self) -> tuple[str, ...]:
        if self.host_labels:
            return self.host_labels
        return tuple(sorted({d.split(".")[0] for d in self.domains if len(d.split(".")[0]) >= 5}))

    def owns(self, registrable: str | None) -> bool:
        if not registrable:
            return False
        host = registrable.lower().rstrip(".")
        if any(host == d or host.endswith("." + d) for d in self.domains):
            return True
        if self.cctld:
            parts = host.split(".")
            for domain in self.domains:
                label = domain.split(".")[0]
                if len(parts) >= 2 and parts[-2] == label and len(parts[-1]) == 2:
                    return True
                if len(parts) >= 3 and parts[-3] == label and parts[-2] in {"co", "com"} and len(parts[-1]) == 2:
                    return True
        return False


def _b(name: str, domains: tuple[str, ...], *aliases: str, cctld: bool = False, kind: str = "brand",
       labels: tuple[str, ...] = ()) -> Identity:
    return Identity(name=name, kind=kind, domains=domains, aliases=tuple(a.lower() for a in aliases), cctld=cctld,
                    host_labels=labels)


BRANDS: tuple[Identity, ...] = (
    _b("Microsoft", ("microsoft.com", "live.com", "office.com", "office365.com", "outlook.com", "microsoftonline.com",
                     "windows.com", "azure.com", "xbox.com", "skype.com", "msn.com", "bing.com", "sharepoint.com",
                     "onedrive.com", "windowsupdate.com", "msft.net"),
       "microsoft 365", "office 365", "onedrive", "azure", "windows security", cctld=True,
       labels=("microsoft", "outlook", "office365", "onedrive", "sharepoint")),
    _b("Apple", ("apple.com", "icloud.com", "me.com"), "apple id", "icloud", "apple support", cctld=True,
       labels=("apple", "icloud")),
    _b("Google", ("google.com", "gmail.com", "youtube.com", "goo.gl", "gstatic.com", "googleapis.com",
                  "googleusercontent.com", "googlevideo.com", "withgoogle.com", "google.org"),
       "gmail", "google account", "google workspace", cctld=True, labels=("google", "gmail", "youtube")),
    _b("PayPal", ("paypal.com", "paypal.me", "paypalobjects.com", "paypal-community.com"), "pay pal", cctld=True,
       labels=("paypal",)),
    _b("Amazon", ("amazon.com", "amzn.to", "amzn.com", "amazonaws.com", "amazon.jobs", "primevideo.com", "audible.com"),
       "amazon prime", "aws", cctld=True, labels=("amazon",)),
    _b("Facebook", ("facebook.com", "fb.com", "fb.me", "messenger.com", "meta.com", "fbcdn.net"),
       "facebook", "messenger", labels=("facebook",)),
    _b("Instagram", ("instagram.com", "cdninstagram.com"), labels=("instagram",)),
    _b("WhatsApp", ("whatsapp.com", "whatsapp.net", "wa.me"), labels=("whatsapp",)),
    _b("Netflix", ("netflix.com", "nflxso.net", "nflximg.net"), labels=("netflix",)),
    _b("X (Twitter)", ("x.com", "twitter.com", "t.co", "twimg.com", "x.ai"), "twitter", "x corp", labels=("twitter",)),
    _b("LinkedIn", ("linkedin.com", "licdn.com", "lnkd.in"), labels=("linkedin",)),
    _b("Telegram", ("telegram.org", "t.me", "telegram.me", "telesco.pe"), labels=("telegram",)),
    _b("Tesla", ("tesla.com", "teslamotors.com"), labels=("tesla",)),
    _b("SpaceX", ("spacex.com",), labels=("spacex",)),
    _b("Coinbase", ("coinbase.com", "cbhq.net"), labels=("coinbase",)),
    _b("Binance", ("binance.com", "binance.us", "binance.org", "binance.me"), labels=("binance",)),
    _b("Kraken", ("kraken.com",), labels=("kraken",)),
    _b("MetaMask", ("metamask.io",), labels=("metamask",)),
    _b("Ledger", ("ledger.com",), "ledger live", labels=("ledger",)),
    _b("Trust Wallet", ("trustwallet.com",), labels=("trustwallet",)),
    _b("Blockchain.com", ("blockchain.com", "blockchain.info"), labels=("blockchain",)),
    _b("OpenAI", ("openai.com", "chatgpt.com"), "chatgpt", labels=("openai", "chatgpt")),
    _b("DHL", ("dhl.com", "dhl.de", "dhl.co.uk"), cctld=True, labels=()),
    _b("FedEx", ("fedex.com",), cctld=True, labels=("fedex",)),
    _b("UPS", ("ups.com",), labels=()),
    _b("USPS", ("usps.com", "usps.gov"), "postal service", labels=("usps",)),
    _b("Bank of America", ("bankofamerica.com", "bofa.com", "ml.com"), "bofa", labels=("bankofamerica",)),
    _b("Chase", ("chase.com", "jpmorganchase.com", "jpmorgan.com"), "jpmorgan", labels=("chase", "jpmorgan")),
    _b("Wells Fargo", ("wellsfargo.com",), labels=("wellsfargo",)),
    _b("Citibank", ("citi.com", "citibank.com", "citigroup.com"), "citi", labels=("citibank",)),
    _b("HSBC", ("hsbc.com", "hsbc.co.uk"), cctld=True, labels=()),
    _b("Barclays", ("barclays.com", "barclays.co.uk"), labels=("barclays",)),
    _b("Santander", ("santander.com", "santander.co.uk", "santanderbank.com"), cctld=True, labels=("santander",)),
    _b("Venmo", ("venmo.com",), labels=("venmo",)),
    _b("Cash App", ("cash.app", "cashapp.com", "square.com", "squareup.com"), "cashapp", labels=("cashapp",)),
    _b("Zelle", ("zellepay.com", "zelle.com"), labels=("zelle",)),
    _b("Stripe", ("stripe.com",), labels=("stripe",)),
    _b("Adobe", ("adobe.com", "adobe.io"), "adobe acrobat", labels=("adobe",)),
    _b("Dropbox", ("dropbox.com", "dropboxusercontent.com"), labels=("dropbox",)),
    _b("DocuSign", ("docusign.com", "docusign.net"), labels=("docusign",)),
    _b("Zoom", ("zoom.us", "zoom.com"), labels=()),
    _b("Steam", ("steampowered.com", "steamcommunity.com", "steamstatic.com"), "steam support", labels=("steampowered", "steamcommunity")),
    _b("Roblox", ("roblox.com",), labels=("roblox",)),
    _b("eBay", ("ebay.com", "ebay.co.uk"), cctld=True, labels=()),
    _b("Walmart", ("walmart.com",), labels=("walmart",)),
    _b("Spotify", ("spotify.com", "scdn.co"), labels=("spotify",)),
    _b("Disney", ("disney.com", "disneyplus.com", "go.com"), "disney+", labels=("disney", "disneyplus")),
    _b("Booking.com", ("booking.com",), labels=("booking",)),
    _b("Airbnb", ("airbnb.com",), cctld=True, labels=("airbnb",)),
    _b("Uber", ("uber.com",), labels=()),
    _b("Norton", ("norton.com", "nortonlifelock.com", "gen.digital"), labels=("norton",)),
    _b("McAfee", ("mcafee.com",), labels=("mcafee",)),
    _b("IRS", ("irs.gov",), "internal revenue service", kind="organization", labels=()),
    _b("HMRC", ("hmrc.gov.uk", "gov.uk"), "hm revenue", kind="organization", labels=("hmrc",)),
    _b("Social Security Administration", ("ssa.gov",), "social security administration", kind="organization", labels=()),
)

PEOPLE: tuple[Identity, ...] = (
    _b("Elon Musk", ("tesla.com", "spacex.com", "x.com", "twitter.com", "x.ai", "neuralink.com", "boringcompany.com"),
       "elon musk", "elonmusk", "elon", kind="person"),
    _b("Bill Gates", ("gatesfoundation.org", "gatesnotes.com", "microsoft.com"), "bill gates", kind="person"),
    _b("Jeff Bezos", ("amazon.com", "blueorigin.com", "bezosearthfund.org"), "jeff bezos", kind="person"),
    _b("Mark Zuckerberg", ("meta.com", "facebook.com", "fb.com"), "mark zuckerberg", kind="person"),
    _b("Vitalik Buterin", ("ethereum.org", "vitalik.eth.limo", "vitalik.ca"), "vitalik buterin", "vitalik", kind="person"),
    _b("MrBeast", ("mrbeast.com", "beastindustries.com", "feastables.com", "youtube.com"), "mrbeast", "mr beast", kind="person"),
    _b("Michael Saylor", ("strategy.com", "microstrategy.com", "saylor.org"), "michael saylor", "saylor", kind="person"),
    _b("Changpeng Zhao", ("binance.com",), "changpeng zhao", kind="person"),
    _b("Brad Garlinghouse", ("ripple.com",), "brad garlinghouse", kind="person"),
    _b("Donald Trump", ("whitehouse.gov", "donaldjtrump.com", "truthsocial.com"), "donald trump", kind="person"),
    _b("Warren Buffett", ("berkshirehathaway.com",), "warren buffett", kind="person"),
    _b("Cathie Wood", ("ark-invest.com",), "cathie wood", kind="person"),
    _b("Jack Ma", ("alibaba.com", "alibabagroup.com"), "jack ma", kind="person"),
    _b("Tim Cook", ("apple.com",), "tim cook", kind="person"),
    _b("Sundar Pichai", ("google.com", "blog.google"), "sundar pichai", kind="person"),
    _b("Satya Nadella", ("microsoft.com",), "satya nadella", kind="person"),
)

ALL_IDENTITIES: tuple[Identity, ...] = (*BRANDS, *PEOPLE)


def official_domains_for(name: str) -> tuple[str, ...]:
    for identity in ALL_IDENTITIES:
        if identity.name.lower() == name.lower():
            return identity.domains
    return ()


def identity_owning(registrable: str | None) -> Identity | None:
    """The brand that owns this registrable domain, if it is one of the known brands."""
    for identity in BRANDS:
        if identity.owns(registrable):
            return identity
    return None
