"""Per-filter dialing patterns on playlists (app/playlists.py).

resolve_playlist() must hand every resolved lead the pattern of the FIRST
filter that matched it — the filter's `filter_patterns` override when set,
else the playlist-level strategy_id — and omit leads entirely when neither
yields a pattern (manual dialing). _clean_playlist() must only keep overrides
for filters actually in the playlist.
"""
from __future__ import annotations

import asyncio
from datetime import date

from app import playlists


class FakeConn:
    """Answers the single crm.agendas fetch resolve_playlist makes."""

    def __init__(self, filters: dict[int, dict]):
        self._filters = filters

    async def fetch(self, _sql: str, ids):
        return [{"id": fid, "filter": f} for fid, f in self._filters.items() if fid in ids]


TODAY = date(2026, 7, 14)


def lead(lid: int, temp: str) -> dict:
    return {"podio_item_id": lid, "lead_temperature": temp}


FILTERS = {
    1: {"temps": ["HOT"]},
    2: {"temps": ["COLD"]},
}
UNIVERSE = [lead(101, "HOT"), lead(102, "COLD"), lead(103, "HOT")]


def resolve(playlist: dict):
    return asyncio.run(
        playlists.resolve_playlist(FakeConn(FILTERS), playlist, UNIVERSE, TODAY)
    )


def test_override_beats_playlist_default():
    ids, strats = resolve({
        "filter_ids": [1, 2],
        "strategy_id": 9,
        "filter_patterns": {"1": 5},
    })
    assert ids == [101, 103, 102]
    assert strats == {"101": 5, "103": 5, "102": 9}


def test_first_matching_filter_owns_the_lead():
    # lead 101 matches both filters; filter 1 comes first, so its pattern wins
    both = dict(FILTERS)
    both[2] = {"temps": ["HOT", "COLD"]}
    ids, strats = asyncio.run(
        playlists.resolve_playlist(
            FakeConn(both),
            {"filter_ids": [1, 2], "strategy_id": None, "filter_patterns": {"1": 5, "2": 7}},
            UNIVERSE,
            TODAY,
        )
    )
    assert ids == [101, 103, 102]
    assert strats == {"101": 5, "103": 5, "102": 7}


def test_no_pattern_anywhere_means_manual():
    ids, strats = resolve({"filter_ids": [1, 2], "strategy_id": None, "filter_patterns": {}})
    assert ids == [101, 103, 102]
    assert strats == {}


def test_default_only_covers_every_lead():
    ids, strats = resolve({"filter_ids": [1, 2], "strategy_id": 3})
    assert strats == {"101": 3, "103": 3, "102": 3}


def test_clean_playlist_prunes_stale_overrides():
    d = playlists._clean_playlist({
        "name": "x",
        "filter_ids": [1, 2],
        "strategy_id": 9,
        # 99 isn't in the playlist; "bad" isn't an id; 0/None are not patterns
        "filter_patterns": {"1": 5, "99": 4, "bad": 2, "2": 0},
    })
    assert d["filter_patterns"] == {"1": 5}
    assert d["strategy_id"] == 9
