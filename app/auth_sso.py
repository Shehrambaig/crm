"""Sign in with Google or Slack, next to the Podio sign-in.

Both end exactly where the Podio callback ends: a company-domain email is mapped to a CRM user and
the same signed session cookie is set. Nothing else in the CRM changes.

    GET /auth/signin            the sign-in page (Google / Slack / Podio)
    GET /auth/google/login      -> Google     GET /auth/google/callback
    GET /auth/slack/login       -> Slack      GET /auth/slack/callback

Rules that keep this from widening access:
  - the provider must say the email is verified;
  - the email must be on CRM_ALLOWED_EMAIL_DOMAINS (the same rule the Podio sign-in uses);
  - the CRM user is found by EMAIL only. A display name is never used to find a user: people can
    edit their own Slack / Google name, and a matching name must not hand them someone else's role;
  - Slack: when SLACK_TEAM_ID is set, the sign-in must come from that workspace.

Settings (env): GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET (or google_client_id, google_client_secret); SLACK_CLIENT_ID,
SLACK_CLIENT_SECRET (the CRM's Slack app), optional SLACK_TEAM_ID. Redirect addresses to register
with each provider: {CRM_APP_URL}/auth/google/callback and {CRM_APP_URL}/auth/slack/callback.
"""
from __future__ import annotations

import html
import logging
import os
import secrets
from urllib.parse import urlencode

import httpx
from dotenv import dotenv_values
from fastapi import APIRouter, Cookie
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app import auth
from app.config import get_settings
from app.db import pool

log = logging.getLogger("crm.auth_sso")
router = APIRouter()
COOKIE = "crm_session"            # the same cookie main.py sets after a Podio sign-in
STATE_COOKIE = "crm_oauth_state"
_env_file: dict | None = None


def _env(key: str) -> str:
    global _env_file
    if _env_file is None:
        _env_file = dict(dotenv_values(".env"))
    return (os.environ.get(key) or _env_file.get(key) or "").strip()


def _google() -> tuple[str, str]:
    # either spelling: the .env on this project uses the lowercase pair
    return (_env("GOOGLE_OAUTH_CLIENT_ID") or _env("google_client_id")), (_env("GOOGLE_OAUTH_CLIENT_SECRET") or _env("google_client_secret"))


def _slack() -> tuple[str, str]:
    s = get_settings()
    return (s.slack_client_id or _env("SLACK_CLIENT_ID")), (getattr(s, "slack_client_secret", None) or _env("SLACK_CLIENT_SECRET"))


def _slack_ready() -> bool:
    """Slack sign-in is offered only once SLACK_SIGNIN=1: the Slack app needs the redirect address and
    the openid/email/profile scopes first, and until then Slack refuses every attempt."""
    return all(_slack()) and _env("SLACK_SIGNIN") == "1"


def _base() -> str:
    return get_settings().crm_app_url.rstrip("/")


def _secure() -> bool:
    return _base().startswith("https")


def _start(url: str, params: dict) -> RedirectResponse:
    """Send the browser to the provider with a one-time state value it must bring back."""
    state = secrets.token_urlsafe(24)
    resp = RedirectResponse(f"{url}?{urlencode({**params, 'state': state})}")
    resp.set_cookie(STATE_COOKIE, state, httponly=True, samesite="lax", secure=_secure(), max_age=600, path="/auth/")
    return resp


def _fail(why: str) -> RedirectResponse:
    resp = RedirectResponse(f"{_base()}/auth/signin?error={why}")
    resp.delete_cookie(STATE_COOKIE, path="/auth/")
    return resp


async def _finish(email: str | None, verified: bool, name: str | None, provider: str) -> RedirectResponse:
    email = (email or "").strip().lower()
    if not email or not verified:
        return _fail("unverified")
    if not auth.email_domain_allowed(email):
        log.warning("%s sign-in refused: %s is not a company address", provider, email.rsplit("@", 1)[-1])
        return _fail("domain")
    async with pool().acquire() as conn:
        user = await auth.map_employee(conn, None, email, None)      # by email only, never by name
    if not user:
        return _fail("unauthorized")
    if name and (not user.get("name") or user["name"] == email.split("@")[0]):
        user = {**user, "name": name}                                 # a nicer display name for someone not on the roster
    resp = RedirectResponse(_base())
    resp.set_cookie(COOKIE, auth.issue_jwt(user), httponly=True, samesite="lax", secure=_secure(),
                    max_age=auth.SESSION_DAYS * 86400, path="/")
    resp.delete_cookie(STATE_COOKIE, path="/auth/")
    log.info("%s sign-in: %s", provider, email)
    return resp


def _state_ok(state: str | None, cookie: str | None) -> bool:
    return bool(state and cookie and secrets.compare_digest(state, cookie))


# ---- Google ----------------------------------------------------------------------------
@router.get("/auth/google/login")
async def google_login() -> RedirectResponse:
    cid, secret = _google()
    if not (cid and secret):
        return _fail("google_off")
    params = {"client_id": cid, "redirect_uri": f"{_base()}/auth/google/callback", "response_type": "code",
              "scope": "openid email profile", "prompt": "select_account"}
    domains = sorted(auth._allowed_domains())
    if len(domains) == 1:
        params["hd"] = domains[0]            # only a hint to Google's account picker; the real check is in _finish
    return _start("https://accounts.google.com/o/oauth2/v2/auth", params)


@router.get("/auth/google/callback")
async def google_callback(code: str | None = None, state: str | None = None, error: str | None = None,
                          crm_oauth_state: str | None = Cookie(default=None)) -> RedirectResponse:
    cid, secret = _google()
    if error or not code or not (cid and secret):
        return _fail("cancelled" if error else "google_off")
    if not _state_ok(state, crm_oauth_state):
        return _fail("state")
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            tok = (await c.post("https://oauth2.googleapis.com/token", data={
                "code": code, "client_id": cid, "client_secret": secret,
                "redirect_uri": f"{_base()}/auth/google/callback", "grant_type": "authorization_code"})).json()
            if not tok.get("access_token"):
                return _fail("provider")
            info = (await c.get("https://openidconnect.googleapis.com/v1/userinfo",
                                headers={"Authorization": f"Bearer {tok['access_token']}"})).json()
    except Exception:  # noqa: BLE001
        log.exception("google sign-in failed")
        return _fail("provider")
    return await _finish(info.get("email"), info.get("email_verified") in (True, "true"), info.get("name"), "google")


# ---- Slack (Sign in with Slack, OpenID Connect) -------------------------------------------
@router.get("/auth/slack/login")
async def slack_login() -> RedirectResponse:
    cid, secret = _slack()
    if not _slack_ready():
        return _fail("slack_off")
    params = {"client_id": cid, "redirect_uri": f"{_base()}/auth/slack/callback", "response_type": "code",
              "scope": "openid email profile", "nonce": secrets.token_urlsafe(12)}
    if _env("SLACK_TEAM_ID"):
        params["team"] = _env("SLACK_TEAM_ID")
    return _start("https://slack.com/openid/connect/authorize", params)


@router.get("/auth/slack/callback")
async def slack_callback(code: str | None = None, state: str | None = None, error: str | None = None,
                         crm_oauth_state: str | None = Cookie(default=None)) -> RedirectResponse:
    cid, secret = _slack()
    if error or not code or not (cid and secret):
        return _fail("cancelled" if error else "slack_off")
    if not _state_ok(state, crm_oauth_state):
        return _fail("state")
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            tok = (await c.post("https://slack.com/api/openid.connect.token", data={
                "code": code, "client_id": cid, "client_secret": secret,
                "redirect_uri": f"{_base()}/auth/slack/callback", "grant_type": "authorization_code"})).json()
            if not tok.get("ok") or not tok.get("access_token"):
                log.warning("slack sign-in: token exchange refused: %s", tok.get("error"))
                return _fail("provider")
            info = (await c.get("https://slack.com/api/openid.connect.userInfo",
                                headers={"Authorization": f"Bearer {tok['access_token']}"})).json()
    except Exception:  # noqa: BLE001
        log.exception("slack sign-in failed")
        return _fail("provider")
    if not info.get("ok", True):
        return _fail("provider")
    want = _env("SLACK_TEAM_ID")
    if want and info.get("https://slack.com/team_id") != want:
        return _fail("workspace")
    return await _finish(info.get("email"), info.get("email_verified") in (True, "true"), info.get("name"), "slack")


# ---- the sign-in page ------------------------------------------------------------------
ERRORS = {
    "domain": "That account isn't a company address. Use your company email.",
    "unverified": "That account's email isn't verified, so it can't be used to sign in.",
    "unauthorized": "That account isn't allowed into the CRM. Ask an admin to add you.",
    "workspace": "That Slack account is from a different workspace.",
    "state": "The sign-in took too long or was opened twice. Please try again.",
    "cancelled": "Sign-in was cancelled.",
    "provider": "The sign-in service didn't answer properly. Please try again.",
    "google_off": "Google sign-in isn't set up yet.",
    "slack_off": "Slack sign-in isn't set up yet.",
}
PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign in</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#f4f6f8;font:15px/1.5 -apple-system,"Segoe UI",Roboto,sans-serif;color:#1c2630}
main{width:min(380px,92vw);background:#fff;border:1px solid #e3e7ec;border-radius:14px;padding:30px 28px}
h1{font-size:20px;margin:0 0 4px}p{margin:0 0 20px;color:#6b7785}
a.b{display:block;text-align:center;text-decoration:none;color:#1c2630;border:1px solid #cfd6de;border-radius:9px;padding:11px 14px;margin-top:10px;font-weight:600}
a.b:hover{background:#f6f8fa}a.b:focus-visible{outline:2px solid #2f6fed;outline-offset:2px}
a.off{color:#9aa5b1;pointer-events:none;font-weight:400}.err{background:#fdecea;border:1px solid #f3c1bb;border-radius:9px;padding:10px 12px;margin-bottom:16px}
small{display:block;margin-top:18px;color:#6b7785}</style></head><body><main>
<h1>Sign in to the CRM</h1><p>Use your company account.</p>__ERR__
__GOOGLE____SLACK__<a class="b" href="/api/auth/login">Continue with Podio</a>
<small>Only company email addresses are let in.</small></main></body></html>"""


@router.get("/auth/signin", response_class=HTMLResponse)
async def signin(error: str | None = None) -> HTMLResponse:
    def btn(on: bool, href: str, label: str) -> str:
        return f'<a class="b" href="{href}">{label}</a>' if on else f'<a class="b off" aria-disabled="true">{label} (not set up yet)</a>'
    err = f'<div class="err" role="alert">{html.escape(ERRORS.get(error or "", "Sign-in failed. Please try again."))}</div>' if error else ""
    page = (PAGE.replace("__ERR__", err).replace("__GOOGLE__", btn(all(_google()), "/auth/google/login", "Continue with Google"))
            .replace("__SLACK__", btn(_slack_ready(), "/auth/slack/login", "Continue with Slack")))
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


# ---- buttons on the CRM's own login screen -------------------------------------------------
# The web app's login screen has one link, "Sign in with Podio". This small script, loaded by one
# line in index.html, adds a matching link under it for each provider that is set up. It copies the
# Podio link's own styling, so it fits whichever build of the web app is live, and does nothing
# once the web app ships these buttons itself.
BUTTONS_JS = """(function () {
  var providers = __PROVIDERS__;
  function add() {
    var podio = document.querySelector('a[href$="/api/auth/login"]');
    if (!podio || document.querySelector('a[data-sso]') || document.querySelector('a[href*="/auth/google/login"]')) return;
    var after = podio;
    providers.forEach(function (p) {
      var a = podio.cloneNode(false);
      a.href = p.href; a.textContent = "Sign in with " + p.name; a.setAttribute("data-sso", p.name);
      a.style.marginTop = "12px"; a.style.animationDelay = "";
      after.insertAdjacentElement("afterend", a); after = a;
    });
  }
  new MutationObserver(add).observe(document.documentElement, { childList: true, subtree: true });
  add();
})();"""


@router.get("/auth/login-buttons.js")
async def login_buttons() -> Response:
    import json
    providers = []
    if all(_google()):
        providers.append({"name": "Google", "href": "/auth/google/login"})
    if _slack_ready():
        providers.append({"name": "Slack", "href": "/auth/slack/login"})
    return Response(BUTTONS_JS.replace("__PROVIDERS__", json.dumps(providers)), media_type="application/javascript",
                    headers={"Cache-Control": "no-cache"})


# ---- privacy policy for the CRM Phone browser extension (the Chrome Web Store asks for a public link) ----
PRIVACY = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CRM Phone: privacy policy</title><style>
body{margin:0;background:#f4f6f8;font:16px/1.6 -apple-system,"Segoe UI",Roboto,sans-serif;color:#1c2630}
main{max-width:720px;margin:0 auto;padding:40px 22px 60px}h1{font-size:26px;margin:0 0 4px}h2{font-size:18px;margin:28px 0 6px}
p,li{color:#33404d}.d{color:#6b7785;margin:0 0 20px}</style></head><body><main>
<h1>CRM Phone: privacy policy</h1><p class="d">360 Home Offers &middot; last updated 23 December 2026</p>
<p>CRM Phone is a browser extension for staff of 360 Home Offers. It lets a signed-in team member receive phone calls that the company's CRM passes to them, and shows the notes for that call. It is not offered to the public.</p>
<h2>What the extension handles</h2><ul>
<li><b>Your CRM sign-in.</b> It uses the session your browser already has with crm.360homeoffers.com to confirm who you are. It never sees or stores your password.</li>
<li><b>Call audio.</b> While you are on a call, your microphone audio and the caller's audio are carried by Twilio, the company's phone provider. The microphone is used only during a call you answered. The extension does not record or store audio.</li>
<li><b>Call notes.</b> When a call is passed to you, the extension shows the caller's name, phone number, property address and the answers collected earlier in the call. This comes from the CRM, is shown on screen, and is not saved by the extension.</li>
<li><b>Status.</b> About every 30 seconds it tells the CRM whether you are available and whether your phone line is connected, with the extension's version and, if the line is down, the error message.</li>
<li><b>Settings.</b> Your "taking pass-offs" switch is stored in your browser.</li></ul>
<h2>What it does not do</h2><ul>
<li>It does not read your browsing history or the pages you visit. It can only contact crm.360homeoffers.com and the phone provider.</li>
<li>It contains no advertising or analytics, and no data is sold or shared with anyone for their own use.</li>
<li>Data is not used for anything unrelated to receiving these calls.</li></ul>
<h2>Who receives data</h2><p>The company's own CRM, and Twilio as the phone provider that connects the call. Calls may be recorded by the CRM under the company's own call-recording practice; that recording is not made by the extension.</p>
<h2>Removing it</h2><p>Removing the extension from Chrome deletes its stored setting. For questions, or to ask about data held in the CRM, contact your CRM administrator at 360 Home Offers.</p>
</main></body></html>"""


@router.get("/auth/crm-phone-privacy", response_class=HTMLResponse)
async def crm_phone_privacy() -> HTMLResponse:
    return HTMLResponse(PRIVACY)
