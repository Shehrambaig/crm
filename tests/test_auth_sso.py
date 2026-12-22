"""Sign in with Google / Slack: who gets a session, and who is refused."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import auth, auth_sso


class _Resp:
    def __init__(self, data): self._d = data
    def json(self): return self._d


class _Http:
    """Stands in for the provider: token exchange, then the profile."""
    profile: dict = {}
    token: dict = {"ok": True, "access_token": "tok"}
    posted: list = []

    def __init__(self, *a, **k): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def post(self, url, data=None): _Http.posted.append((url, data)); return _Resp(_Http.token)
    async def get(self, url, headers=None): return _Resp(_Http.profile)


class _Pool:
    def acquire(self): return self
    async def __aenter__(self): return object()
    async def __aexit__(self, *a): return False


@pytest.fixture
def client(monkeypatch):
    seen = []

    async def map_employee(conn, podio_id, email, name):
        seen.append((podio_id, email, name))
        return {"name": email.split("@")[0], "email": email, "team": "unknown", "role": None, "avatar": None,
                "podio_user_id": None, "employee_id": None, "is_manager": False}

    env = {"GOOGLE_OAUTH_CLIENT_ID": "gid", "GOOGLE_OAUTH_CLIENT_SECRET": "gsec", "SLACK_CLIENT_ID": "sid",
           "SLACK_CLIENT_SECRET": "ssec", "SLACK_TEAM_ID": "T1"}
    monkeypatch.setattr(auth_sso, "_env", lambda k: env.get(k, ""))
    monkeypatch.setattr(auth_sso, "_slack", lambda: ("sid", "ssec"))
    monkeypatch.setattr(auth_sso, "_slack_ready", lambda: True)
    monkeypatch.setattr(auth_sso, "_base", lambda: "https://crm.example.com")
    monkeypatch.setattr(auth_sso.httpx, "AsyncClient", _Http)
    monkeypatch.setattr(auth_sso, "pool", lambda: _Pool())
    monkeypatch.setattr(auth, "map_employee", map_employee)
    monkeypatch.setattr(auth, "_allowed_domains", lambda: {"example.com"})
    monkeypatch.setattr(auth, "_secret", lambda: "test-secret-test-secret-test-secret")
    _Http.token = {"ok": True, "access_token": "tok"}
    _Http.posted = []
    app = FastAPI(); app.include_router(auth_sso.router)
    c = TestClient(app, base_url="https://crm.example.com", follow_redirects=False)
    c.seen = seen
    return c


def _begin(c, provider):
    r = c.get(f"/auth/{provider}/login")
    assert r.status_code == 307
    loc = r.headers["location"]
    state = loc.split("state=")[1].split("&")[0]
    return loc, state


def test_google_signs_in_a_verified_company_address_by_email_only(client):
    loc, state = _begin(client, "google")
    assert loc.startswith("https://accounts.google.com/o/oauth2/v2/auth?") and "hd=example.com" in loc
    assert "redirect_uri=https%3A%2F%2Fcrm.example.com%2Fauth%2Fgoogle%2Fcallback" in loc
    _Http.profile = {"email": "Dana@Example.com", "email_verified": True, "name": "Some Manager"}
    r = client.get(f"/auth/google/callback?code=abc&state={state}")
    assert r.status_code == 307 and r.headers["location"] == "https://crm.example.com"
    session = [h for h in r.headers.get_list("set-cookie") if h.startswith("crm_session=")][0]
    assert "HttpOnly" in session and "Secure" in session
    user = auth.verify_jwt(session.split("crm_session=")[1].split(";")[0])
    assert user["email"] == "dana@example.com"
    assert client.seen == [(None, "dana@example.com", None)]        # the display name was never used to find a user


@pytest.mark.parametrize("profile,why", [
    ({"email": "dana@gmail.com", "email_verified": True}, "domain"),
    ({"email": "dana@example.com", "email_verified": False}, "unverified"),
    ({"email_verified": True}, "unverified"),
])
def test_google_refuses_outsiders_and_unverified(client, profile, why):
    _, state = _begin(client, "google")
    _Http.profile = profile
    r = client.get(f"/auth/google/callback?code=abc&state={state}")
    assert r.headers["location"].endswith(f"/auth/signin?error={why}")
    assert not any(h.startswith("crm_session=") for h in r.headers.get_list("set-cookie"))
    assert client.seen == []


def test_a_callback_without_the_matching_state_is_refused(client):
    _begin(client, "google")
    _Http.profile = {"email": "dana@example.com", "email_verified": True}
    assert client.get("/auth/google/callback?code=abc&state=forged").headers["location"].endswith("error=state")
    client.cookies.clear()
    assert client.get("/auth/slack/callback?code=abc&state=anything").headers["location"].endswith("error=state")
    assert _Http.posted == []                                        # the code was never even exchanged


def test_slack_signs_in_from_our_workspace_only(client):
    loc, state = _begin(client, "slack")
    assert loc.startswith("https://slack.com/openid/connect/authorize?") and "team=T1" in loc and "scope=openid+email+profile" in loc
    _Http.profile = {"ok": True, "email": "ali@example.com", "email_verified": True, "name": "Ali", "https://slack.com/team_id": "T1"}
    r = client.get(f"/auth/slack/callback?code=abc&state={state}")
    assert r.headers["location"] == "https://crm.example.com"
    assert _Http.posted[0][0] == "https://slack.com/api/openid.connect.token"
    _, state = _begin(client, "slack")
    _Http.profile = {"ok": True, "email": "ali@example.com", "email_verified": True, "https://slack.com/team_id": "T-OTHER"}
    assert client.get(f"/auth/slack/callback?code=abc&state={state}").headers["location"].endswith("error=workspace")


def test_slack_token_refusal_and_missing_setup(client, monkeypatch):
    _, state = _begin(client, "slack")
    _Http.token = {"ok": False, "error": "invalid_code"}
    assert client.get(f"/auth/slack/callback?code=abc&state={state}").headers["location"].endswith("error=provider")
    monkeypatch.setattr(auth_sso, "_env", lambda k: "")
    assert client.get("/auth/google/login").headers["location"].endswith("error=google_off")


def test_signin_page_shows_what_is_set_up(client, monkeypatch):
    page = client.get("/auth/signin?error=domain").text
    assert 'href="/auth/google/login"' in page and 'href="/auth/slack/login"' in page and 'href="/api/auth/login"' in page
    assert "isn&#x27;t a company address" in page
    monkeypatch.setattr(auth_sso, "_env", lambda k: "")
    assert "Continue with Google (not set up yet)" in client.get("/auth/signin").text
    assert "<script" not in client.get("/auth/signin?error=%3Cscript%3E").text.replace("</script>", "")


def test_slack_is_offered_only_when_switched_on(client, monkeypatch):
    monkeypatch.setattr(auth_sso, "_slack_ready", lambda: False)
    assert client.get("/auth/slack/login").headers["location"].endswith("error=slack_off")
    assert "Continue with Slack (not set up yet)" in client.get("/auth/signin").text
    js = client.get("/auth/login-buttons.js")
    assert js.headers["content-type"].startswith("application/javascript")
    assert '"/auth/google/login"' in js.text and "/auth/slack/login" not in js.text
    monkeypatch.setattr(auth_sso, "_slack_ready", lambda: True)
    assert '"/auth/slack/login"' in client.get("/auth/login-buttons.js").text


def test_privacy_page_is_public_and_names_what_is_handled(client):
    r = client.get("/auth/crm-phone-privacy")
    assert r.status_code == 200 and "microphone" in r.text and "does not record" in r.text
