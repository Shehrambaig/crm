"""CRM-owned materialized mirrors of the public.* tables 360proactive's sync writes.

The CRM reads call/SMS history, inbound calls and KPIs that live in public.* — owned
by the 360proactive sync, which we must NEVER write to. Reading them live forces a
per-row regexp on `communications` (no usable index → seq scan), and couples us to a
schema another project controls. So we mirror each into the `crm` schema as a
MATERIALIZED VIEW the CRM fully owns and can index — the same pattern by which
`crm.items` mirrors `public.podio_items`.

Two facts shape the design:
  * These tables get NO Podio webhooks (only seller-lead items do), so the mirror is
    kept fresh on a timer (REFRESH MATERIALIZED VIEW), not event-driven. ~60s of
    staleness on call history is fine.
  * A matview only SELECTs from public.* and writes into crm.* — the shared box is
    never mutated, so this is as safe as the existing crm.items seed.

Everything here is best-effort: if the source tables are missing (local dev without
the sync) or we lack rights, `ensure_mirror`/`refresh_mirror` fail softly and
`MIRROR_READY` stays False, so the API falls back to reading public.* directly.
"""
from __future__ import annotations

import asyncpg

# Flipped True once the matviews exist and have been populated at least once. The API
# reads it to choose the fast crm.*_mv path vs. the public.* fallback.
MIRROR_READY: bool = False

# matview name -> (source table, body after AS). `SELECT *` so we don't have to track
# the source schemas; communications gets an extra normalized last-10 phone column so
# the lead-comms lookup becomes an index probe instead of a per-row regexp scan.
VIEWS: dict[str, str] = {
    "crm.communications_mv": (
        "SELECT *, right(regexp_replace(contact_number,'[^0-9]','','g'),10) AS phone10 "
        "FROM public.communications"
    ),
    "crm.inbound_mv": "SELECT * FROM public.inbound_calls",
    "crm.kpis_mv": "SELECT * FROM public.kpis",
    "crm.kpi_goals_mv": "SELECT * FROM public.kpi_goals",
}

# Indexes that make the mirror worth having (created after the matview exists).
INDEXES: list[str] = [
    "CREATE INDEX IF NOT EXISTS crm_comms_mv_phone10_idx ON crm.communications_mv (phone10)",
    "CREATE INDEX IF NOT EXISTS crm_comms_mv_created_idx ON crm.communications_mv (podio_created DESC)",
    "CREATE INDEX IF NOT EXISTS crm_inbound_mv_created_idx ON crm.inbound_mv (podio_created DESC)",
    "CREATE INDEX IF NOT EXISTS crm_kpis_mv_date_metric_idx ON crm.kpis_mv (date, metric)",
    "CREATE INDEX IF NOT EXISTS crm_kpis_mv_agent_date_idx ON crm.kpis_mv (agent_name, date)",
    "CREATE INDEX IF NOT EXISTS crm_kpi_goals_mv_agent_week_idx ON crm.kpi_goals_mv (agent_name, week_start)",
]


async def ensure_mirror(conn: asyncpg.Connection) -> None:
    """Create the matviews + indexes if absent. Idempotent; only reads public.*,
    only writes crm.*. Raises if a source table is missing or rights are lacking
    (the caller decides whether that's fatal)."""
    await conn.execute("CREATE SCHEMA IF NOT EXISTS crm")
    for name, body in VIEWS.items():
        await conn.execute(f"CREATE MATERIALIZED VIEW IF NOT EXISTS {name} AS {body} WITH DATA")
    for stmt in INDEXES:
        await conn.execute(stmt)


async def refresh_mirror(conn: asyncpg.Connection) -> list[str]:
    """REFRESH every matview from its source. Non-concurrent (brief ACCESS EXCLUSIVE
    on our own matview — sub-second at our row counts; no unique index required).
    Per-view failures are collected and returned rather than aborting the rest."""
    errors: list[str] = []
    for name in VIEWS:
        try:
            await conn.execute(f"REFRESH MATERIALIZED VIEW {name}")
        except Exception as e:  # noqa: BLE001 - one bad view shouldn't stop the others
            errors.append(f"{name}: {type(e).__name__}: {e}")
    return errors


def set_ready(value: bool) -> None:
    global MIRROR_READY
    MIRROR_READY = value
