"""The sites the app can't read, why, since when, and when to look again.

More of the web is closing to robots. Knocking on the same closed door every day wastes time and, for job
discovery, makes the app look like the kind of bot sites block. So when a site turns out to be closed, it goes on
this list with the reason, and reading, the ad check and discovery skip it. Each site is looked at again after a
while (RECHECK_DAYS, a page fetch, never the model), and comes off the list when the door has opened.

The list never replaces a site's robots rules: those are read every time a page is fetched (robots.py), because a
site can change them at any moment. A "robots" row here only records that it said no, for the overview.

Reasons:
- robots: the site's robots rules forbid the app this address
- login: the page needs you to be logged in (LinkedIn)
- blocked: the site refuses automated visitors (HTTP 403, a bot wall)
- hidden: the page shows its content to a person's browser but not to an automated one, even a real browser
Started 2026-11-30 from twoday (robots), LinkedIn (login), Siemens Energy (blocked) and Vestas (hidden); the last
two have left it since."""
from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlparse

from . import db

REASONS = {
    "robots": "its robots rules say no",
    "login": "needs you to be logged in",
    "blocked": "refuses automated visitors",
    "hidden": "hides its content from automated browsers",
}
RECHECK_DAYS = {"robots": 30, "login": 30, "blocked": 7, "hidden": 30}  # one 403 can be a hiccup: sooner

SEED = [
    ("twodaydenmark.teamtailor.com", "robots", "Its robots rules say Disallow: /.",
     "https://twodaydenmark.teamtailor.com/jobs"),
    ("linkedin.com", "login", "Job pages ask you to log in; links in alerts and on job boards are personal.",
     "https://www.linkedin.com/jobs/"),
    # jobs.siemens-energy.com (HTTP 403, 2026-11-30) left the list on 2026-12-01: Siemens Energy and Siemens Gamesa
    # are now Omterra, and the old address sends you on to jobs.omterra.com, whose robots rules allow its job lists.
    # careers.vestas.com ("hidden", 2026-11-30) left the list on 2026-12-16: the job pages that showed "only a menu" were
    # ads taken down (adcheck.CLOSED_NOTICE knows their words now). Live ads and the search show in full in the browser.
]


def host_of(url: str | None) -> str:
    return (urlparse(url or "").hostname or "").lower().removeprefix("www.")


def _match(host: str) -> dict | None:
    """The row for this host or a domain it belongs to (dk.linkedin.com is linkedin.com)."""
    if not host:
        return None
    parts = host.split(".")
    for i in range(len(parts) - 1):
        row = db.q1("SELECT * FROM site_access WHERE host = ?", (".".join(parts[i:]),))
        if row:
            return row
    return None


def closed(url: str | None) -> dict | None:
    """The site's row when the app can't read it (any reason but robots, which is always asked live), else None."""
    row = _match(host_of(url))
    return row if row and row["reason"] != "robots" else None


def why(row: dict) -> str:
    since = (row.get("found_at") or "")[:10]
    return f"{row['host']} {REASONS.get(row['reason'], row['reason'])} (since {since})"


def record(url: str, reason: str, detail: str = "") -> None:
    """Put the site on the list, or refresh its row: found once, looked at again RECHECK_DAYS later."""
    host = host_of(url)
    if not host or reason not in REASONS:
        return
    again = (db.parse_ts(db.now()) + timedelta(days=RECHECK_DAYS[reason])).strftime("%Y-%m-%dT%H:%M:%S")
    row = db.q1("SELECT host FROM site_access WHERE host = ?", (host,))
    if row:
        db.ex("UPDATE site_access SET reason = ?, detail = ?, sample_url = ?, checked_at = ?, recheck_at = ? "
              "WHERE host = ?", (reason, detail[:500], url, db.now(), again, host))
    else:
        db.ex("INSERT INTO site_access (host, reason, detail, sample_url, found_at, checked_at, recheck_at) "
              "VALUES (?, ?, ?, ?, ?, ?, ?)", (host, reason, detail[:500], url, db.now(), db.now(), again))


def seed() -> int:
    """The sites known to be closed when the list started; a row already there is left as it is."""
    n = 0
    for host, reason, detail, url in SEED:
        if not db.q1("SELECT 1 FROM site_access WHERE host = ?", (host,)):
            record(url, reason, detail)
            db.ex("UPDATE site_access SET host = ? WHERE host = ?", (host, host_of(url)))
            n += 1
    return n


def rows() -> list[dict]:
    return db.q("SELECT * FROM site_access ORDER BY host")


def _still_closed(row: dict) -> bool:
    """Look again, the way the reason was found: robots rules, a fetch, or a real browser. Never the model."""
    from . import browser, fetch, robots

    url = row["sample_url"] or f"https://{row['host']}/"
    if row["reason"] == "robots":
        try:
            return bool(robots.check(url))
        except fetch.FetchError:  # its rules can't be read just now: still closed, and the rest of the look goes on
            return True
    if row["reason"] == "hidden":
        shown = browser.render(url)
        return not shown or len(fetch.html_to_text(shown[1])[1]) < 1500
    try:
        r = fetch.get(url, skip_closed=False)
    except fetch.FetchError:
        return True
    final = str(r.url).lower()
    return row["reason"] == "login" and any(w in final for w in ("login", "signin", "authwall", "checkpoint"))


def recheck() -> dict:
    """The rows due for another look: off the list when the door has opened, else looked at again later."""
    out = {"checked": 0, "opened": []}
    for row in db.q("SELECT * FROM site_access WHERE recheck_at IS NULL OR recheck_at <= ?", (db.now(),)):
        out["checked"] += 1
        if _still_closed(row):
            record(row["sample_url"] or f"https://{row['host']}/", row["reason"], row["detail"] or "")
            db.ex("UPDATE site_access SET host = ? WHERE host = ?", (row["host"], host_of(row["sample_url"])))
        else:
            db.ex("DELETE FROM site_access WHERE host = ?", (row["host"],))
            out["opened"].append(row["host"])
    return out
