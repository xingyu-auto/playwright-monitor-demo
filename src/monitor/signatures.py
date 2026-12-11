"""Signature tables for challenge / denial / login / stock detection (spec 4.2).

Every entry states its source, strength and category. Add new vendors here only.

- strong: documented vendor markers; decisive on their own.
- weak:   page keywords / widgets; only decisive when the target price is NOT readable
          (or on a non-2xx response). Widgets alone never block.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class HeaderSignature:
    name: str
    header: str  # lower-case header name
    values: tuple[str, ...]  # lower-case accepted values
    category: str  # "challenge" | "deny"
    source: str


@dataclass(frozen=True)
class TextSignature:
    name: str
    all_of: tuple[str, ...]  # lower-case phrases that must ALL appear in title+body
    category: str  # "challenge" | "deny"
    source: str
    strength: str = "weak"


@dataclass(frozen=True)
class WidgetSignature:
    name: str
    iframe_src_contains: tuple[str, ...]
    dom_selector: str
    source: str
    category: str = "challenge"
    strength: str = "weak"


STRONG_HEADERS: tuple[HeaderSignature, ...] = (
    HeaderSignature(
        "cloudflare-challenge",
        "cf-mitigated",
        ("challenge",),
        "challenge",
        "Cloudflare docs: 'Detect a Challenge Page response' (cf-mitigated: challenge)",
    ),
    HeaderSignature(
        "aws-waf-challenge",
        "x-amzn-waf-action",
        ("challenge", "captcha"),
        "challenge",
        "AWS WAF docs: CAPTCHA (405) / Challenge (202) responses carry x-amzn-waf-action",
    ),
)

# DataDome: strong only when 403 + (x-datadome header or datadome cookie) + captcha-delivery.com.
DATADOME_HEADER = "x-datadome"
DATADOME_COOKIE = "datadome"
DATADOME_CAPTCHA_HOST = "captcha-delivery.com"
DATADOME_SOURCE = "DataDome docs: blocked responses are 403 with captcha-delivery.com challenge"

WEAK_TEXT: tuple[TextSignature, ...] = (
    TextSignature("just-a-moment", ("just a moment",), "challenge", "Cloudflare interstitial title"),
    TextSignature("verify-human", ("verify you are human",), "challenge", "Cloudflare / generic challenge text"),
    TextSignature("press-and-hold", ("press & hold",), "challenge", "PerimeterX / HUMAN challenge text"),
    TextSignature("checking-browser", ("checking your browser",), "challenge", "Legacy JS challenge text"),
    TextSignature("captcha-keyword", ("captcha",), "challenge", "Generic CAPTCHA wording"),
    TextSignature("akamai-denied", ("access denied", "reference #"), "deny", "Akamai edge denial page"),
    TextSignature("geo-blocked", ("not available in your country",), "deny", "Generic regional block text"),
    TextSignature("geo-blocked-region", ("not available in your region",), "deny", "Generic regional block text"),
)

WIDGETS: tuple[WidgetSignature, ...] = (
    WidgetSignature(
        "turnstile-widget",
        ("challenges.cloudflare.com/turnstile",),
        ".cf-turnstile",
        "Cloudflare Turnstile embed docs",
    ),
    WidgetSignature("recaptcha-widget", ("google.com/recaptcha", "recaptcha.net"), ".g-recaptcha", "reCAPTCHA embed docs"),
    WidgetSignature("hcaptcha-widget", ("hcaptcha.com",), ".h-captcha", "hCaptcha embed docs"),
)

# Login detection (spec 4.2 step 6): a path segment must EQUAL one of these (case-insensitive).
LOGIN_PATH_SEGMENTS = ("login", "signin", "sign-in", "auth", "oauth")
PASSWORD_INPUT_SELECTOR = "input[type=password]"

# Stock wording (spec 3.4). Matched on lower-cased, whitespace-collapsed text of the FIRST
# element matched by stock_selector, with word boundaries, in this order:
#   1. OUT_OF_STOCK_PHRASES -> OUT_OF_STOCK   (negations first: "not available", "not in stock")
#   2. AMBIGUOUS_STOCK_PHRASES -> UNKNOWN     (pre-order / backorder / "available soon")
#   3. IN_STOCK_PHRASES -> IN_STOCK           (a bare "available" is NOT a positive phrase)
#   4. anything else -> UNKNOWN
# The scraper's field-wait JavaScript receives OUT_OF_STOCK_PATTERN from here, so the wait
# and the final classification share one word list.
OUT_OF_STOCK_PHRASES = (
    "out of stock",
    "out-of-stock",
    "sold out",
    "unavailable",
    "not available",
    "no longer available",
    "currently unavailable",
    "not in stock",
)
AMBIGUOUS_STOCK_PHRASES = (
    "available soon",
    "coming soon",
    "pre-order",
    "preorder",
    "backorder",
    "back-order",
    "back order",
    "backordered",
)
IN_STOCK_PHRASES = ("in stock", "ships within", "ready to ship", "ships today")


def phrase_pattern(phrases: tuple[str, ...]) -> str:
    """Regex source (valid in both Python re and JavaScript RegExp) with word boundaries."""
    alternatives = "|".join(re_escape(p) for p in sorted(phrases, key=len, reverse=True))
    return rf"(?<![a-z0-9])(?:{alternatives})(?![a-z0-9])"


def re_escape(text: str) -> str:
    # Minimal escaping that is identical for Python re and JavaScript RegExp.
    return "".join("\\" + c if c in r".^$*+?()[]{}|\/-" else c for c in text)


OUT_OF_STOCK_PATTERN = phrase_pattern(OUT_OF_STOCK_PHRASES)
AMBIGUOUS_STOCK_PATTERN = phrase_pattern(AMBIGUOUS_STOCK_PHRASES)
IN_STOCK_PATTERN = phrase_pattern(IN_STOCK_PHRASES)

# Backwards-compatible names.
LOGIN_PATH_KEYWORDS = LOGIN_PATH_SEGMENTS
OUT_OF_STOCK_WORDS = OUT_OF_STOCK_PHRASES
IN_STOCK_WORDS = IN_STOCK_PHRASES
