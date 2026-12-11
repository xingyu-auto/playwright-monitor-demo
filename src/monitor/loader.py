"""Load and validate the target CSV (spec 3.1).

All row errors are collected and reported at once; any error rejects the whole batch.
"""

from __future__ import annotations

import csv
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .models import TargetConfig

REQUIRED_COLUMNS = (
    "sku_id",
    "name",
    "site_group",
    "url",
    "expected_currency",
    "price_selector",
)
OPTIONAL_COLUMNS = ("stock_selector",)

# Active ISO 4217 codes (subset sufficient for validation; extend here if needed).
ISO_4217 = frozenset(
    """
    AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD
    BTN BWP BYN BZD CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB
    EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK
    JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA
    MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK
    PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN
    SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VES VND VUV WST
    XAF XCD XOF XPF YER ZAR ZMW ZWL
    """.split()
)


class ConfigError(Exception):
    """Raised when the CSV fails validation. `errors` lists every problem found."""

    def __init__(self, errors: list[str]):
        super().__init__(f"{len(errors)} configuration error(s)")
        self.errors = errors


def _validate_url(url: str) -> str | None:
    """Spec 3.1: http/https, non-empty host name, port 1-65535 if given, no whitespace."""
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        return f"invalid url {url!r}: {exc}"
    if parts.scheme not in ("http", "https"):
        return f"url scheme must be http or https: {url!r}"
    if any(c.isspace() for c in url):
        return f"url must not contain whitespace: {url!r}"
    if not parts.hostname:
        return f"url has no host name: {url!r}"
    try:
        port = parts.port
    except ValueError:
        return f"url port must be an integer 1-65535: {url!r}"
    if port is not None and not 1 <= port <= 65535:
        return f"url port must be an integer 1-65535: {url!r}"
    return None


def load_targets(path: str | Path) -> list[TargetConfig]:
    """Read and validate a target CSV. Raises ConfigError listing all problems."""
    path = Path(path)
    errors: list[str] = []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            header = [h.strip() for h in (reader.fieldnames or [])]
            header_errors = []
            duplicates = sorted({h for h in header if h and header.count(h) > 1})
            if duplicates:
                header_errors.append(f"line 1: duplicate column(s): {', '.join(duplicates)}")
            missing = [c for c in REQUIRED_COLUMNS if c not in header]
            if missing:
                header_errors.append(f"line 1: missing required column(s): {', '.join(missing)}")
            if header_errors:
                raise ConfigError(header_errors)
            reader.fieldnames = header
            rows = list(reader)
    except OSError as exc:
        raise ConfigError([f"cannot read config file {path}: {exc}"]) from exc
    except UnicodeDecodeError as exc:
        raise ConfigError([f"config file is not valid UTF-8: {exc}"]) from exc

    if not rows:
        raise ConfigError(["config contains no target rows"])

    targets: list[TargetConfig] = []
    seen: dict[str, int] = {}
    for index, raw in enumerate(rows):
        line = index + 2
        if None in raw:  # more cells than header columns
            errors.append(f"line {line}: row has more cells than the header")
        values = {k: (v or "").strip() for k, v in raw.items() if k is not None}
        row_errors: list[str] = []
        for col in REQUIRED_COLUMNS:
            if not values.get(col):
                row_errors.append(f"missing value for {col}")
        sku = values.get("sku_id", "")
        if sku:
            key = sku.casefold()
            if key in seen:
                row_errors.append(f"duplicate sku_id {sku!r} (first seen on line {seen[key]})")
            else:
                seen[key] = line
        url = values.get("url", "")
        if url:
            problem = _validate_url(url)
            if problem:
                row_errors.append(problem)
        currency = values.get("expected_currency", "")
        if currency and currency.upper() not in ISO_4217:
            row_errors.append(f"unknown ISO 4217 currency code {currency!r}")
        if row_errors:
            errors.extend(f"line {line}: {msg}" for msg in row_errors)
            continue
        targets.append(
            TargetConfig(
                row=line,
                sku_id=sku,
                name=values["name"],
                site_group=values["site_group"],
                url=url,
                expected_currency=currency.upper(),
                price_selector=values["price_selector"],
                stock_selector=values.get("stock_selector") or None,
            )
        )
    if errors:
        raise ConfigError(errors)
    return targets


def rewrite_origin(targets: list[TargetConfig], new_origin: str) -> list[TargetConfig]:
    """Replace scheme://host:port of every URL (used only for the packaged demo list)."""
    new = urlsplit(new_origin)
    out = []
    for t in targets:
        parts = urlsplit(t.url)
        url = urlunsplit((new.scheme, new.netloc, parts.path, parts.query, parts.fragment))
        out.append(t.model_copy(update={"url": url}))
    return out
