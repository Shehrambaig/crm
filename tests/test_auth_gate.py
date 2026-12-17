"""Auth gate: only people on the `employees` roster may get a CRM session.

Regression guard for the open-registration hole — before this, map_employee()
fabricated a basic-agent identity for ANY Podio account, so anyone who could log
into Podio (i.e. anyone on the internet) could read the CRM.
"""
import asyncio

from app import auth


class FakeConn:
    """Minimal asyncpg-connection stand-in: every fetchrow returns `row`."""

    def __init__(self, row):
        self._row = row
        self.calls = 0

    async def fetchrow(self, *args, **kwargs):
        self.calls += 1
        return self._row


def _run(coro):
    return asyncio.run(coro)


def test_outsider_identity_is_denied():
    # No roster row AND a non-company email -> None -> caller must refuse the session.
    conn = FakeConn(None)
    result = _run(auth.map_employee(conn, None, "stranger@gmail.com", "Some Stranger"))
    assert result is None
    assert conn.calls >= 1  # it actually tried to resolve before denying


def test_company_email_admitted_without_roster():
    # Not on the roster, but a verified company-domain email -> admitted as a basic agent.
    conn = FakeConn(None)
    result = _run(auth.map_employee(conn, None, "newhire@360homeoffers.com", "New Hire"))
    assert result is not None
    assert result["email"] == "newhire@360homeoffers.com"
    assert result["employee_id"] is None
    assert result["is_manager"] is False


def test_no_email_no_roster_is_denied():
    # No roster row and no email at all (e.g. dev-login by an unknown name) -> denied.
    assert _run(auth.map_employee(FakeConn(None), None, None, "Ghost")) is None


def test_roster_member_is_admitted_as_agent():
    row = {
        "id": 7, "name": "Real Agent", "email": "agent@360homeoffers.com",
        "team": "acquisitions", "role": "closer", "avatar_url": None, "podio_user_id": 123,
    }
    result = _run(auth.map_employee(FakeConn(row), 123, None, None))
    assert result is not None
    assert result["employee_id"] == "7"
    assert result["email"] == "agent@360homeoffers.com"
    assert result["is_manager"] is False


def test_manager_team_gets_manager_flag():
    row = {
        "id": 1, "name": "Boss", "email": "boss@360homeoffers.com",
        "team": "Management", "role": "owner", "avatar_url": None, "podio_user_id": 1,
    }
    result = _run(auth.map_employee(FakeConn(row), 1, None, None))
    assert result is not None
    assert result["is_manager"] is True  # "management" in MANAGER_TEAMS, case-insensitive
