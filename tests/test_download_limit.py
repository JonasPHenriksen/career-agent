"""No download is read without end (fetch._send). Shown against a real server on this machine: the limit is in how
an answer is read off the wire, which a stand-in for the request can't show."""
import gzip
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from career_agent import fetch

PAGE = "<html><body><h1>Udvikler søges</h1><p>Blåbærgrød på Ærø, 37 timer om ugen.</p></body></html>"
ZEROS = gzip.compress(b"0" * 20_000_000)  # 20 MB that travel as about 20 kB


class Site(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    asked: list = []

    def log_message(self, *a):  # quiet
        pass

    def answer(self, status: int, body: bytes = b"", **headers):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        if "Content_Length" not in headers:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def without_end(self, piece: bytes, pause: float = 0.0):
        """An answer with no length that goes on until the reader hangs up."""
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            for _ in range(200_000):
                self.wfile.write(piece)
                self.wfile.flush()
                if pause:
                    time.sleep(pause)
        except OSError:
            Site.asked.append("hung up on " + self.path)

    def do_GET(self):
        Site.asked.append(self.path)
        if self.path == "/page":
            self.answer(200, gzip.compress(PAGE.encode()), Content_Type="text/html; charset=utf-8", Content_Encoding="gzip")
        elif self.path == "/latin1":
            self.answer(200, PAGE.encode("iso-8859-1"), Content_Type="text/html; charset=iso-8859-1")
        elif self.path == "/plain":
            self.answer(200, PAGE.encode(), Content_Type="text/html")
        elif self.path == "/moved":
            self.answer(302, Location="/page")
        elif self.path == "/says-it-is-huge":
            self.close_connection = True
            self.answer(200, b"<p>start</p>", Content_Type="text/html", Content_Length=str(10 ** 10))
        elif self.path == "/without-end":
            self.without_end(b"<p>Vi soeger en udvikler.</p>" * 2000)
        elif self.path == "/drip":
            self.without_end(b"<p>.</p>", pause=0.05)
        elif self.path == "/packed-small":
            self.answer(200, ZEROS, Content_Type="text/html", Content_Encoding="gzip")
        elif self.path == "/packed-twice":
            self.answer(200, gzip.compress(ZEROS), Content_Type="text/html", Content_Encoding="gzip, gzip")
        else:
            self.answer(404)

    def do_POST(self):
        sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        Site.asked.append(("POST", self.path, json.loads(sent or b"null"), self.headers.get("Accept")))
        if self.path == "/jobs":
            self.answer(200, json.dumps({"total": 2, "jobPostings": [{"title": "Udvikler"}]}).encode(), Content_Type="application/json")
        elif self.path == "/jobs-moved":
            self.answer(307, Location="/jobs")
        else:
            self.answer(404)


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def site(server, monkeypatch, fake):
    """The server, counted as a site on the internet (it is on this machine, which the app otherwise never reads),
    with no robots rules and no waiting between requests."""
    Site.asked.clear()
    monkeypatch.setattr(fetch, "public", lambda url: True)
    monkeypatch.setattr(fetch, "_robots_say_no", lambda url: None)
    monkeypatch.setattr(fetch, "SITE_GAP", 0)
    return server


def test_an_ordinary_answer_reads_exactly_as_before(site):
    for path in ("/page", "/latin1", "/plain"):
        r = fetch.get(site + path)
        plain = fetch.httpx2.get(site + path)  # the library reading the whole answer by itself, as the app did
        assert r.status_code == 200 and r.text == PAGE == plain.text and r.content == plain.content, path
        assert str(r.url) == site + path and r.headers["content-type"] == plain.headers["content-type"]
        assert "content-encoding" not in r.headers and int(r.headers["content-length"]) == len(r.content)
    assert fetch.get(site + "/moved").text == PAGE and Site.asked[-2:] == ["/moved", "/page"], "the app follows it itself"
    with pytest.raises(fetch.FetchError) as e:
        fetch.get(site + "/nothing-here")
    assert e.value.gone


def test_a_request_is_never_sent_on_by_itself(site):
    r = fetch._get(site + "/moved", timeout=5)
    assert r.status_code == 302 and r.headers["location"] == "/page" and Site.asked == ["/moved"]
    Site.asked.clear()
    r = fetch._post(site + "/jobs-moved", timeout=5, json={"limit": 20})
    assert r.status_code == 307 and [a[1] for a in Site.asked] == ["/jobs-moved"], "nothing was posted to where it points"
    with pytest.raises(fetch.FetchError, match="has moved"):
        fetch.post_json(site + "/jobs-moved", {"limit": 20})


def test_a_job_list_asked_for_with_a_post_comes_back_as_before(site):
    data = fetch.post_json(site + "/jobs", {"limit": 20, "offset": 0}).json()
    assert data == {"total": 2, "jobPostings": [{"title": "Udvikler"}]}
    assert Site.asked == [("POST", "/jobs", {"limit": 20, "offset": 0}, "application/json")]


def test_an_answer_that_never_ends_is_given_up(site, monkeypatch):
    monkeypatch.setattr(fetch, "MAX_BYTES", 300_000)
    started = time.monotonic()
    with pytest.raises(fetch.FetchError, match="too big") as e:
        fetch.get(site + "/without-end")
    assert not e.value.connection and not e.value.later, "trying again would only download it again"
    assert time.monotonic() - started < 10
    for _ in range(50):  # the app hung up: the site isn't left sending
        if "hung up on /without-end" in Site.asked:
            break
        time.sleep(0.1)
    assert "hung up on /without-end" in Site.asked


def test_an_answer_that_says_it_is_huge_is_not_read_at_all(site):
    with pytest.raises(fetch.FetchError, match="too big.*over 25 MB"):
        fetch.get(site + "/says-it-is-huge")


def test_a_small_packed_answer_cannot_unfold_into_a_huge_one(site, monkeypatch):
    assert len(ZEROS) < 30_000
    assert len(fetch.get(site + "/packed-small").content) == 20_000_000, "under the limit it is read"
    monkeypatch.setattr(fetch, "MAX_BYTES", 5_000_000)
    with pytest.raises(fetch.FetchError, match="too big"):
        fetch.get(site + "/packed-small")
    with pytest.raises(fetch.FetchError, match="packed its answer several times"):
        fetch.get(site + "/packed-twice")


def test_an_answer_that_comes_a_drop_at_a_time_is_given_up(site, monkeypatch):
    monkeypatch.setattr(fetch, "MAX_SECONDS", 1)
    started = time.monotonic()
    with pytest.raises(fetch.FetchError, match="took too long to answer") as e:
        fetch.get(site + "/drip")
    assert e.value.connection, "like a site that doesn't answer: worth another try later"
    assert 1 <= time.monotonic() - started < 6
    from career_agent import tasks

    assert tasks.is_transient(e.value) and tasks.is_passing(str(e.value))


def test_every_request_to_a_site_goes_through_the_limit():
    asks = re.compile(r"httpx2\.(?:get|post|put|head|request|stream|Client|AsyncClient)\(")
    folder = Path(fetch.__file__).parent
    assert asks.findall(folder.joinpath("fetch.py").read_text()) == ["httpx2.stream("], "only in _send"
    # Everything else that reaches a site does it through fetch. What still talks to httpx2 itself is the code for a
    # model server on this computer (Ollama), which is not a site.
    own_server = {"retrieval.py", "tasks.py", "__init__.py", "providers.py"}
    for file in sorted(folder.rglob("*.py")):
        if file.name != "fetch.py" and asks.search(file.read_text()):
            assert file.name in own_server, f"{file.name} asks a site without fetch's limits"
