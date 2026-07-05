"""KPI + agenda-completion reporting, reusing the EXISTING 360proactive KPI model
(public.kpis long-format, public.kpi_goals weekly targets) rather than inventing
new metrics. Mirrors the dashboard's definitions:

  * Dials is DERIVED = "Inbound Calls Answered" + "Outbound Calls" (not stored).
  * Team total = the special agent_name 'Overall'.
  * Dates are US-Eastern. Weekly goals are scaled per period (daily = /5).
  * Goal status tiers: >=0.9 green, >=0.8 lightgreen, >=0.7 yellow, >=0.51 lightred, else red.

Agenda completion has no existing KPI, so it's computed from crm.dispositions
(worked-leads) — it fills in as agents use the CRM.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import asyncpg

ET = ZoneInfo("America/New_York")

# CRM metric key -> the kpis.metric name(s) summed for it
METRICS: dict[str, list[str]] = {
    "ttt": ["TTT (I+O) in Mins"],
    "dials": ["Inbound Calls Answered", "Outbound Calls"],
    "passoffs": ["Passoffs"],
    "processes": ["Processes"],
    "offers": ["Offers"],
    "deals": ["Deals"],
    "leads": ["Leads Created"],
}
ALL_METRIC_NAMES = sorted({m for v in METRICS.values() for m in v})
GOAL_COL = {
    "ttt": "ttt_goal", "dials": "dials_goal", "passoffs": "pass_goal",
    "processes": "process_goal", "offers": "offer_goal", "deals": "deals_goal",
}
KEY_ORDER = ["ttt", "dials", "passoffs", "processes", "offers", "deals"]
LABELS = {
    "ttt": "Talk Time", "dials": "Dials", "passoffs": "Passoffs",
    "processes": "Processes", "offers": "Offers", "deals": "Deals",
}


def _today_et():
    return datetime.now(ET).date()


def _range(period: str, today):
    """(start, end, goal_scale) — weekly goals scaled to the period."""
    if period == "yesterday":
        d = today - timedelta(days=1)
        return d, d, 1 / 5
    if period == "week":
        return today - timedelta(days=today.weekday()), today, 1.0
    if period == "month":
        return today.replace(day=1), today, 4.0
    return today, today, 1 / 5  # today


def _status(actual: float, goal: float):
    if not goal:
        return "none", None
    pct = actual / goal
    if pct >= 0.9:
        return "green", pct
    if pct >= 0.8:
        return "lightgreen", pct
    if pct >= 0.7:
        return "yellow", pct
    if pct >= 0.51:
        return "lightred", pct
    return "red", pct


def _metric_val(amap: dict, key: str) -> float:
    return sum(amap.get(m, 0.0) for m in METRICS[key])


def _name_match(a_name: str, viewer: str) -> bool:
    an, vn = a_name.lower(), viewer.lower()
    if an == vn:
        return True
    at = an.split()[0] if an.split() else ""
    vt = vn.split()[0] if vn.split() else ""
    return bool(at) and at == vt  # share first name (handles nickname/order drift)


async def get_kpi_report(
    conn: asyncpg.Connection, period: str = "today", restrict_to: str | None = None
) -> dict:
    from app import mirror  # local import avoids a config import at module load

    # CRM-owned indexed mirrors when ready, else the live public.* source.
    kpis_t = "crm.kpis_mv" if mirror.MIRROR_READY else "public.kpis"
    goals_t = "crm.kpi_goals_mv" if mirror.MIRROR_READY else "public.kpi_goals"
    today = _today_et()
    start, end, scale = _range(period, today)

    rows = await conn.fetch(
        f"SELECT agent_name, metric, COALESCE(sum(value),0) v FROM {kpis_t} "
        "WHERE date BETWEEN $1 AND $2 AND metric = ANY($3::text[]) GROUP BY 1,2",
        start, end, ALL_METRIC_NAMES,
    )
    by_agent: dict[str, dict] = {}
    for r in rows:
        by_agent.setdefault(r["agent_name"], {})[r["metric"]] = float(r["v"])

    grows = await conn.fetch(
        "SELECT DISTINCT ON (agent_name) agent_name, ttt_goal, dials_goal, pass_goal, "
        f"process_goal, offer_goal, deals_goal FROM {goals_t} "
        "WHERE week_start <= $1 ORDER BY agent_name, week_start DESC",
        end,
    )
    goals = {g["agent_name"]: g for g in grows}

    def build(agent: str, amap: dict) -> dict:
        g = goals.get(agent)
        out: dict = {"name": agent, "leads": round(_metric_val(amap, "leads"), 1)}
        for key in KEY_ORDER:
            actual = _metric_val(amap, key)
            gv = g[GOAL_COL[key]] if g else None
            goal = float(gv) * scale if gv is not None else 0.0
            st, pct = _status(actual, goal)
            out[key] = {"actual": round(actual, 1), "goal": round(goal, 1),
                        "status": st, "pct": round(pct, 3) if pct is not None else None}
        return out

    # real reps = agents carrying talk-time (filters out ~85 campaign/list names)
    agents = [
        build(a, m)
        for a, m in by_agent.items()
        if a != "Overall" and (m.get("TTT (I+O) in Mins", 0) > 0 or a in goals)
    ]
    agents.sort(key=lambda x: x["dials"]["actual"], reverse=True)

    # team = Overall actuals, goals = sum of the reps' goals
    team = build("Overall", by_agent.get("Overall", {}))
    for key in KEY_ORDER:
        tg = sum(a[key]["goal"] for a in agents)
        st, pct = _status(team[key]["actual"], tg)
        team[key] = {"actual": team[key]["actual"], "goal": round(tg, 1),
                     "status": st, "pct": round(pct, 3) if pct is not None else None}

    # RBAC: a non-manager sees only their own scorecard (summary cards = their numbers)
    personal = restrict_to is not None
    if personal:
        mine = [a for a in agents if _name_match(a["name"], restrict_to)]
        agents = mine
        team = mine[0] if mine else build("(you)", {})

    ac = await conn.fetchrow(
        "SELECT count(DISTINCT podio_item_id) FILTER "
        "  (WHERE (created_at AT TIME ZONE 'America/New_York')::date = $1) worked_today, "
        "count(DISTINCT podio_item_id) FILTER "
        "  (WHERE (created_at AT TIME ZONE 'America/New_York')::date >= $2) worked_period "
        "FROM crm.dispositions",
        today, start,
    )

    trows = await conn.fetch(
        f"SELECT date, metric, sum(value) v FROM {kpis_t} "
        "WHERE agent_name='Overall' AND date > $1 AND metric = ANY($2::text[]) GROUP BY 1,2",
        today - timedelta(days=14), ALL_METRIC_NAMES,
    )
    tmap: dict[str, dict] = {}
    for r in trows:
        tmap.setdefault(str(r["date"]), {})[r["metric"]] = float(r["v"])
    trend = [
        {
            "date": d,
            "dials": m.get("Inbound Calls Answered", 0) + m.get("Outbound Calls", 0),
            "ttt": m.get("TTT (I+O) in Mins", 0),
            "deals": m.get("Deals", 0),
        }
        for d, m in sorted(tmap.items())
    ]

    return {
        "period": period, "start": str(start), "end": str(end),
        "labels": LABELS, "order": KEY_ORDER, "personal": personal, "viewer": restrict_to,
        "team": team, "agents": agents,
        "agenda": {"worked_today": ac["worked_today"] or 0, "worked_period": ac["worked_period"] or 0},
        "trend": trend,
    }
