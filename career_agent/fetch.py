"""Fetch web pages and turn them into text, JSON-LD and links."""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import threading
import time
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import httpx2
from bs4 import BeautifulSoup

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Version/18.0 Safari/605.1.15")
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "da,en;q=0.8",
}


class FetchError(Exception):
    """Fetching failed; message is for the user. `connection` is True when the site couldn't be reached at all
    (no answer, no network), and `later` when it asked robots to slow down: both are worth trying again later,
    unlike a page that's gone or blocked. `gone` is True when the site says there is no such page (404, 410)."""

    def __init__(self, message: str, connection: bool = False, later: bool = False, gone: bool = False,
                 robots: bool = False, status: int | None = None):
        super().__init__(message)
        self.robots = robots  # the site's robots rules don't let the app read this address
        self.connection = connection
        self.later = later
        self.gone = gone
        self.status = status  # the HTTP status the site answered with, when that is what went wrong


# Only the public internet is read. A job feed, an ad or a redirect can name any address, and this app runs on a
# home server: next to it are the app itself on 127.0.0.1 (no login on that port), cameras, the router. So an
# address on this computer, the home network or the tailnet is never fetched or opened in the browser (2026-12-11).
_PUBLIC_FOR = 300  # seconds a host's answer is remembered
_public_lock = threading.Lock()
_public_seen: dict[str, tuple[float, bool]] = {}


def _resolve(host: str) -> list[str]:
    """The addresses a host name stands for."""
    return [info[4][0] for info in socket.getaddrinfo(host, None)]


def _global(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip  # ::ffff:127.0.0.1 is 127.0.0.1
    return ip.is_global


def public(url: str) -> bool:
    """True when the address is on the public internet: not this computer, a private network, a link-local address
    or the tailnet (100.64/10), whether written as a number or as a name that resolves to one. A name that can't be
    resolved counts as public: the request itself then fails as an unreachable site."""
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    with _public_lock:
        hit = _public_seen.get(host)
        if hit and time.monotonic() - hit[0] < _PUBLIC_FOR:
            return hit[1]
    try:
        ok = _global(host)
    except ValueError:  # a name, not a number
        try:
            addresses = _resolve(host)
            ok = bool(addresses) and all(_global(a) for a in addresses)
        except (OSError, ValueError):
            return True
    with _public_lock:
        _public_seen[host] = (time.monotonic(), ok)
    return ok


NOT_PUBLIC = "That address is on this computer or a private network. The app only reads pages on the public internet."


def web_url(value: str | None) -> str | None:
    """A web address safe to store and link to, or None: http(s) only, so a `javascript:` or `data:` link a page or
    a model handed over never becomes something to click. An address written without its scheme ("www.terma.com",
    as ads often print it) gets https://."""
    v = " ".join((value or "").split())
    if not v or " " in v:
        return None
    if re.match(r"(?i)https?://[^/\s]+", v):
        return v
    if re.fullmatch(r"(?i)[a-z0-9][a-z0-9.-]*\.[a-z]{2,}(?:[/?#]\S*)?", v):
        return "https://" + v
    return None


# One site is never asked faster than this, however many tasks run at once: three workers reading ads from the
# same career site at full speed got "too many requests" (HTTP 429) and lost those ads.
SITE_GAP = 1.5  # seconds between two requests to the same site
SLOW_DOWN_WAITS = (10, 30)  # after a 429 without its own Retry-After: wait, try again, wait longer, try again
_pace_lock = threading.Lock()
_next_free: dict[str, float] = {}


def _pace(url: str) -> None:
    """Wait for this site's turn."""
    host = urlparse(url).netloc.lower()
    with _pace_lock:
        now = time.monotonic()
        at = max(now, _next_free.get(host, 0.0))
        _next_free[host] = at + SITE_GAP
    if at > now:
        time.sleep(at - now)


def _retry_after(r: httpx2.Response, default: float) -> float:
    try:
        return min(60.0, max(1.0, float(r.headers.get("retry-after") or default)))
    except ValueError:
        return default


MAX_REDIRECTS = 10

# No answer is read without end (2026-12-12). Until then a download was read whole, however big and for however
# long: a page that never ended would have filled the memory until the server stopped the app, and the queue would
# then have started the same task again; a site sending a byte now and then held a worker for good. A job page, a
# feed or a job list is a few hundred kB, and the biggest thing fetched on purpose is an employer's style sheet.
MAX_BYTES = 25 * 1024 * 1024  # of one answer, as unpacked
MAX_SECONDS = 120  # for one whole answer; the caller's timeout only limits each wait on the way
_UNPACKED = {"gzip", "deflate"}  # the packings the library unpacks: about a thousand times at most, each


def _too_big() -> FetchError:
    return FetchError(f"The page is too big for the app to read (over {MAX_BYTES // (1024 * 1024)} MB).")


def _send(method: str, url: str, timeout: float, headers: dict | None = None, **body) -> httpx2.Response:
    """One request and its answer, read up to MAX_BYTES and MAX_SECONDS and then given up (a FetchError). Never sent
    on: a redirect comes back as the answer, for the caller to judge. Every request to a site goes through here
    (_get and _post), so nothing is downloaded without these limits.

    The answer is unpacked piece by piece as it arrives and counted unpacked, so a small packed answer can't unfold
    into a huge one unseen. One packed inside another is refused outright: that could unfold a million times
    before the first count."""
    started = time.monotonic()
    with httpx2.stream(method, url, headers=headers, follow_redirects=False, timeout=timeout, **body) as r:
        packed = [v.strip().lower() for v in r.headers.get_list("content-encoding", split_commas=True)]
        if sum(v in _UNPACKED for v in packed) > 1:
            raise FetchError("The site packed its answer several times over, which the app doesn't unpack.")
        try:
            declared = int(r.headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        if declared > MAX_BYTES:  # it says so itself: nothing is read
            raise _too_big()
        pieces, size = [], 0
        for piece in r.iter_bytes():
            size += len(piece)
            if size > MAX_BYTES:
                raise _too_big()
            if time.monotonic() - started > MAX_SECONDS:
                raise FetchError("The site took too long to answer (the page was still coming after "
                                 f"{MAX_SECONDS} seconds).", connection=True)
            pieces.append(piece)
        # The answer as the library would have handed it over, read whole: the same status, headers and address,
        # and the body as unpacked (so the headers that described the packed body are left out).
        kept = [(k, v) for k, v in r.headers.multi_items()
                if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")]
        return httpx2.Response(r.status_code, headers=kept, content=b"".join(pieces), request=r.request)


def _get(url: str, timeout: float, headers: dict | None = None) -> httpx2.Response:
    return _send("GET", url, timeout, headers)


def _post(url: str, timeout: float, headers: dict | None = None, json=None) -> httpx2.Response:  # noqa: A002
    return _send("POST", url, timeout, headers, json=json)


def _robots_say_no(url: str) -> None:
    """Raise when the site's robots rules forbid this address (a FetchError with .robots). Raises a connection
    FetchError when the site can't be reached to ask, so the caller tries again later instead of guessing."""
    from . import robots

    rule = robots.blocking_rule(robots.rules_for(url), url)
    if rule:
        host = urlparse(url).netloc.lower().removeprefix("www.")
        raise FetchError(f"{host} doesn't let robots read this page (rule: Disallow: {rule}). Open it in your browser "
                         "and paste the ad's text if you want it.", robots=True)


# A site that still said "slow down" after both waits is asked once, without the waits, for the next few hours:
# asking three times, 40 seconds apart, every time a job there is looked at only knocks louder (2026-12-11:
# kamstrup.com answers 429 to every plain request for a job page, 54 times in three days, while a browser gets in).
STILL_SLOW_FOR = 6 * 3600
_still_slow: dict[str, float] = {}


def _request(url: str, timeout: float) -> httpx2.Response:
    """One request, at this site's pace, waiting and trying again when it asks robots to slow down (429)."""
    host = urlparse(url).netloc.lower()
    patient = time.monotonic() - _still_slow.get(host, -STILL_SLOW_FOR) >= STILL_SLOW_FOR
    for wait in ((*SLOW_DOWN_WAITS, None) if patient else (None,)):
        _pace(url)
        try:
            r = _get(url, timeout=timeout, headers=HEADERS)
        except httpx2.TimeoutException as e:
            raise FetchError("The site took too long to answer.", connection=True) from e
        except httpx2.TransportError as e:
            raise FetchError(f"Couldn't load the page ({e.__class__.__name__}).", connection=True) from e
        except httpx2.HTTPError as e:
            raise FetchError(f"Couldn't load the page ({e.__class__.__name__}).") from e
        if r.status_code != 429:
            _still_slow.pop(host, None)
            return r
        if wait is None:
            _still_slow[host] = time.monotonic()
            raise FetchError("The site asked robots to slow down (HTTP 429). It will be tried again later.",
                             later=True, status=429)
        time.sleep(_retry_after(r, wait))


def get(url: str, timeout: float = 25, skip_closed: bool = True, obey_robots: bool = True) -> httpx2.Response:
    """One page. Every address on the way, each redirect included, is asked against the site's robots rules before
    it's requested (obey_robots; off only for robots.txt itself): a redirect can be the very address the rules
    forbid (2026-11-30: an hr-on ad, Disallow: /, redirected on to the employer). A site on the list of sites the
    app can't read is not knocked on again (skip_closed, access.py)."""
    if urlparse(url).scheme not in ("http", "https"):
        raise FetchError("Only http(s) links can be fetched.")
    for _ in range(MAX_REDIRECTS + 1):
        if not public(url):  # each address on the way: a redirect can point inwards too
            raise FetchError(NOT_PUBLIC)
        if skip_closed:
            from . import access

            row = access.closed(url)
            if row:
                raise FetchError(f"Not read: {access.why(row)}. It's on the list of sites the app can't read "
                                 "(Data checks); open the ad in your browser and paste its text if you want it.")
        if obey_robots:
            _robots_say_no(url)
        r = _request(url, timeout)
        location = (getattr(r, "headers", None) or {}).get("location") if 300 <= r.status_code < 400 else None
        if not location:
            break
        url = urljoin(str(r.url), location)
        if urlparse(url).scheme not in ("http", "https"):
            raise FetchError("The page sent the app somewhere it can't follow.")
    else:
        raise FetchError("The site sent the app round in circles (too many redirects).")
    if r.status_code in (401, 403, 999):
        from . import access

        access.record(url, "blocked", f"HTTP {r.status_code} to the app.")
        raise FetchError(f"The site blocked automatic access (HTTP {r.status_code}). "
                         "Open the ad in your browser and paste its text instead.")
    if r.status_code in (404, 410):
        raise FetchError("Page not found. The ad may have been taken down.", gone=True)
    if r.status_code >= 400:
        raise FetchError(f"The site answered HTTP {r.status_code}.", status=r.status_code)
    return r


def post_json(url: str, payload: dict, timeout: float = 25, page: str | None = None) -> httpx2.Response:
    """POST a JSON body and get JSON back: the job lists behind career sites like Workday's. A "slow down" (429) is
    obeyed as in get(), then tried again later. A site that turns the app away goes on the list of sites the app
    can't read (access.py), under `page`: the address a person opens for this list, which is where it looks again.
    2026-12-03: LEGO's Workday answered 429 with a Cloudflare "Security Check" page, to a real browser too, after
    two weeks of fine runs: a bot wall, not a request to slow down, since the app asks for data and got a page."""
    if urlparse(url).scheme not in ("http", "https"):
        raise FetchError("Only http(s) links can be fetched.")
    if not public(url):
        raise FetchError(NOT_PUBLIC)
    headers = {**HEADERS, "Accept": "application/json", "Content-Type": "application/json"}
    for wait in (*SLOW_DOWN_WAITS, None):
        _pace(url)
        try:
            # Not sent on (_send): a redirect would post again wherever it points, this computer included, unasked
            r = _post(url, timeout=timeout, headers=headers, json=payload)
        except httpx2.TimeoutException as e:
            raise FetchError("The site took too long to answer.", connection=True) from e
        except httpx2.TransportError as e:
            raise FetchError(f"Couldn't load the job list ({e.__class__.__name__}).", connection=True) from e
        except httpx2.HTTPError as e:
            raise FetchError(f"Couldn't load the job list ({e.__class__.__name__}).") from e
        if r.status_code != 429 or wait is None:
            break
        time.sleep(_retry_after(r, wait))
    page_shown = "html" in ((getattr(r, "headers", None) or {}).get("content-type") or "").lower()
    if r.status_code in (401, 403, 999) or (r.status_code == 429 and page_shown):
        from . import access

        access.record(page or url, "blocked", f"HTTP {r.status_code} and a page instead of the job list "
                      "(a security check).")
        raise FetchError(f"The site turned the app away (HTTP {r.status_code}, a security check instead of its job "
                         "list). It's on the list of sites the app can't read, and is looked at again in a week.")
    if r.status_code == 429:
        raise FetchError("The site asked robots to slow down (HTTP 429). It will be tried again later.", later=True)
    if 300 <= r.status_code < 400:
        raise FetchError(f"The site's job list has moved (HTTP {r.status_code}). Open the career site and add its "
                         "address again under Job sources.")
    if r.status_code >= 400:
        raise FetchError(f"The site answered HTTP {r.status_code} for its job list.")
    return r


# Is this Mac online at all? Asked only after a fetch fails, to tell "the site is down" from "no internet".
# These are the connectivity checks macOS and Android use themselves; nothing about you is sent.
_PROBES = ("http://captive.apple.com/hotspot-detect.html", "https://www.gstatic.com/generate_204")
_online: dict = {"at": 0.0, "ok": True}


def online(force: bool = False) -> bool:
    if not force and time.monotonic() - _online["at"] < 20:
        return _online["ok"]
    ok = False
    for url in _PROBES:
        try:
            if _get(url, timeout=4).status_code < 500:
                ok = True
                break
        except (httpx2.HTTPError, FetchError):
            continue
    _online.update(at=time.monotonic(), ok=ok)
    return ok


_TRACKING = re.compile(r"^(utm_.*|fbclid|gclid|mc_.*|trk.*|trackingid|refid|ref_src|_hs.*|cmp|campaign)$", re.I)


def canonical_url(url: str) -> str:
    p = urlparse(url.strip())
    query = urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _TRACKING.match(k)])
    return urlunparse((p.scheme.lower(), p.netloc.lower(), p.path, p.params, query, ""))


def _walk_jsonld(node):
    if isinstance(node, list):
        for x in node:
            yield from _walk_jsonld(x)
    elif isinstance(node, dict):
        yield node
        for key in ("@graph", "mainEntity", "itemListElement"):
            if key in node:
                yield from _walk_jsonld(node[key])


def jobposting_jsonld(html: str) -> dict | None:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all("script", type="application/ld+json"):
        raw = tag.string or tag.get_text() or ""
        try:
            data = json.loads(raw.strip())
        except ValueError:
            try:
                data = json.loads(re.sub(r"[\x00-\x1f]", " ", raw))
            except ValueError:
                continue
        for node in _walk_jsonld(data):
            t = node.get("@type")
            types = t if isinstance(t, list) else [t]
            if "JobPosting" in types:
                return node
    return None


def compact_jobposting(jp: dict) -> dict:
    """Keep the useful JSON-LD fields, with the HTML description flattened."""
    org = jp.get("hiringOrganization") or {}
    loc = jp.get("jobLocation") or {}
    if isinstance(loc, list):
        loc = loc[0] if loc else {}
    addr = loc.get("address") or {} if isinstance(loc, dict) else {}
    if isinstance(addr, str):
        addr = {"streetAddress": addr}
    desc = jp.get("description") or ""
    if "<" in desc:
        desc = BeautifulSoup(desc, "html.parser").get_text("\n")
    return {
        "title": jp.get("title"),
        "company": org.get("name") if isinstance(org, dict) else org,
        "company_url": org.get("sameAs") or org.get("url") if isinstance(org, dict) else None,
        "datePosted": jp.get("datePosted"),
        "validThrough": jp.get("validThrough"),
        "employmentType": jp.get("employmentType"),
        "location": ", ".join(str(x) for x in (addr.get("addressLocality"), addr.get("addressRegion"),
                                                addr.get("addressCountry")) if x and isinstance(x, str)),
        "remote": jp.get("jobLocationType"),
        "salary": jp.get("baseSalary"),
        "description": re.sub(r"\n{3,}", "\n\n", desc).strip()[:20000],
    }


# Forms themselves stay: ASP.NET and some job systems wrap the whole page, ad included, in one <form>.
# Their controls go (a <select> of 98 municipalities isn't ad text).
_BOILERPLATE = ["script", "style", "noscript", "svg", "iframe", "nav", "footer", "header", "aside", "button",
                "input", "select", "textarea"]


_BOARD_AREA = [re.compile(r'jix_robotjob--area[^>]*>\s*([^<]{1,120}?)\s*<'),  # Jobindex: the line under the title
               re.compile(r'<title>Lokation:</title>[\s\S]{0,300}?</svg>\s*([^<]{1,120}?)\s*<')]  # …or its "Lokation"
_MAP_AREA = re.compile(r'"title":"((?:[^"\\]|\\.){1,120})","type":"(?:area|address)"')  # Jobindex's map of the job
# A Next.js page's data (Jobnet): the workplace's address, which the page often doesn't show as text
_DATA_ADDRESS = re.compile(r'"address"\s*:\s*\{([^{}]{0,400})\}')
# An employer's own page marked up for search engines: the job's place (schema.org microdata, not the company's)
_JOB_LOCATION = re.compile(r'itemprop="jobLocation"[\s\S]{0,800}?itemprop="(?:addressLocality|streetAddress)"'
                           r'(?:\s+content="([^"]{1,160})"|[^>]*>\s*([^<]{1,160}))')


def board_location(html: str) -> str:
    """Where the page says the job is outside the ad text (many ads only state the place there): Jobindex's line
    under the title (also in its RSS items), its map of the job's area, or an employer page's schema.org
    jobLocation. "" when the page has none of these."""
    found: list[str] = []
    for rx in _BOARD_AREA:
        m = rx.search(html)
        if m:
            found.append(BeautifulSoup(m.group(1), "html.parser").get_text().strip())
            break
    for m in _MAP_AREA.finditer(html):
        try:
            place = json.loads(f'"{m.group(1)}"').strip()
        except ValueError:
            continue
        if place and place not in found:
            found.append(place)
    for m in _DATA_ADDRESS.finditer(html):
        city = re.search(r'"city"\s*:\s*"([^"]{1,60})"', m.group(1))
        code = re.search(r'"postalCode"\s*:\s*"(\d{4})"', m.group(1))
        if city:
            place = f"{code.group(1)} {city.group(1)}" if code else city.group(1)
            if place not in found:
                found.append(place)
            break
    m = _JOB_LOCATION.search(html)
    if m:
        place = BeautifulSoup(m.group(1) or m.group(2), "html.parser").get_text().strip()
        if place and place not in found:
            found.append(place)
    return ", ".join(p for p in found if p)[:200]


def html_to_text(html: str) -> tuple[str, str]:
    """Return (page title, readable text)."""
    soup = BeautifulSoup(html, "html.parser")
    title = (soup.title.get_text(" ", strip=True) if soup.title else "")[:200]
    for tag in soup(_BOILERPLATE):
        tag.decompose()
    for el in soup.select('[id*="cookie" i], [class*="cookie" i], [id*="consent" i], [class*="consent" i]'):
        # The banner goes, never the page: a site's theme or cookie plugin can mark the page itself (2026-12-16: Enzee
        # Commodities' <html class="… av-cookies-no-cookie-consent …">, whose whole ad was thrown away as a banner).
        if not el.decomposed and el.name not in ("html", "body") and not el.find(["main", "article"]):
            el.decompose()
    root = None
    for sel in ("main", "article", '[role="main"]'):
        cand = soup.select_one(sel)
        if cand and len(cand.get_text(" ", strip=True)) > 400:
            root = cand
            break
    root = root or soup.body or soup
    text = root.get_text("\n")
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return title, text


def page_links(html: str, base_url: str, limit: int = 300) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "footer"]):
        tag.decompose()
    seen, out = set(), []
    base_host = urlparse(base_url).netloc
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = canonical_url(urljoin(base_url, href))
        text = _words(a)[:160]
        context = _card_text(a, url, base_url)[:200]
        if not text:  # a card whose link covers it without words of its own: the card's text names the link
            text = context[:160]
        if not text or len(text) < 4 or url in seen or url.rstrip("/") == base_url.rstrip("/"):
            continue
        seen.add(url)
        out.append({"text": text, "url": url, "context": context if context != text else "",
                    "same_site": urlparse(url).netloc == base_host})
        if len(out) >= limit:
            break
    return out


def _words(el) -> str:
    return " ".join(el.get_text(" ", strip=True).split())


def _card_text(a, url: str, base_url: str) -> str:
    """The words around a link: its nearest block's. When that block says nothing beyond the link's own words (a
    "Læs mere" button in a corner of a card), the words of the largest block around it that links nowhere else: the
    whole card, title included. 2026-12-07: Kamstrup's job links all read "Læs mere" with the title three blocks up,
    and became jobs called "Læs mere"."""
    parent = a.find_parent(["li", "article", "div", "tr"])
    context = _words(parent) if parent else ""
    if context and context != _words(a):
        return context
    card = None
    for up in a.parents:
        if up.name in ("body", "html", "[document]"):
            break
        others = (o["href"].strip() for o in up.find_all("a", href=True))
        if any(canonical_url(urljoin(base_url, h)) != url for h in others
               if not h.startswith(("#", "mailto:", "tel:", "javascript:"))):
            break  # this block holds other links too: it's the list, not the card
        card = up
    return _words(card) if card else context


def forbidden_frames(html: str, base_url: str) -> list[str]:
    """The sites of this page's frames whose robots rules don't let the app read them. The browser leaves such frames
    empty (browser._route), so an ad that sits in one can't be read: Kamstrup's career pages hold each ad in a frame
    from recruit.hr-on.com, which forbids robots everywhere (2026-12-07). A site that can't be reached isn't named."""
    from . import robots

    hosts: list[str] = []
    for frame in BeautifulSoup(html or "", "html.parser").find_all("iframe", src=True):
        src = urljoin(base_url, frame["src"].strip())
        host = urlparse(src).netloc.lower().removeprefix("www.")
        if not src.startswith(("http://", "https://")) or not host or host in hosts:
            continue
        try:
            if robots.check(src):
                hosts.append(host)
        except FetchError:
            pass
    return hosts


def looks_like_feed(resp: httpx2.Response) -> bool:
    ctype = resp.headers.get("content-type", "").lower()
    head = resp.content[:400].lstrip().lower()
    return any(t in ctype for t in ("rss", "atom", "xml")) or head.startswith((b"<?xml", b"<rss", b"<feed"))


# --- Finding the full ad -------------------------------------------------------------------------------------
# Job boards (Jobindex, IT-jobbank) show a teaser page and keep the real ad one step further on, on the employer's
# site or on their own /jobannonce/ page. The feeds link to the teaser, so reading it gives 1-2k characters.
_WRAPPER_HOSTS = ("jobindex.dk", "it-jobbank.dk")
_SHORT_PAGE = 2500  # below this many characters of text, a page may just be a pointer to the real ad
_MAX_HOPS = 2
_POINTS_TO_AD = re.compile(
    r"^(se jobbet|se (hele )?(job)?annonce(n)?|se hele jobbet|læs (hele )?(jobbet|annoncen)|"
    r"view (the )?(full )?(job|ad|advert|vacancy)|see (the )?(full )?(job|ad)|read (the )?full (job|ad)|"
    r"go to (the )?(job|ad)|gå til (job|annonce)\w*)\s*[»›>→]?$", re.I)


def _is_wrapper(url: str) -> bool:
    p = urlparse(url)
    return p.netloc.lower().endswith(_WRAPPER_HOSTS) and "/vis-job/" in p.path


def _next_hop(html: str, url: str, text_len: int) -> str | None:
    """The one link that leads on to the full ad, or None when the page is (or may be) the ad itself."""
    soup = BeautifulSoup(html, "html.parser")
    if _is_wrapper(url):
        # "Se jobbet" button first (employer's page), else the headline link (the board's own full-ad page).
        for sel in ("a.seejobdesktop[href]", "a.seejobmobil[href]", ".job-title a[href]"):
            a = soup.select_one(sel)
            if a and a["href"].startswith(("http", "/")):
                return urljoin(url, a["href"])
        return None
    if text_len >= _SHORT_PAGE:
        return None
    host = urlparse(url).netloc.lower()
    targets = set()
    for a in soup.find_all("a", href=True):
        href = urljoin(url, a["href"].strip())
        if (urlparse(href).scheme in ("http", "https") and urlparse(href).netloc.lower() != host
                and _POINTS_TO_AD.match(" ".join(a.get_text(" ", strip=True).split()))):
            targets.add(href)
    # Two different "view job" links means a list of ads, not a pointer to one.
    return targets.pop() if len(targets) == 1 else None


def _is_html(resp: httpx2.Response) -> bool:
    ctype = resp.headers.get("content-type", "").lower()
    return not ctype or "html" in ctype


def ad_page(url: str) -> httpx2.Response:
    """Fetch the page that holds the full ad: follows a job board's teaser page on to the real ad (at most two
    hops). If following fails or gives less text, the page we started from is returned. The caller keeps its own
    URL; only the text comes from here. `.board_place` is the place a page on the way named (board_location);
    `.onward` the page a board's teaser led on to that was kept out because it gave less text to the plain fetch
    (read_ad opens it in the browser), else None."""
    best = cur = get(url)  # a failure on the first page is a real failure and is raised
    best_len = len(html_to_text(best.text)[1]) if _is_html(best) else 0
    seen = {url, str(best.url)}
    onward = None
    # The job board's page often names the place outside the ad (Jobindex's card), and the page the ad itself is on
    # often doesn't: keep the first place found on the way (2026-11-28: following on to the employer lost it).
    place = board_location(cur.text) if _is_html(cur) else ""
    for _ in range(_MAX_HOPS):
        if not _is_html(cur):
            break
        cur_len = len(html_to_text(cur.text)[1])
        nxt = _next_hop(cur.text, str(cur.url), cur_len)
        if not nxt or nxt in seen:
            break
        seen.add(nxt)
        try:
            cur = get(nxt)
        except FetchError as e:
            if e.robots and onward is None and _is_wrapper(str(best.url)):
                # Sent on to an address robots forbid the plain fetch. The browser may land on an allowed page, and it
                # asks robots there too (2026-12-07: Søstrene Grene's contactrh.com link went to career55.sapsf.eu
                # plainly, to career.sostrenegrene.com in the browser).
                onward = nxt
            break
        seen.add(str(cur.url))
        if not _is_html(cur):
            break
        place = place or board_location(cur.text)
        n = len(html_to_text(cur.text)[1])
        if n > best_len:
            best, best_len = cur, n
        elif onward is None and _is_wrapper(str(best.url)):
            onward = str(cur.url)  # less text plainly: often a page built in the browser, not a worse page
    best.board_place = place
    best.onward = onward
    return best


SHOWN_SHARE = 0.7  # the browser's text is used unless it's clearly less than the plain page's (a cookie wall, an error)


class AdRead:
    """One ad as read: `url` where it was read, `html` and `title`/`text` as shown, `jsonld` (the JobPosting data,
    from either page), `board` (the place a job board named on the way), `pdf`, and `browser` (True when the text is
    what a browser showed)."""

    def __init__(self, url: str, html: str = "", title: str = "", text: str = "", jsonld: dict | None = None,
                 board: str = "", pdf: bool = False, browser: bool = False):
        self.url, self.html, self.title, self.text, self.jsonld = url, html, title, text, jsonld
        self.board, self.pdf, self.browser = board, pdf, browser


def read_ad(url: str) -> AdRead:
    """An ad, read the way you'd read it: the plain fetch first, for what only it can tell (the page doesn't exist:
    FetchError with .gone; a PDF; a job board's teaser leading on to the real ad; a site that refuses the app), then
    the page that holds the ad opened in a real browser (browser.render, ad=True), whose text is used unless it's
    clearly less (SHOWN_SHARE). Browser-first since 2026-11-30. Raises FetchError when neither could read it."""
    from . import access, browser

    plain_html, failed = "", None
    try:
        resp = ad_page(url)
    except FetchError as e:
        if e.gone or e.robots or access.closed(url):
            raise  # gone, or a site that said no to the app: not opened in the browser to get around it
        resp, failed = None, e
    out = AdRead(url)
    if resp is not None:
        out.url = str(resp.url)
        ctype = ((getattr(resp, "headers", None) or {}).get("content-type") or "").lower()
        if "pdf" in ctype or out.url.lower().split("?")[0].endswith(".pdf"):
            from . import ingest  # an ad that is a PDF (Lean-On's): its text, not the file's bytes

            out.text, out.pdf = ingest._pdf_text(resp.content), True
            return out
        plain_html = resp.text
        out.html = plain_html
        out.title, out.text = html_to_text(plain_html)
        out.board = getattr(resp, "board_place", "") or board_location(plain_html)
    shown = None
    onward = getattr(resp, "onward", None) if resp is not None else None
    if onward and _is_wrapper(out.url):
        # The board's teaser was kept because the employer's page it leads to gave the plain fetch less text, as a
        # page built in the browser does. Open that page in the browser instead (2026-12-07: Søstrene Grene's ads on
        # contactrh.com; 27 open jobs had been read from Jobindex's card, one scored 74 from 561 characters).
        there = browser.render(onward, ad=True)
        if there and len(html_to_text(there[1])[1]) >= SHOWN_SHARE * len(out.text):
            shown, plain_html = there, ""  # its own JobPosting data, not the teaser's
    if shown is None:
        shown = browser.render(out.url, ad=True)
    if shown:
        title, text = html_to_text(shown[1])
        if len(text) >= SHOWN_SHARE * len(out.text):
            out.url, out.html, out.title, out.text, out.browser = shown[0], shown[1], title or out.title, text, True
        out.board = out.board or board_location(shown[1])
    elif failed:
        raise failed
    jp = (jobposting_jsonld(plain_html) if plain_html else None) or (jobposting_jsonld(shown[1]) if shown else None)
    out.jsonld = compact_jobposting(jp) if jp else None
    return out
