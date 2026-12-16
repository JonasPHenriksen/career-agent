"""Is the ad still up? Checked before an application is written, when the app starts, every few hours while it runs,
and when you open the application or the job, so you don't spend time on a job that's gone.

No model is asked: the ad's page is fetched and read for plain signs. Gone means the site says there is no such page
(404), the address now leads somewhere else on the same site (the job list), the page says so ("Opslag ikke fundet",
"no longer available") and isn't the ad, its "valid through" date has passed, or a Workday ad page no longer carries
the ad. A site's own "this ad is closed" line counts even when the page still carries the ad's data: Teamtailor
career sites keep it on a closed ad and only write "Dette jobopslag er ikke længere aktivt". A job found in several
places counts as open while any copy is up, and a board's copy found gone sends the check on to the page you apply on,
which often stays up after the board's copy expires. A page that can't be read (blocked, no answer, built in the
browser) changes nothing; it's looked at again next time."""
from __future__ import annotations

import json
import logging
import re
from datetime import date
from difflib import SequenceMatcher
from urllib.parse import urlparse

from . import db, fetch, jobs, notify, robots, settings

log = logging.getLogger("career_agent.adcheck")

CHECK_HOURS = 6  # an ad that matters is looked at again after this long while the app runs
GONE_RECHECK_HOURS = 24  # one already found gone is looked at once a day, in case it was a hiccup
GONE_LOOKS_DAYS = 7  # …for this long, when it has no application (one with an application: for as long as it's unsent)
LISTING_GRACE_DAYS = 30  # a job board's "listing ends" day passed this recently: is the ad still up after all?
BEFORE_WRITING_HOURS = 1  # before an application is written, the ad must have been seen up this recently
TOP_INBOX = 100  # every job in the inbox ranked POOR_BELOW or more is watched too, up to this many (was 30 until
# 2026-11-28, when a job back from the repeat re-check ranked 70 with its ad gone, unchecked)
SHORT_PAGE = 2500  # characters: an error page is short; an ad that mentions "når stillingen er besat" isn't
MAX_COPIES = 4

# What a site writes on an ad it has closed. An ad never says this about itself, so it counts however long the page
# is and even with the job's title on it (Jobindex keeps the ad's heading above "Annoncen er udløbet!").
CLOSED_NOTICE = re.compile(
    r"opslag(?:et)? (?:blev )?ikke fundet|(?:job)?opslaget er (?:udløbet|fjernet)|annoncen (?:er )?(?:udløbet|fjernet)"
    r"|annoncen findes ikke|lukket for ansøgninger|jobbet (?:findes ikke|blev ikke fundet)|job not found"
    r"|(?:job)?opslag(?:et)? er ikke længere aktivt?|siden eksisterer ikke|(?:the |this )?job ad has expired"
    r"|stillingen er ikke (?:længere )?online"
    # "OBS: Denne stilling er udløbet, og vi søger ikke lige nu…" at the top of an ad the board keeps renewing, its
    # data valid for another month (Emento on jobbank.dk, 2026-11-29). Not "ansøgningsfristen er udløbet": an ad says that.
    r"|(?<!fristen for )stilling(?:en)? er udløbet"
    # SAP SuccessFactors' career sites, on an ad taken down (Vestas, 2026-12-16: four such ads had been "can't be read")
    r"|you can['’]?t view this job because it['’]?s not available"
    r"|no longer accepting applications|(?:job|position|posting|vacancy) you are looking for"
    r"|this (?:job|position|posting|vacancy|job posting) (?:has expired|has been closed|is closed"
    r"|is no longer (?:available|active))",
    re.I)
# Words that also turn up in an ad's own text ("når ansøgningsfristen er udløbet, indkalder vi…"): they count only on
# a short page, or one without the job's title.
GONE_WORDS = re.compile(
    r"(?:job)?opslaget er lukket|annoncen (?:er )?lukket"
    r"|stillingen er (?:ikke længere \w+|lukket|blevet besat)"
    r"|er ikke længere (?:aktiv|tilgængelig|ledig|slået op)|siden (?:blev ikke fundet|findes ikke|kunne ikke findes)"
    r"|jobbet er ikke længere|ansøgningsfristen er (?:udløbet|overskredet)"
    r"|page not found|no longer (?:available|open|active)|der er sket en fejl"
    r"|(?:ansøgningsfristen )?(?:på det pågældende job )?kan være udløbet"
    r"|(?:job|position|posting|vacancy|role|requisition) (?:is |has )?(?:been )?(?:closed|filled|removed|expired)", re.I)
_WORKDAY_JOB = re.compile(r"\.myworkdayjobs\.com$", re.I)
# Pages built in the browser show next to nothing as text; what they carry instead (2026-11-28: 58 ads of 730 were
# "couldn't tell", most of them on Jobnet and HR-Manager, whose job sat in the page data or its title)
_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
_PAGE_TITLE = re.compile(r'<title[^>]*>([^<]{0,300})</title>|<meta property="og:title" content="([^"]{0,300})"', re.I)
_ERROR_TITLE = re.compile(r"\b(?:fejl|error|404|not found|ikke fundet|siden findes ikke)\b", re.I)


def _page_title(html: str) -> str:
    return " ".join(a or b for a, b in _PAGE_TITLE.findall(html)).strip()


def _next_data(html: str, title: str | None, host: str) -> tuple[str, str] | None:
    """What a Next.js page (Jobnet) says in its page data: gone when the page is a 404 or the deadline has passed,
    open when the job's title is there; None when the page has no such data or doesn't tell."""
    m = _NEXT_DATA.search(html)
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return None
    props = (data.get("props") or {}).get("pageProps") or {}
    if props.get("statusCode") in (404, 410) or data.get("page") in ("/404", "/_error"):
        return "gone", f"{host} says the page doesn't exist"
    blob = json.dumps(props, ensure_ascii=False)
    if not _title_on_page(title, blob):
        return None
    deadline = re.search(r'"deadlineDate":\s*"(\d{4}-\d{2}-\d{2})', blob)
    if deadline and deadline.group(1) < date.today().isoformat():
        return "gone", f"{host} says the deadline was {deadline.group(1)}"
    return "open", f"up on {host}"


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").removeprefix("www.")


def _moved_away(url: str, final: str) -> bool:
    """Sent on to another page on the same site that isn't the ad (the job list, the front page). Another site is
    normal: job boards send you on to the employer's page."""
    if final == url or _host(url) != _host(final):
        return False
    a, b = urlparse(url), urlparse(final)
    ids = re.findall(r"\d{4,}", a.path + "?" + a.query)
    if ids:
        return not any(i in final for i in ids)
    return len(b.path.rstrip("/")) < len(a.path.rstrip("/")) and a.path.startswith(b.path.rstrip("/") or "/")


def _title_on_page(title: str | None, text: str) -> bool:
    """Most of the title's words are on the page, spelled a little differently or not ("Maintanance" and
    "Maintenance": job boards and employers write one title in several ways)."""
    words = list(dict.fromkeys(w for w in jobs.title_key(title).split() if len(w) >= 3))
    if not words:
        return False
    page = set(jobs.title_key(text).split())

    def found(w: str) -> bool:
        return w in page or (len(w) >= 6 and any(abs(len(p) - len(w)) <= 2 and SequenceMatcher(None, w, p).ratio() >= 0.85
                                                for p in page if p[:1] == w[:1]))
    return sum(found(w) for w in words) / len(words) >= 0.6


def page_state(url: str, title: str | None, company: str | None = None) -> tuple[str, str]:
    """("open" | "gone" | "unknown", what was found) for one address of an ad. The plain fetch first, for what only
    it can tell (the site says the page doesn't exist; the site refuses the app), then the page as a real browser
    shows it, whose verdict counts (browser-first since 2026-11-30): a page built in the browser can say "expired"
    where its plain HTML still carries the ad. When the browser can't open it, the plain page's verdict; when neither
    tells, the model reads the page as the browser showed it (browser.py)."""
    from . import access, browser

    try:
        problem = robots.check(url)
    except fetch.FetchError as e:  # the site or its rules can't be reached just now: one job's site being down
        return "unknown", str(e)[:200]  # mustn't end the look at all the others; it's looked at again next time
    if problem:
        access.record(url, "robots", problem)
        return "unknown", f"{_host(url)} asks robots not to read it"
    plain, failed = None, ""
    try:
        r = fetch.get(url)
        html = r.text if "html" in r.headers.get("content-type", "html").lower() else ""
        plain = _judge(url, str(r.url), html, title)
    except fetch.FetchError as e:
        if e.gone:
            return "gone", f"{_host(url)} says the page doesn't exist"
        if access.closed(url):
            return "unknown", str(e)  # a site that refused the app isn't opened in the browser to get around it
        failed = str(e)
    rendered = browser.render(url, ad=True)
    if rendered:
        state, note = _judge(url, rendered[0], rendered[1], title)
        if state != "unknown":
            return state, f"{note} (opened in a browser)"
    if plain and plain[0] != "unknown":
        return plain
    if rendered:
        seen = browser.look(rendered[0], rendered[1], title, company)
        if seen and seen["state"] != "unclear":
            return seen["state"], f"the model read {_host(rendered[0])} in a browser: {seen['reason'][:150]}"
    return plain or ("unknown", failed)


def _judge(url: str, final: str, html: str, title: str | None) -> tuple[str, str]:
    """The rules on one page: ("open" | "gone" | "unknown", why)."""
    text = fetch.html_to_text(html)[1] if html else ""
    notice = CLOSED_NOTICE.search(text)  # before the ad's data, which a closed Teamtailor ad still carries
    if notice:
        return "gone", f'{_host(final)} says "{notice.group(0)}"'
    jp = fetch.jobposting_jsonld(html) if html else None
    if jp:
        until = (str(jp.get("validThrough") or ""))[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", until) and until < date.today().isoformat():
            return "gone", f"{_host(url)} says the listing ended {until}"
        return "open", f"up on {_host(final)}"
    if _WORKDAY_JOB.search(_host(final)) and "/job/" in urlparse(final).path:
        return "gone", f"the ad is no longer on {_host(final)}"  # a Workday ad page always carries the ad as data
    if _host(final) == "jobindex.dk" and "jix_robotjob--area" in html:
        return "open", "up on jobindex.dk"  # the board's own card for the job; an expired one says so (CLOSED_NOTICE)
    built = _next_data(html, title, _host(final)) if html else None
    if built:
        return built
    page_title = _page_title(html) if html else ""
    if _ERROR_TITLE.search(page_title) and not _title_on_page(title, page_title):
        return "gone", f'{_host(final)} shows an error page ("{page_title[:60]}")'
    text = f"{page_title}\n{text}"  # a page built in the browser often names the job only in its title
    if _moved_away(url, final):
        return "gone", f"the address now leads to {final[:120]}"
    on_page = _title_on_page(title, text)
    m = GONE_WORDS.search(text)
    if m and (len(text) < SHORT_PAGE or not on_page):
        return "gone", f'{_host(final)} says "{m.group(0)}"'
    if on_page:
        return "open", f"up on {_host(final)}"
    return "unknown", f"couldn't tell from {_host(final)} (the page may be built in the browser)"


def _addresses(job: dict) -> list[str]:
    """The ad's own address first, then where else it was found."""
    rows = db.q(jobs.COPIES_OF + "SELECT id, url, link_locked FROM jobs WHERE (id = ?1 OR id IN (SELECT id FROM copies)) "
                "AND url LIKE 'http%' ORDER BY id = ?1 DESC, id", (job["id"],))  # its copies, and theirs
    urls = [r["url"] for r in rows if not r["link_locked"]]
    return list(dict.fromkeys(urls))[:MAX_COPIES]


def _apply_pages(job: dict, seen: list[str]) -> list[str]:
    """Where the ad sends you to apply. A board's copy often expires while the employer's own page still takes
    applications (Jobindex itself says to click through and see), so these are looked at before calling an ad gone."""
    rows = db.q(jobs.COPIES_OF + "SELECT apply_url FROM jobs WHERE (id = ?1 OR id IN (SELECT id FROM copies)) "
                "AND apply_url LIKE 'http%' ORDER BY id = ?1 DESC, id", (job["id"],))
    urls = [r["apply_url"] for r in rows if r["apply_url"] not in seen]
    return list(dict.fromkeys(urls))[:MAX_COPIES]


def check_job(job_id: int) -> dict:
    """Look at the ad (and its copies) and record what was found: {"state", "note"}."""
    job = db.q1("SELECT * FROM jobs WHERE id = ?", (job_id,))
    if not job:
        return {"state": "unknown", "note": "job deleted"}
    if job["duplicate_of"]:  # a copy set aside: its original stands for it
        return check_job(job["duplicate_of"])
    addresses = _addresses(job)
    found = [(url, *page_state(url, job["title"], job["company_name"])) for url in addresses]
    if any(f[1] == "gone" for f in found) and not any(f[1] == "open" for f in found):
        found += [(url, *page_state(url, job["title"], job["company_name"])) for url in _apply_pages(job, addresses)]
    up = [f for f in found if f[1] == "open"]
    gone = [f for f in found if f[1] == "gone"]
    if up:
        state, note = "open", up[0][2] + (f" (gone from {_host(gone[0][0])})" if gone else "")
    elif gone and (gone[0][0] == job["url"] or len(gone) == len(found)):
        state, note = "gone", gone[0][2]
    else:
        state, note = "unknown", (found[0][2] if found else "no address the app may open")
    patch: dict = {"checked_at": db.now(), "check_note": note[:300]}
    read_again = False
    if state == "open":
        patch["gone_at"] = None
        # Up after the day the job board was to take its listing down: the board renewed it, so that day no longer
        # says anything, and the job is open until its ad is found gone (2026-12-11: 18 "apply soon" jobs had left
        # the inbox on such a day, one of them ranked 74 and seen up five days after it).
        d = db.jload(job["details"], {}) or {}
        if not job["deadline"] and (d.get("listing_ends") or "9999") < date.today().isoformat():
            d.pop("listing_ends")
            patch["details"] = db.jdump(d)
        # Found gone when it was first read, and up now: it was never read, so it is read after all. Once: if the
        # reading calls it gone again, it waits for you among the jobs the app couldn't read.
        if (job["gone_at"] and job["parse_status"] == "error" and (job["parse_error"] or "").startswith("The ad is gone")
                and job["status"] in ("new", "shortlisted") and not d.get("read_again")):
            d["read_again"] = db.now()
            patch.update(parse_status="pending", parse_error=None, details=db.jdump(d))
            read_again = True
    elif state == "gone" and not job["open_said_at"]:
        patch["gone_at"] = job["gone_at"] or db.now()
    db.update("jobs", job_id, patch)
    if read_again:
        from . import tasks

        tasks.enqueue("parse_job", {"job_id": job_id}, ref=f"job:{job_id}")
    if state == "gone" and not job["gone_at"] and not job["open_said_at"]:
        _tell(job, note)
    return {"state": state, "note": note}


def _tell(job: dict, note: str) -> None:
    """A notification when an ad you've put work into is gone."""
    app = db.q1("SELECT status FROM applications WHERE job_id = ?", (job["id"],))
    if (app and app["status"] in ("drafting", "draft", "ready")) or job["status"] == "shortlisted":
        notify.send("A job ad is gone", f"{job['title']} at {job['company_name'] or '?'}: {note}.")


def is_gone(job: dict) -> bool:
    return bool(job.get("gone_at")) and not job.get("open_said_at")


def uncertain(job: dict) -> bool:
    """Checked, but neither seen up nor found gone: the page couldn't be read (blocked, built in the browser)."""
    return (bool(job.get("checked_at")) and not job.get("gone_at") and not job.get("open_said_at")
            and not (job.get("check_note") or "").startswith("up on"))


def seen_recently(job: dict, hours: float) -> bool:
    at = db.parse_ts(job.get("checked_at"))
    return bool(at) and (db.parse_ts(db.now()) - at).total_seconds() < hours * 3600


def still_up(job_id: int) -> bool:
    """Before writing: False when the ad is gone (looked at again unless that was just done)."""
    job = db.q1("SELECT * FROM jobs WHERE id = ?", (job_id,))
    if not job or job["open_said_at"]:
        return True
    if not seen_recently(job, BEFORE_WRITING_HOURS) or job["gone_at"]:
        try:
            check_job(job_id)
        except Exception:  # noqa: BLE001 - a failed check never stops the writing
            log.exception("checking job %s failed", job_id)
        job = db.q1("SELECT * FROM jobs WHERE id = ?", (job_id,))
    return not is_gone(job)


def to_check() -> list[int]:
    """The ads worth looking at now: applications not yet sent, shortlisted jobs, and the top of the inbox."""
    from . import rank

    due, gone_due = db.days_ago(CHECK_HOURS / 24), db.days_ago(GONE_RECHECK_HOURS / 24)
    ids = [r["id"] for r in db.q(
        "SELECT j.id FROM jobs j JOIN applications a ON a.job_id = j.id WHERE a.status IN ('drafting', 'draft', 'ready') "
        "AND (j.checked_at IS NULL OR (j.gone_at IS NULL AND j.checked_at < ?) OR j.checked_at < ?)", (due, gone_due))]
    ids += [r["id"] for r in db.q(
        "SELECT j.id FROM jobs j WHERE j.status = 'shortlisted' AND j.gone_at IS NULL AND NOT EXISTS "
        "(SELECT 1 FROM applications a WHERE a.job_id = j.id) AND (j.checked_at IS NULL OR j.checked_at < ?)", (due,))]
    inbox = db.q("SELECT j.* FROM jobs j WHERE j.status IN ('new', 'shortlisted') AND j.fit_score IS NOT NULL "
                 f"AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.job_id = j.id) AND {jobs.open_sql()}",
                 (date.today().isoformat(),))
    for r in rank.best_first(inbox)[:TOP_INBOX]:
        if (r["rank"]["score"] or 0) >= rank.POOR_BELOW and not seen_recently(r, CHECK_HOURS):
            ids.append(r["id"])
    # Jobs waiting for you to paste their ad: one whose ad is gone has nothing to paste and leaves that list
    # (2026-11-30: 12 of them were dead ads; unread, they have no score and never reached the top of the inbox).
    ids += [r["id"] for r in jobs.needing_text() if r.get("url") and not seen_recently(r, CHECK_HOURS)]
    ids += [r["id"] for r in second_looks() if not seen_recently(r, GONE_RECHECK_HOURS)]
    ids += old_undated()
    return list(dict.fromkeys(ids))


OLD_UNDATED_DAYS = 28  # an ad with no date at all, found this long ago…
OLD_UNDATED_EVERY = 14  # …is looked at this often (days)…
OLD_UNDATED_PER_LOOK = 10  # …a few at each regular look, the longest unseen first: 272 of them on 2026-12-11, so each
#                            is seen about once a month


def old_undated() -> list[int]:
    """Jobs in the inbox whose ad gives no date at all, neither a deadline nor a listing date: nothing ever closes
    them, and ranked below the watched part of the inbox they were never looked at again (2026-12-11: 282 of them,
    some found in early November). A few at each look, so the dead ones leave the inbox by themselves."""
    rows = db.q("SELECT j.id FROM jobs j WHERE j.status = 'new' AND j.duplicate_of IS NULL AND j.gone_at IS NULL "
                "AND j.open_said_at IS NULL AND j.deadline IS NULL AND json_extract(j.details, '$.listing_ends') IS NULL "
                "AND j.parse_status = 'parsed' AND j.url LIKE 'http%' AND j.link_locked = 0 AND j.created_at < ? "
                "AND (j.checked_at IS NULL OR j.checked_at < ?) "
                "AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.job_id = j.id) "
                "ORDER BY j.checked_at IS NOT NULL, j.checked_at, j.id LIMIT ?",
                (db.days_ago(OLD_UNDATED_DAYS), db.days_ago(OLD_UNDATED_EVERY), OLD_UNDATED_PER_LOOK))
    return [r["id"] for r in rows]


def second_looks(gone_days: float = GONE_LOOKS_DAYS) -> list[dict]:
    """Jobs in your list that dropped out of sight and get one more look a day for a while, so a page's bad day or a
    job board's bookkeeping doesn't hide a job for good. Both left the regular look the moment they dropped out
    (it only takes open jobs), so nothing ever looked at them again (2026-12-11).
    - Found gone in the last `gone_days` days, with its date still ahead (an error page on a site that was having a
      bad day hid a job with two months to its deadline).
    - No deadline of its own, and the day the job board was to take the listing down passed in the last
      LISTING_GRACE_DAYS days: boards renew those listings (check_job takes the day away when the ad is up).
    Only the ones you would miss: shortlisted, ranked where the inbox is watched, or never read though the listing
    gave a deadline that is still ahead."""
    from . import rank

    today = date.today().isoformat()
    mine = ("j.status IN ('new', 'shortlisted') AND j.duplicate_of IS NULL AND j.open_said_at IS NULL AND j.url LIKE 'http%' "
            "AND j.link_locked = 0 AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.job_id = j.id)")
    gone = db.q(f"SELECT j.* FROM jobs j WHERE {mine} AND j.gone_at >= ? "
                "AND COALESCE(j.deadline, json_extract(j.details, '$.listing_ends'), '9999-12-31') >= ?",
                (db.days_ago(gone_days), today))
    lapsed = db.q(f"SELECT j.* FROM jobs j WHERE {mine} AND j.gone_at IS NULL AND j.deadline IS NULL "
                  "AND json_extract(j.details, '$.listing_ends') < ? AND json_extract(j.details, '$.listing_ends') >= ?",
                  (today, db.days_ago(LISTING_GRACE_DAYS)[:10]))
    return [r for r in rank.annotate(gone + lapsed)
            if r["status"] == "shortlisted" or (r["rank"]["score"] or 0) >= rank.POOR_BELOW
            or (r["fit_score"] is None and (r["deadline"] or "") >= today)]


SECOND_LOOK_BACK_DAYS = 30


def second_look_once() -> int:
    """Once, when this arrives: the jobs found gone in the month before there was a second look get theirs. Queued
    like any ad check (no model), so it runs when you next have the app open."""
    from . import tasks

    if settings.get("state").get("second_look_done") or tasks.on_hold():  # on hold: at the next start instead
        return 0
    settings.update("state", {"second_look_done": db.now()})
    ids = [r["id"] for r in second_looks(gone_days=SECOND_LOOK_BACK_DAYS)]
    if ids:
        tasks.enqueue("check_ads", {"job_ids": ids}, ref="ads")
    return len(ids)


def check_many(job_ids: list[int] | None = None) -> dict:
    """The task: the given jobs, or every ad worth looking at now."""
    ids = job_ids if job_ids else to_check()
    out = {"checked": 0, "open": 0, "gone": 0, "unknown": 0}
    for job_id in ids:
        out[check_job(job_id)["state"]] += 1
        out["checked"] += 1
    if not job_ids:
        settings.update("state", {"ads_checked_at": db.now()})
    return out


def due() -> bool:
    """Time for the regular look (on start, then every CHECK_HOURS)."""
    at = db.parse_ts(settings.get("state").get("ads_checked_at"))
    return not at or (db.parse_ts(db.now()) - at).total_seconds() >= CHECK_HOURS * 3600


def queue_if_stale(job: dict) -> None:
    """Opening a job or an application: look at the ad if that hasn't been done for a while."""
    from . import tasks

    if job.get("url") and not job.get("link_locked") and not seen_recently(job, CHECK_HOURS):
        tasks.enqueue("check_ads", {"job_ids": [job["id"]]}, ref=f"job:{job['id']}")


UNSENT = ("drafting", "draft", "ready")


def removable(job: dict, app: dict | None) -> bool:
    """A job whose ad is gone can be removed while nothing has been sent for it."""
    return is_gone(job) and (not app or app["status"] in UNSENT)


def remove(job_id: int) -> dict | None:
    """Remove a job whose ad is gone: the job, your unsent application for it, and its copies from other places.
    One step in History, so it can be undone there. None when it can't be removed."""
    job = db.q1("SELECT * FROM jobs WHERE id = ?", (job_id,))
    app = db.q1("SELECT id, status FROM applications WHERE job_id = ?", (job_id,)) if job else None
    if not job or not removable(job, app):
        return None
    refs = [f"job:{job_id}"] + ([f"app:{app['id']}"] if app else [])
    db.ex(f"DELETE FROM tasks WHERE status = 'queued' AND ref IN ({','.join('?' * len(refs))})", refs)
    db.ex("DELETE FROM jobs WHERE duplicate_of = ?", (job_id,))
    db.ex("DELETE FROM jobs WHERE id = ?", (job_id,))  # the application goes with it
    return {"title": job["title"], "company": job["company_name"], "application": bool(app)}
