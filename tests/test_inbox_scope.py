"""Mailbox scoping tests (app/phone_admin._visible_numbers).

Policy (user decision 2026-07-21): admins (CRM_ADMIN_EMAILS) see the whole
company inbox — SMS threads AND voicemails; everyone else sees ONLY traffic on
numbers assigned to them (kind='agent' by email) or to their department
(kind='department' via crm.team_members). No assignment = empty inbox.
"""
from __future__ import annotations

import asyncio

import pytest

from app import phone_admin as pa


class FakeConn:
    """Stands in for an asyncpg connection: canned rows, records queries."""

    def __init__(self, rows: list[dict] | None = None):
        self.rows = rows or []
        self.calls: list[tuple[str, tuple]] = []

    async def fetch(self, q: str, *args):
        self.calls.append((q, args))
        return self.rows


@pytest.fixture()
def admin_gate(monkeypatch):
    monkeypatch.setattr(pa, "admin_emails", lambda: {"info@360homeoffers.com"})


def test_admin_sees_everything(admin_gate):
    async def run():
        conn = FakeConn()
        out = await pa._visible_numbers(conn, {"email": "info@360homeoffers.com"})
        assert out is None          # unrestricted
        assert conn.calls == []     # no assignment lookup needed
    asyncio.run(run())


def test_agent_scope_is_their_assigned_numbers(admin_gate):
    async def run():
        conn = FakeConn(rows=[{"phone_number": "+17278004489"}, {"phone_number": "+16624015190"}])
        out = await pa._visible_numbers(conn, {"email": "Shehram@360HomeOffers.com"})
        assert out == ["+17278004489", "+16624015190"]
        (q, args), = conn.calls
        assert args == ("shehram@360homeoffers.com",)  # lowercased for the match
        assert "number_assignments" in q and "team_members" in q  # agent + department scopes
    asyncio.run(run())


def test_agent_with_no_assignments_sees_nothing(admin_gate):
    async def run():
        conn = FakeConn(rows=[])
        assert await pa._visible_numbers(conn, {"email": "walter@360homeoffers.com"}) == []
    asyncio.run(run())


def test_missing_identity_sees_nothing(admin_gate):
    async def run():
        conn = FakeConn(rows=[{"phone_number": "+17278004489"}])
        assert await pa._visible_numbers(conn, None) == []
        assert await pa._visible_numbers(conn, {"email": ""}) == []
        assert conn.calls == []  # never queried without an email to scope by
    asyncio.run(run())


def test_last10s_normalizes_and_drops_junk():
    assert pa._last10s(["+17278004489", "(662) 401-5190", "junk", ""]) == [
        "7278004489", "6624015190",
    ]
