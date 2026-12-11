"""A site's rules for automated access (robots.txt), checked before every page the app requests (fetch.get, each
redirect included, since 2026-11-30) and every page it opens in the browser (browser.render).

Matching follows the standard (RFC 9309, as Google reads it): the rules for "User-agent: *", `*` matches anything,
`$` ends the address, and the longest matching rule wins, with Allow winning a tie."""
from __future__ import annotations

import re
import time
from urllib.parse import parse_qsl, urlparse

from . import fetch

CACHE_SECONDS = 24 * 3600
_cache: dict[str, tuple[float, list[tuple[bool, str]]]] = {}
UNREADABLE_SECONDS = 3600  # a site whose rules couldn't be read is asked for them again after this long
_unreadable: dict[str, tuple[float, str, int | None]] = {}


def parse(text: str) -> list[tuple[bool, str]]:
    """The (allow, pattern) rules that apply to every robot. A run of User-agent lines opens one group."""
    rules: list[tuple[bool, str]] = []
    in_star = False
    last_was_agent = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (x.strip() for x in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            in_star = (value == "*") or (last_was_agent and in_star)
            last_was_agent = True
            continue
        last_was_agent = False
        if in_star and key in ("allow", "disallow") and value:
            rules.append((key == "allow", value))
    return rules


def _matches(pattern: str, path: str) -> bool:
    """Whether a rule's pattern covers the path: `*` stands for anything, a `$` at the end ends the address, and
    without it the pattern only has to match the start. Matched by hand, a step at a time: as a regular expression
    a rule with many stars ("/*a*a*a*a*a*a*b") took seconds on one address and froze the whole app (2026-12-11)."""
    if pattern.endswith("$"):
        pattern = pattern[:-1]
    else:
        pattern += "*"
    pattern = re.sub(r"\*+", "*", pattern)
    p = s = 0
    star, mark = -1, 0  # the last star seen, and how far into the path it has been stretched
    while s < len(path):
        if p < len(pattern) and pattern[p] == "*":
            star, mark = p, s
            p += 1
        elif p < len(pattern) and pattern[p] == path[s]:
            p += 1
            s += 1
        elif star >= 0:
            mark += 1
            p, s = star + 1, mark
        else:
            return False
    return pattern[p:] in ("", "*")


def blocking_rule(rules: list[tuple[bool, str]], url: str) -> str | None:
    """The Disallow pattern that rules out this address, or None if it's allowed."""
    p = urlparse(url)
    path = (p.path or "/") + (f"?{p.query}" if p.query else "")
    best: tuple[bool, str] | None = None
    for allow, pattern in rules:
        if _matches(pattern, path) and (best is None or len(pattern) > len(best[1])
                                        or (len(pattern) == len(best[1]) and allow)):
            best = (allow, pattern)
    return best[1] if best and not best[0] else None


def rules_for(url: str) -> list[tuple[bool, str]]:
    """The site's rules, read at most once a day. No robots.txt (the site says there is none) means no rules. Raises
    fetch.FetchError when the rules can't be read just now: the site can't be reached, its server fails (5xx) or it
    asks to slow down (429). The caller then tries again later instead of guessing: a site whose rules can't be
    read is not read (RFC 9309 says to assume it forbids everything meanwhile)."""
    p = urlparse(url)
    origin = f"{p.scheme}://{p.netloc.lower()}"
    hit = _cache.get(origin)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    failed = _unreadable.get(origin)
    if failed and time.monotonic() - failed[0] < UNREADABLE_SECONDS:  # not asked again for every link on a page
        raise fetch.FetchError(failed[1], later=True, status=failed[2])
    try:
        resp = fetch.get(origin + "/robots.txt", timeout=15, skip_closed=False, obey_robots=False)  # always asked
        text = resp.text if "html" not in resp.headers.get("content-type", "").lower() else ""
    except fetch.FetchError as e:
        if e.connection:
            raise
        if e.later or (e.status or 0) >= 500:
            host = p.netloc.lower().removeprefix("www.")
            message = (f"{host}'s rules for robots couldn't be read just now (HTTP {e.status or 429}), so nothing "
                       "there is read. It will be tried again later.")
            _unreadable[origin] = (time.monotonic(), message, e.status)
            raise fetch.FetchError(message, later=True, status=e.status) from e
        text = ""
    rules = parse(text)
    _cache[origin] = (time.monotonic(), rules)
    _unreadable.pop(origin, None)
    return rules


def check(url: str) -> str | None:
    """None if the site lets robots read this address, otherwise a sentence saying why not and what to do."""
    rule = blocking_rule(rules_for(url), url)
    return explain(url, rule) if rule else None


def allowed(url: str) -> bool:
    try:
        return check(url) is None
    except fetch.FetchError:
        return False


def explain(url: str, rule: str) -> str:
    host = urlparse(url).netloc.lower().removeprefix("www.")
    query = dict(parse_qsl(urlparse(url).query, keep_blank_values=True))
    hint = ""
    if rule.strip("/") == "" or rule == "/":
        hint = (f" {host} doesn't allow automated access at all. Open the search yourself and collect it with "
                "the Collect jobs bookmark (Settings → Job sources).")
    elif "page=" in rule:
        hint = " Take out the page number; to get every page, collect the search with the Collect jobs bookmark."
    elif "+*+" in rule:
        hint = " Use at most two search words (one + between them), or split it into two searches."
    elif any(k in rule for k in ("radius=", "geoareaid=")):
        hint = (" Distance and municipality filters aren't allowed for robots; pick a region instead "
                "(on Jobindex: area=storkbh, for example), or collect the search with the Collect jobs bookmark.")
    elif "&*&" in rule or rule.endswith("?*&") or ("&" in url and len(query) > 2):
        hint = " Use fewer filters in the address: a search word and a region, for example."
    return f"{host} doesn't let robots read this address (rule: Disallow: {rule}).{hint}"
