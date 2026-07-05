"""Minimal, production-shaped async Podio REST client.

We deliberately do NOT use pypodio2/podio-py: both official SDKs were archived in
2022 (last real commit 2018, httplib2, broken on Python 3.12). This thin httpx
wrapper owns the only things a client really needs:

  * OAuth2 token acquisition + refresh (app-auth and password flows)
  * the "Authorization: OAuth2 <token>" header convention
  * rate-limit awareness: capture X-Rate-Limit-Remaining and back off on HTTP 420
    (Podio returns the NON-standard 420, not 429, when either the 1000/hr general
    or 250/hr "rate-limited" bucket is exhausted)

Reference for the API surface: developers.podio.com and the still-maintained
podio-community/podio-php.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

# Podio's throttle response. Standard libraries only special-case 429, so we must
# handle 420 explicitly or retries silently hammer the API.
RATE_LIMITED_STATUS = 420


@dataclass
class Token:
    access_token: str
    refresh_token: str | None
    expires_at: float  # epoch seconds

    @property
    def expired(self) -> bool:
        # refresh a minute early to avoid racing the 8-hour expiry mid-request
        return time.time() >= (self.expires_at - 60)


@dataclass
class RateState:
    """Last-seen rate-limit headers, for observability + client-side throttling."""

    limit: int | None = None
    remaining: int | None = None
    seen_at: float = field(default_factory=time.time)


class PodioError(RuntimeError):
    def __init__(self, status: int, body: Any):
        super().__init__(f"Podio API error {status}: {body}")
        self.status = status
        self.body = body


class PodioClient:
    """One client == one OAuth identity (one rate-limit bucket).

    Spin up separate clients for the primary and fallback API keys to shard heavy
    sync load across independent 1000/250-per-hour buckets.
    """

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        api_base: str = "https://api.podio.com",
        timeout: float = 30.0,
        max_420_retries: int = 4,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._api_base = api_base.rstrip("/")
        self._max_420_retries = max_420_retries
        self._http = httpx.AsyncClient(base_url=self._api_base, timeout=timeout)
        self._token: Token | None = None
        self._auth_lock = asyncio.Lock()
        self.rate = RateState()

    # ------------------------------------------------------------------ auth
    async def authenticate_app(self, app_id: int | str, app_token: str) -> Token:
        """App authentication (grant_type=app): scoped to a single app."""
        return await self._fetch_token(
            {
                "grant_type": "app",
                "app_id": str(app_id),
                "app_token": app_token,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            }
        )

    async def authenticate_password(self, username: str, password: str) -> Token:
        """Username/password flow: a real user token (cross-app, can delete)."""
        return await self._fetch_token(
            {
                "grant_type": "password",
                "username": username,
                "password": password,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            }
        )

    async def _refresh(self) -> Token:
        assert self._token and self._token.refresh_token
        return await self._fetch_token(
            {
                "grant_type": "refresh_token",
                "refresh_token": self._token.refresh_token,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            }
        )

    async def _fetch_token(self, data: dict[str, str]) -> Token:
        # /oauth/token/v2 expects a JSON object body (v1 used form-encoding).
        resp = await self._http.post("/oauth/token/v2", json=data)
        if resp.status_code != 200:
            raise PodioError(resp.status_code, _safe_body(resp))
        payload = resp.json()
        self._token = Token(
            access_token=payload["access_token"],
            refresh_token=payload.get("refresh_token"),
            expires_at=time.time() + int(payload.get("expires_in", 28800)),
        )
        return self._token

    async def _ensure_token(self) -> str:
        async with self._auth_lock:
            if self._token is None:
                raise PodioError(401, "client not authenticated; call authenticate_* first")
            if self._token.expired and self._token.refresh_token:
                await self._refresh()
            return self._token.access_token

    # --------------------------------------------------------------- request
    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        """Authenticated request with 420 backoff and rate-header capture."""
        for attempt in range(self._max_420_retries + 1):
            token = await self._ensure_token()
            headers = {"Authorization": f"OAuth2 {token}", **kwargs.pop("headers", {})}
            resp = await self._http.request(method, path, headers=headers, **kwargs)
            self._capture_rate(resp)

            if resp.status_code == RATE_LIMITED_STATUS:
                if attempt >= self._max_420_retries:
                    raise PodioError(420, "rate limited (420) after retries")
                await asyncio.sleep(_backoff_seconds(resp, attempt))
                continue
            if resp.status_code >= 400:
                raise PodioError(resp.status_code, _safe_body(resp))
            return resp.json() if resp.content else None
        raise PodioError(420, "rate limited (420)")

    async def get(self, path: str, **kw: Any) -> Any:
        return await self.request("GET", path, **kw)

    async def post(self, path: str, **kw: Any) -> Any:
        return await self.request("POST", path, **kw)

    def _capture_rate(self, resp: httpx.Response) -> None:
        lim = resp.headers.get("X-Rate-Limit-Limit")
        rem = resp.headers.get("X-Rate-Limit-Remaining")
        if lim is not None or rem is not None:
            self.rate = RateState(
                limit=int(lim) if lim and lim.isdigit() else None,
                remaining=int(rem) if rem and rem.isdigit() else None,
            )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> "PodioClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()


def _backoff_seconds(resp: httpx.Response, attempt: int) -> float:
    retry_after = resp.headers.get("Retry-After")  # not always present on 420
    if retry_after and retry_after.isdigit():
        return float(retry_after)
    return min(2 ** attempt, 30)  # 1, 2, 4, 8 ... capped


def _safe_body(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except Exception:
        return resp.text
