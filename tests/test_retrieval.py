"""Retrieval: chunks, BM25 and embeddings via a fake Ollama."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np
import pytest

from career_agent import db, ingest, profile, retrieval, settings, tracker, writer

from .conftest import CV_TEXT, JOB_TEXT, approve_waiting


# ---------- a fake Ollama embedding endpoint: bag-of-words vectors, good enough to test ranking ----------

VOCAB = ["scrum", "betaling", "payment", "sql", "budget", "novo", "danske", "team", "bage", "kage"]


def _vec(text: str) -> list[float]:
    t = text.lower()
    v = np.array([t.count(w) for w in VOCAB] + [1e-3], dtype=np.float32)
    return (v / np.linalg.norm(v)).tolist()


class _FakeOllama(BaseHTTPRequestHandler):
    calls = 0

    def do_GET(self):  # noqa: N802
        self._json({"models": [{"name": "bge-m3:latest"}]})

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        _FakeOllama.calls += 1
        self._json({"embeddings": [_vec(x) for x in body["input"]]})

    def _json(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


@pytest.fixture()
def ollama(fake):
    httpd = HTTPServer(("127.0.0.1", 0), _FakeOllama)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    settings.update("llm", {"ollama_url": f"http://127.0.0.1:{httpd.server_port}"})
    retrieval.embeddings_available(force=True)
    yield httpd
    httpd.shutdown()
    retrieval._avail.update(at=0.0, ok=False, key=None)


def test_chunking_and_keyword_search_without_embeddings(fake):
    settings.update("llm", {"ollama_url": "http://127.0.0.1:9"})  # nothing listening: keyword search only
    retrieval.embeddings_available(force=True)
    long_text = "\n\n".join(f"Afsnit {n}. " + ("Vi arbejdede med betalinger og Scrum i teamet. " * 12) for n in range(10))
    chunks = retrieval.split_chunks(long_text)
    assert len(chunks) > 3 and all(len(c) <= retrieval.CHUNK_HARD_MAX for c in chunks)
    doc_id, _ = ingest.import_bytes("cv.txt", CV_TEXT.encode())
    assert db.scalar("SELECT COUNT(*) FROM chunks WHERE document_id = ?", (doc_id,)) >= 1, "imports are split into passages"
    hits = retrieval.search_chunks("Copenhagen Business School uddannelse", k=1)
    assert hits and "Copenhagen Business School" in hits[0]["text"]
    assert retrieval.status()["available"] is False


def test_hybrid_ranking_and_job_relevant_digest(ollama):
    for k in range(40):
        db.insert("facts", {"category": "project", "title": f"Bagte kage til {k} kollegaer", "detail": "kage bage",
                            "created_at": db.now()})
    db.insert("facts", {"category": "project", "title": "Scrum team for payments", "detail": "SQL og betaling i Danske Bank",
                        "created_at": db.now()})
    db.insert("facts", {"category": "experience", "title": "Product Owner", "organization": "Danske Bank", "created_at": db.now()})
    facts = db.q("SELECT * FROM facts WHERE category = 'project'")
    order = retrieval.rank_facts("Erfaring med Scrum, SQL og betalinger", facts)
    best = db.q1("SELECT id FROM facts WHERE title = 'Scrum team for payments'")["id"]
    assert order[0] == best
    digest = profile.facts_digest(1200, query="Erfaring med Scrum, SQL og betalinger")
    assert f"[#{best}]" in digest, "with a tight budget, the fact relevant to the job is kept"
    assert "Product Owner" in digest and "less relevant to this job" in digest
    assert retrieval.embed_pending()["facts"] == 42
    calls = _FakeOllama.calls
    retrieval.embed_pending()
    assert _FakeOllama.calls == calls, "unchanged facts aren't embedded again"


def test_long_documents_are_read_in_parts(fake, monkeypatch):
    parts = profile.analysis_parts(("Linje med tekst om projekter. " * 40 + "\n\n") * 30, 4000)
    assert len(parts) > 1 and all(len(p) <= 4000 for p in parts)
    doc_id, _ = ingest.import_bytes("lang rapport.txt", (CV_TEXT + "\n\n" + ("Fyld. " * 9000)).encode())
    real = profile._limits
    monkeypatch.setattr(profile, "_limits", lambda: {**real(), "doc_chars": 20000})  # force several parts
    profile.analyze_document(doc_id)
    approve_waiting()
    calls = [c for c in fake.calls if c[2] is profile.ANALYZE_SCHEMA]
    assert len(calls) >= 3 and "part 1 of" in calls[0][1]


def test_fact_check_finds_evidence_in_documents(fake):
    doc_id, _ = ingest.import_bytes("cv.txt", CV_TEXT.encode())
    profile.analyze_document(doc_id)
    approve_waiting()
    # A reference from the employer: a paper about your work. Your own CV and letters are not evidence (2026-12-11).
    ref_id, _ = ingest.import_bytes("udtalelse.txt", "Udtalelse fra Danske Bank.\n\nSara ledte et team på 8 udviklere.".encode())
    db.update("documents", ref_id, {"kind": "reference", "authored": 0, "status": "analyzed"})
    retrieval.index_document(ref_id)
    job_id = __import__("career_agent").jobs.add_from_text(JOB_TEXT)
    __import__("career_agent").jobs.parse(job_id, use_text=True)
    app_id = __import__("career_agent").jobs.create_application(job_id)
    writer.draft(app_id)
    claims = db.jload(tracker.app_with_job(app_id)["claims"])
    sourced = [c for c in claims["claims"] if c.get("source")]
    assert len(sourced) == 1, "only the claim the reference really backs gets a source"
    assert "8 udviklere" in sourced[0]["text"]
    assert sourced[0]["source"]["document_id"] == ref_id and sourced[0]["status"] == "supported"
    assert any(c["status"] == "unsupported" and "12 udviklere" in c["text"] for c in claims["claims"])
