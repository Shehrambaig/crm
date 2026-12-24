"""The extension's problem reports: one log line each, listed for admins, never open to the public."""
import logging

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.voice_agent import ext_api


def client(monkeypatch, user):
    monkeypatch.setattr(ext_api.auth, "verify_jwt", lambda tok: user if tok == "good" else None)
    ext_api.PROBLEMS.clear()
    app = FastAPI()
    app.include_router(ext_api.router)
    app.dependency_overrides[ext_api._admin] = lambda: user
    return TestClient(app)


def test_a_problem_is_logged_once_with_who_where_and_version(monkeypatch, caplog):
    c = client(monkeypatch, {"email": "ali@example.com"})
    c.cookies.set("crm_session", "good")
    with caplog.at_level(logging.WARNING):
        r = c.post("/api/voice-agent/ext/log", json={"where": "phone line", "message": "31005: connection\nerror", "page": "offscreen.html",
                                                       "version": "0.2.7", "stack": "at a\nat b", "extra": "x" * 900})
    assert r.status_code == 200
    line = [m for m in caplog.messages if m.startswith("extension problem")]
    assert len(line) == 1 and "ali@example.com" in line[0] and "v0.2.7 offscreen.html" in line[0] and "phone line" in line[0]
    assert "\n" not in line[0] and len(line[0]) < 900                 # one line, and a long report cannot flood the log
    got = c.get("/api/voice-agent/ext/problems").json()["problems"]
    assert got[0]["who"] == "ali@example.com" and got[0]["message"] == "31005: connection error" and got[0]["stack"] == "at a\nat b"


def test_reports_need_a_signed_in_user_and_the_list_keeps_only_the_newest(monkeypatch):
    c = client(monkeypatch, {"email": "ali@example.com"})
    assert c.post("/api/voice-agent/ext/log", json={"message": "x"}).status_code == 401      # not signed in: refused, nothing kept
    assert len(ext_api.PROBLEMS) == 0
    c.cookies.set("crm_session", "good")
    for i in range(520):
        ext_api.PROBLEMS.append({"at": i, "message": str(i)})
    assert len(ext_api.PROBLEMS) == 500 and ext_api.PROBLEMS[-1]["message"] == "519"
    got = c.get("/api/voice-agent/ext/problems").json()["problems"]
    assert len(got) == 200 and got[0]["message"] == "519"              # newest first
