"""Regression tests for the TEST-MODE dial allowlist (CRM_DIAL_TEST_NUMBERS).

Locks the 2026-07-03 incident fix: last-10 matching let an allowlisted
+92 313 6220977 (Pakistan) unlock +1 313 6220977 (a real Detroit number, which
received a stray 14s test call). International numbers must match exactly;
US numbers keep 10-digit / 1-prefixed equivalence.
"""
from __future__ import annotations

import pytest

from app import compliance
from app.config import get_settings


@pytest.fixture()
def allowlist(monkeypatch):
    monkeypatch.setenv(
        "CRM_DIAL_TEST_NUMBERS", "+14129323555, 6624304416, +923136220977"
    )
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_us_numbers_match_in_any_spelling(allowlist):
    assert not compliance.test_blocked("+14129323555")
    assert not compliance.test_blocked("14129323555")
    assert not compliance.test_blocked("4129323555")
    assert not compliance.test_blocked("(412) 932-3555")
    # entry stored bare-10 still matches +1 form
    assert not compliance.test_blocked("+16624304416")


def test_international_matches_exactly(allowlist):
    assert not compliance.test_blocked("+923136220977")
    assert not compliance.test_blocked("923136220977")


def test_the_detroit_collision_is_blocked(allowlist):
    # same last-10 as the allowlisted PK number — must NOT pass
    assert compliance.test_blocked("+13136220977")
    assert compliance.test_blocked("3136220977")
    assert compliance.test_blocked("13136220977")


def test_unlisted_and_garbage_blocked(allowlist):
    assert compliance.test_blocked("+15550001111")
    assert compliance.test_blocked("")
    assert compliance.test_blocked("not-a-number")


def test_no_allowlist_means_open(monkeypatch):
    # empty (not unset — the local .env would leak through) == test mode off
    monkeypatch.setenv("CRM_DIAL_TEST_NUMBERS", "")
    get_settings.cache_clear()
    try:
        assert not compliance.test_blocked("+15550001111")
    finally:
        get_settings.cache_clear()
