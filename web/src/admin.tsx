// Phone System /admin — a separate shell (own two-level nav, RYVEN light) reached
// via #admin/<page>. Restricted: the backend 403s non-admins on every /api/admin
// route; the UI additionally hides the entry point for non-admins.
//
// The Twilio Management module (Numbers Hub / Buy / Assign & Route) lives in
// twilioAdmin.tsx; shared primitives in adminKit.tsx.
import { useCallback, useEffect, useState, type ReactNode } from "react";
import {
  Btn, Card, Chip, Empty, Input, Modal, Notice, Th, Toggle, fmtPhone, timeAgo, type Say,
} from "./adminKit";
import { AssignNumbersPage, BuyNumbersPage, NumbersHubPage } from "./twilioAdmin";
import {
  addDnc,
  fetchBalance,
  fetchDnc,
  fetchNumbers,
  fetchPhoneSettings,
  fetchPhoneUsers,
  removeDnc,
  savePhoneSettings,
  savePhoneUser,
  type DncEntry,
  type OwnedNumber,
  type PhoneSettings,
  type PhoneUser,
} from "./phoneApi";

export { fmtPhone, timeAgo } from "./adminKit"; // legacy import path (inbox.tsx, monitor.tsx)

export type AdminPage = "numbers" | "buy" | "assign" | "users" | "dnc" | "settings";

export const adminPageFromHash = (hash: string): AdminPage => {
  const seg = hash.replace(/^#admin\/?/, "").split(/[/?]/)[0];
  return (["numbers", "buy", "assign", "users", "dnc", "settings"] as AdminPage[]).includes(
    seg as AdminPage,
  )
    ? (seg as AdminPage)
    : "numbers";
};

/* --------------------------------- shell --------------------------------- */

const NAV: { section: string; items: { key: AdminPage; label: string; icon: ReactNode }[] }[] = [
  {
    section: "Twilio Management",
    items: [
      { key: "numbers", label: "Numbers Hub", icon: <path d="M15.5 14.5 13 17a15 15 0 0 1-6-6l2.5-2.5L8 4H4a16 16 0 0 0 16 16v-4z" /> },
      { key: "buy", label: "Buy Phone Numbers", icon: (<><circle cx="11" cy="11" r="7" /><path d="m21 21-4.35-4.35M11 8v6M8 11h6" /></>) },
      { key: "assign", label: "Assign & Route", icon: (<><path d="M4 7h9M4 12h6M4 17h9" /><path d="m16 9 4 3-4 3" /></>) },
    ],
  },
  {
    section: "Team",
    items: [
      { key: "users", label: "Users & Caller IDs", icon: (<><circle cx="9" cy="8" r="3.2" /><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6M17 4.5a3.2 3.2 0 0 1 0 7M21 20c0-2.6-1.7-4.9-4-5.7" /></>) },
    ],
  },
  {
    section: "Compliance",
    items: [
      { key: "dnc", label: "DNC / Suppression", icon: (<><circle cx="12" cy="12" r="9" /><path d="m5.5 5.5 13 13" /></>) },
    ],
  },
  {
    section: "Account",
    items: [
      { key: "settings", label: "Settings", icon: (<><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" /></>) },
    ],
  },
];

export const ADMIN_TITLES: Record<AdminPage, [string, string]> = {
  numbers: ["Numbers Hub", "Inventory, health, trust, routing and cost — every owned number in one place"],
  buy: ["Buy Phone Numbers", "Search Twilio's available inventory — purchases bill the live account"],
  assign: ["Assign & Route Numbers", "Point numbers at people, departments and campaigns — routing stays CRM-owned"],
  users: ["Users & Caller IDs", "Per-agent outbound caller ID and inbound ring membership"],
  dnc: ["DNC / Suppression", "Numbers blocked from all outbound calls and texts"],
  settings: ["Account Settings", "Call engine, inbound routing and messaging policy"],
};

export function AdminApp(props: { user: { name: string; email?: string | null }; onExit: () => void }) {
  const [page, setPage] = useState<AdminPage>(() => adminPageFromHash(location.hash));
  const [balance, setBalance] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [errTone, setErrTone] = useState<"ok" | "err">("ok");

  useEffect(() => {
    const onHash = () => setPage(adminPageFromHash(location.hash));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  useEffect(() => {
    fetchBalance().then((b) => b.balance && setBalance(`$${(+b.balance).toFixed(2)}`)).catch(() => {});
  }, []);
  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => setNotice(null), 5000);
    return () => clearTimeout(t);
  }, [notice]);

  const go = (p: AdminPage) => {
    location.hash = `#admin/${p}`;
    setPage(p);
  };
  const say = useCallback((msg: string, tone: "ok" | "err" = "ok") => {
    setErrTone(tone);
    setNotice(msg);
  }, []);

  const [title, subtitle] = ADMIN_TITLES[page];
  return (
    <div className="flex h-full bg-gray-50">
      <aside className="flex w-64 shrink-0 flex-col border-r border-gray-200 bg-white">
        <div className="flex items-center gap-2.5 border-b border-gray-100 px-5 py-[18px]">
          <div className="grid h-7 w-7 place-items-center rounded-lg bg-gradient-to-br from-gray-900 to-gray-700 shadow-sm">
            <svg viewBox="0 0 24 24" fill="none" stroke="white" strokeWidth={2} className="h-3.5 w-3.5">
              <path d="M15.5 14.5 13 17a15 15 0 0 1-6-6l2.5-2.5L8 4H4a16 16 0 0 0 16 16v-4z" />
            </svg>
          </div>
          <div className="leading-tight">
            <div className="text-[15px] font-extrabold tracking-tight text-gray-900">Phone System</div>
            <div className="text-[10px] font-medium text-gray-400">Administration</div>
          </div>
        </div>
        <nav className="flex-1 space-y-4 overflow-y-auto px-3 py-4">
          {NAV.map((sec) => (
            <div key={sec.section} className="space-y-1">
              <p className="px-3 pb-0.5 text-[10px] font-bold uppercase tracking-wider text-gray-400">{sec.section}</p>
              {sec.items.map((it) => {
                const on = page === it.key;
                return (
                  <button
                    key={it.key}
                    onClick={() => go(it.key)}
                    className={`flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-semibold transition-colors ${
                      on ? "bg-gray-900 text-white shadow-sm" : "text-gray-500 hover:bg-gray-50 hover:text-gray-900"
                    }`}
                  >
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" className="h-[18px] w-[18px]">
                      {it.icon}
                    </svg>
                    <span className="flex-1 text-left">{it.label}</span>
                  </button>
                );
              })}
            </div>
          ))}
        </nav>
        <div className="border-t border-gray-100 p-3">
          <button
            onClick={props.onExit}
            className="flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-semibold text-gray-500 transition-colors hover:bg-gray-50 hover:text-gray-900"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" className="h-[18px] w-[18px]">
              <path d="M19 12H5m0 0 6 6m-6-6 6-6" />
            </svg>
            Back to the Desk
          </button>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-16 shrink-0 items-center gap-4 border-b border-gray-200 bg-white px-6">
          <div>
            <h1 className="text-base font-bold text-gray-900">{title}</h1>
            <p className="text-[11px] font-medium uppercase tracking-wide text-gray-400">{subtitle}</p>
          </div>
          <div className="ml-auto flex items-center gap-4">
            {balance && (
              <div className="flex items-center gap-2 rounded-full border border-emerald-200 bg-emerald-50 px-3 py-1.5">
                <span className="text-[10px] font-bold uppercase tracking-wide text-emerald-600">Balance</span>
                <span className="font-mono text-xs font-semibold tnum text-emerald-700">{balance}</span>
              </div>
            )}
            <div className="flex items-center gap-2 border-l border-gray-200 pl-4">
              <div className="grid h-7 w-7 place-items-center rounded-full bg-gray-200 text-[10px] font-semibold text-gray-600">
                {props.user.name[0]?.toUpperCase()}
              </div>
              <div className="leading-tight">
                <div className="text-xs font-medium text-gray-700">{props.user.name}</div>
                <div className="text-[10px] text-gray-400">Phone admin</div>
              </div>
            </div>
          </div>
        </header>

        <main className="scroll min-h-0 flex-1 overflow-y-auto">
          <div className="mx-auto w-full max-w-[1200px] space-y-5 px-6 py-6">
            {page === "numbers" && <NumbersHubPage say={say} onBuy={() => go("buy")} />}
            {page === "buy" && <BuyNumbersPage say={say} onDone={() => go("numbers")} />}
            {page === "assign" && <AssignNumbersPage say={say} />}
            {page === "users" && <UsersPage say={say} />}
            {page === "dnc" && <DncPage say={say} />}
            {page === "settings" && <SettingsPage say={say} />}
          </div>
        </main>
      </div>
      <Notice msg={notice} tone={errTone} onClose={() => setNotice(null)} />
    </div>
  );
}

/* ------------------------------ embedded mode ------------------------------ */

/** The admin pages rendered INSIDE the main CRM shell — the frosted rail and
    TopNav stay put and only the content area changes (user request 2026-07-11:
    the full-screen AdminApp takeover read as "opens a new window"). AdminApp
    itself remains for the ?adminui stub preview. */
export function AdminEmbed({ page }: { page: AdminPage }) {
  const [notice, setNotice] = useState<string | null>(null);
  const [errTone, setErrTone] = useState<"ok" | "err">("ok");
  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => setNotice(null), 5000);
    return () => clearTimeout(t);
  }, [notice]);
  const say = useCallback((msg: string, tone: "ok" | "err" = "ok") => {
    setErrTone(tone);
    setNotice(msg);
  }, []);
  const go = (p: AdminPage) => {
    location.hash = `#admin/${p}`;
  };
  return (
    <div className="scroll min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-[1200px] space-y-5 px-7 pb-8">
        <p className="-mt-1 text-[11px] font-medium uppercase tracking-wide text-gray-400">
          {ADMIN_TITLES[page][1]}
        </p>
        {page === "numbers" && <NumbersHubPage say={say} onBuy={() => go("buy")} />}
        {page === "buy" && <BuyNumbersPage say={say} onDone={() => go("numbers")} />}
        {page === "assign" && <AssignNumbersPage say={say} />}
        {page === "users" && <UsersPage say={say} />}
        {page === "dnc" && <DncPage say={say} />}
        {page === "settings" && <SettingsPage say={say} />}
      </div>
      <Notice msg={notice} tone={errTone} onClose={() => setNotice(null)} />
    </div>
  );
}

/* ------------------------------- Users page ------------------------------- */

function UsersPage({ say }: { say: Say }) {
  const [users, setUsers] = useState<PhoneUser[] | null>(null);
  const [numbers, setNumbers] = useState<OwnedNumber[]>([]);

  const load = useCallback(() => {
    fetchPhoneUsers().then((d) => setUsers(d.users)).catch((e) => say(String(e.message || e), "err"));
    fetchNumbers().then((d) => setNumbers(d.numbers)).catch(() => {});
  }, [say]);
  useEffect(load, [load]);

  const setPref = (email: string, body: { caller_id?: string; inbound_ring?: boolean }) =>
    savePhoneUser(email, body)
      .then(() => { say("Saved"); load(); })
      .catch((e) => say(String(e.message || e), "err"));

  return (
    <Card
      title={`Team · ${users?.length ?? "…"}`}
      hint="Caller ID: the number this agent's outbound calls show. Inbound ring: whether their browser rings on inbound calls."
      pad={false}
    >
      {!users ? (
        <Empty>Loading…</Empty>
      ) : (
        <table className="w-full text-xs">
          <thead className="border-b border-gray-100 bg-gray-50/60">
            <tr>
              <Th>Agent</Th>
              <Th>Device identity</Th>
              <Th>Outbound caller ID</Th>
              <Th>Inbound ring</Th>
              <Th />
            </tr>
          </thead>
          <tbody>
            {users.map((u) => (
              <tr key={u.email} className="border-b border-gray-50 transition-colors hover:bg-gray-50/50">
                <td className="px-4 py-3">
                  <div className="flex items-center gap-2.5">
                    <div className="grid h-7 w-7 place-items-center rounded-full bg-gray-100 text-[10px] font-bold text-gray-500">
                      {(u.name || u.email)[0]?.toUpperCase()}
                    </div>
                    <div>
                      <div className="flex items-center gap-1.5 font-semibold text-gray-900">
                        {u.name || u.email}
                        {u.is_admin && <Chip tone="violet">admin</Chip>}
                      </div>
                      <div className="text-[11px] text-gray-400">{u.email}</div>
                    </div>
                  </div>
                </td>
                <td className="px-4 py-3 font-mono text-[11px] text-gray-400">{u.identity || "—"}</td>
                <td className="px-4 py-3">
                  <select
                    value={u.caller_id || ""}
                    onChange={(e) => setPref(u.email, { caller_id: e.target.value })}
                    className="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 font-mono text-[11px] tnum text-gray-700 outline-none focus:border-blue-400"
                  >
                    <option value="">Account default</option>
                    {numbers.map((n) => (
                      <option key={n.sid} value={n.phone_number}>
                        {fmtPhone(n.phone_number)}{n.friendly_name ? ` · ${n.friendly_name}` : ""}
                      </option>
                    ))}
                  </select>
                </td>
                <td className="px-4 py-3">
                  <Toggle on={u.inbound_ring} onChange={(v) => setPref(u.email, { inbound_ring: v })} />
                </td>
                <td />
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
}

/* -------------------------------- DNC page -------------------------------- */

function DncPage({ say }: { say: Say }) {
  const [q, setQ] = useState("");
  const [data, setData] = useState<{ total: number; entries: DncEntry[] } | null>(null);
  const [addPhone, setAddPhone] = useState("");
  const [addReason, setAddReason] = useState("");
  const [removing, setRemoving] = useState<DncEntry | null>(null);

  const load = useCallback(
    (query: string) => {
      fetchDnc(query).then(setData).catch((e) => say(String(e.message || e), "err"));
    },
    [say],
  );
  useEffect(() => load(q), [load]); // eslint-disable-line react-hooks/exhaustive-deps

  const add = () => {
    if (!addPhone.trim()) return;
    addDnc(addPhone, addReason || "Added via admin")
      .then((r) => { say(`${fmtPhone(r.phone)} suppressed`); setAddPhone(""); setAddReason(""); load(q); })
      .catch((e) => say(String(e.message || e), "err"));
  };

  return (
    <>
      <Card title="Add to the suppression list" hint="Blocks calls, texts and voicemail drops to the number — takes effect immediately">
        <div className="flex flex-wrap items-end gap-3">
          <label className="block">
            <span className="mb-1 block text-[11px] font-semibold text-gray-500">Phone number</span>
            <Input value={addPhone} onChange={setAddPhone} mono placeholder="(662) 555-0123" onEnter={add} />
          </label>
          <label className="block">
            <span className="mb-1 block text-[11px] font-semibold text-gray-500">Reason</span>
            <Input value={addReason} onChange={setAddReason} wide placeholder="e.g. verbal opt-out on call" />
          </label>
          <Btn kind="primary" onClick={add}>Suppress</Btn>
        </div>
      </Card>

      <Card
        title={`Suppression list ${data ? `· ${data.total}` : ""}`}
        actions={
          <Input
            value={q}
            onChange={(v) => { setQ(v); load(v); }}
            mono
            placeholder="Search digits…"
          />
        }
        pad={false}
      >
        {!data ? (
          <Empty>Loading…</Empty>
        ) : data.entries.length === 0 ? (
          <Empty>Nothing suppressed{q ? " matching your search" : " yet"}.</Empty>
        ) : (
          <table className="w-full text-xs">
            <thead className="border-b border-gray-100 bg-gray-50/60">
              <tr>
                <Th>Number</Th>
                <Th>Reason</Th>
                <Th>Added by</Th>
                <Th>Added</Th>
                <Th right />
              </tr>
            </thead>
            <tbody>
              {data.entries.map((e) => (
                <tr key={e.phone} className="border-b border-gray-50 transition-colors hover:bg-gray-50/50">
                  <td className="px-4 py-3 font-mono text-[13px] font-semibold tnum text-gray-900">{fmtPhone(e.phone)}</td>
                  <td className="px-4 py-3 text-gray-600">
                    {e.reason || "—"}
                    {/^inbound stop/i.test(e.reason || "") && <span className="ml-2"><Chip tone="rose">STOP</Chip></span>}
                  </td>
                  <td className="px-4 py-3 text-gray-500">{e.added_by || "system"}</td>
                  <td className="px-4 py-3 text-gray-400">{timeAgo(e.created_at)}</td>
                  <td className="px-4 py-3 text-right">
                    <Btn small kind="danger" onClick={() => setRemoving(e)}>Remove</Btn>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>

      {removing && (
        <Modal title="Remove suppression" onClose={() => setRemoving(null)}>
          <div className="space-y-3">
            <p className="text-xs leading-relaxed text-gray-600">
              Removing <span className="font-mono font-semibold">{fmtPhone(removing.phone)}</span> re-enables calls
              <span className="font-semibold"> and texts</span> to it.
              {/^inbound stop/i.test(removing.reason || "") && (
                <span className="mt-1 block font-semibold text-rose-600">
                  This entry came from an inbound STOP — texting them again without new written consent is a TCPA
                  violation. Only remove it if they explicitly re-opted in.
                </span>
              )}
            </p>
            <div className="flex justify-end gap-2 pt-1">
              <Btn onClick={() => setRemoving(null)}>Cancel</Btn>
              <Btn
                kind="danger"
                onClick={() =>
                  removeDnc(removing.phone)
                    .then(() => { say("Removed from suppression"); setRemoving(null); load(q); })
                    .catch((e) => say(String(e.message || e), "err"))
                }
              >
                Remove anyway
              </Btn>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}

/* ------------------------------ Settings page ------------------------------ */

function SettingRow(props: { label: string; hint?: string; children: ReactNode }) {
  return (
    <div className="flex items-center gap-4 border-b border-gray-50 py-3 last:border-0">
      <div className="min-w-0 flex-1">
        <div className="text-xs font-semibold text-gray-800">{props.label}</div>
        {props.hint && <div className="mt-0.5 text-[11px] leading-relaxed text-gray-400">{props.hint}</div>}
      </div>
      <div className="shrink-0">{props.children}</div>
    </div>
  );
}

function SettingsPage({ say }: { say: Say }) {
  const [settings, setSettings] = useState<PhoneSettings | null>(null);
  const [admins, setAdmins] = useState<string[]>([]);

  useEffect(() => {
    fetchPhoneSettings()
      .then((d) => { setSettings(d.settings); setAdmins(d.admins); })
      .catch((e) => say(String(e.message || e), "err"));
  }, [say]);

  const put = (updates: Partial<PhoneSettings>) => {
    setSettings((s) => (s ? { ...s, ...updates } : s)); // optimistic
    savePhoneSettings(updates)
      .then((r) => { if (r.settings) setSettings(r.settings); say("Setting saved"); })
      .catch((e) => say(String(e.message || e), "err"));
  };

  if (!settings) return <Card><Empty>Loading…</Empty></Card>;

  return (
    <>
      <Card title="Call engine" hint="Applies to every call placed through the CRM's Twilio account">
        <SettingRow
          label="Record calls"
          hint="Dual-channel, from answer. 12 states require all-party consent — keep off until the disclosure flow exists."
        >
          <Toggle on={settings.record_calls} onChange={(v) => put({ record_calls: v })} />
        </SettingRow>
        <SettingRow label="Outbound ring cap" hint="Company policy: calls ring at most 30 seconds. Fixed.">
          <span className="font-mono text-xs font-semibold tnum text-gray-500">{settings.outbound_ring_secs}s</span>
        </SettingRow>
        <SettingRow label="Power dialer lines" hint="Simultaneous outbound legs per session. The <3% abandonment governor can ratchet this down live.">
          <select
            value={settings.pd_lines}
            onChange={(e) => put({ pd_lines: +e.target.value })}
            className="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs text-gray-700 outline-none focus:border-blue-400"
          >
            {[1, 2, 3, 4, 5, 6].map((n) => (
              <option key={n} value={n}>{n} line{n > 1 ? "s" : ""}</option>
            ))}
          </select>
        </SettingRow>
        <SettingRow
          label="Answering-machine detection"
          hint="Async: whoever answers is connected to you instantly and machines are pulled out at the beep (meets the 2-second rule). Sync: waits for the verdict first, so people hear a few seconds of silence."
        >
          <select
            value={settings.pd_amd_mode}
            onChange={(e) => put({ pd_amd_mode: e.target.value as PhoneSettings["pd_amd_mode"] })}
            className="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs text-gray-700 outline-none focus:border-blue-400"
          >
            <option value="async">Async (recommended)</option>
            <option value="sync">Sync</option>
          </select>
        </SettingRow>
        <SettingRow
          label="Company name"
          hint="Spoken in the busy message a person hears if they answer while every agent is busy (with the callback number and press-9 opt-out)."
        >
          <input
            defaultValue={settings.company_name}
            onBlur={(e) => e.target.value.trim() && e.target.value !== settings.company_name && put({ company_name: e.target.value.trim() })}
            className="w-48 rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs text-gray-700 outline-none focus:border-blue-400"
          />
        </SettingRow>
        <SettingRow
          label="Recording notice"
          hint="Plays before a recorded call connects. Florida, California, Pennsylvania, Washington and others require all parties to consent."
        >
          <input
            type="checkbox"
            checked={!!settings.recording_notice}
            onChange={(e) => put({ recording_notice: e.target.checked })}
          />
        </SettingRow>
      </Card>

      <Card title="Inbound routing" hint="What happens when someone calls a CRM number">
        <SettingRow label="Ring the team for" hint="How long agents' browsers (and any extra numbers) ring before voicemail.">
          <select
            value={settings.inbound_ring_secs}
            onChange={(e) => put({ inbound_ring_secs: +e.target.value })}
            className="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs text-gray-700 outline-none focus:border-blue-400"
          >
            {[10, 15, 20, 25, 30, 45, 60].map((n) => (
              <option key={n} value={n}>{n} seconds</option>
            ))}
          </select>
        </SettingRow>
        <SettingRow label="Also ring these numbers" hint="Comma-separated E.164 PSTN numbers that simul-ring alongside agents.">
          <SettingsText
            value={settings.inbound_ring_numbers}
            onSave={(v) => put({ inbound_ring_numbers: v })}
            mono
            placeholder="+16015550123, …"
          />
        </SettingRow>
        <SettingRow label="Voicemail greeting" hint="Read to callers when nobody answers.">
          <SettingsText
            value={settings.inbound_vm_greeting}
            onSave={(v) => put({ inbound_vm_greeting: v })}
            placeholder="We're sorry we missed your call…"
            wide
          />
        </SettingRow>
      </Card>

      <Card title="Messaging & monitoring">
        <SettingRow
          label="Append STOP footer"
          hint='Adds "Reply STOP to opt out." to outbound texts that don&apos;t already carry it. Required for compliant marketing SMS — leave on.'
        >
          <Toggle on={settings.sms_stop_footer} onChange={(v) => put({ sms_stop_footer: v })} />
        </SettingRow>
        <SettingRow label="Live monitoring" hint="Shows live calls on the Monitor page; listen/whisper/join stays admin-only.">
          <Toggle on={settings.monitor_enabled} onChange={(v) => put({ monitor_enabled: v })} />
        </SettingRow>
      </Card>

      <Card title="Live NEPQ coach" hint="Applies to new coaching cards immediately — no restart needed">
        <SettingRow
          label="Coach model"
          hint="Haiku shows the first card fastest; Sonnet writes sharper cards ~1s slower. Flip mid-call to A/B on a live conversation."
        >
          <select
            value={settings.coach_model}
            onChange={(e) => put({ coach_model: e.target.value })}
            className="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs text-gray-700 outline-none focus:border-blue-400"
          >
            <option value="claude-haiku-4-5">Haiku 4.5 — fastest card</option>
            <option value="claude-sonnet-5">Sonnet 5 — sharpest card</option>
          </select>
        </SettingRow>
      </Card>

      <Card title="Phone admins" hint="Managed via CRM_ADMIN_EMAILS in the server .env — edit there and restart.">
        <div className="flex flex-wrap gap-1.5">
          {admins.map((a) => (
            <Chip key={a} tone="violet">{a}</Chip>
          ))}
        </div>
      </Card>
    </>
  );
}

function SettingsText(props: {
  value: string;
  onSave: (v: string) => void;
  placeholder?: string;
  mono?: boolean;
  wide?: boolean;
}) {
  const [v, setV] = useState(props.value);
  const dirty = v !== props.value;
  return (
    <div className="flex items-center gap-2">
      <input
        value={v}
        onChange={(e) => setV(e.target.value)}
        placeholder={props.placeholder}
        className={`rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs text-gray-800 placeholder-gray-300 outline-none transition-colors focus:border-blue-400 ${
          props.mono ? "font-mono tnum" : ""
        } ${props.wide ? "w-80" : "w-56"}`}
      />
      {dirty && (
        <Btn small kind="primary" onClick={() => props.onSave(v)}>
          Save
        </Btn>
      )}
    </div>
  );
}
