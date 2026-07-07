// Phone System /admin — a separate shell (own two-level nav, RYVEN light) reached
// via #admin/<page>. Restricted: the backend 403s non-admins on every /api/admin
// route; the UI additionally hides the entry point for non-admins.
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import {
  addDnc,
  buyNumber,
  createSmsTemplate,
  deleteSmsTemplate,
  fetchBalance,
  fetchDnc,
  fetchNumbers,
  fetchPhoneSettings,
  fetchPhoneUsers,
  fetchSmsTemplates,
  patchNumber,
  releaseNumber,
  removeDnc,
  savePhoneSettings,
  savePhoneUser,
  searchAvailable,
  updateSmsTemplate,
  type AvailableNumber,
  type DncEntry,
  type OwnedNumber,
  type PhoneSettings,
  type PhoneUser,
  type SmsTemplate,
} from "./phoneApi";

export type AdminPage = "numbers" | "buy" | "users" | "dnc" | "templates" | "settings";

export const adminPageFromHash = (hash: string): AdminPage => {
  const seg = hash.replace(/^#admin\/?/, "").split(/[/?]/)[0];
  return (["numbers", "buy", "users", "dnc", "templates", "settings"] as AdminPage[]).includes(
    seg as AdminPage,
  )
    ? (seg as AdminPage)
    : "numbers";
};

/* ----------------------------- tiny primitives ----------------------------- */

export const fmtPhone = (p?: string | null) => {
  const d = (p || "").replace(/\D/g, "").replace(/^1/, "");
  return d.length === 10 ? `(${d.slice(0, 3)}) ${d.slice(3, 6)}-${d.slice(6)}` : p || "—";
};

export const timeAgo = (iso?: string | null) => {
  if (!iso) return "";
  const s = (Date.now() - +new Date(iso)) / 1000;
  if (isNaN(s)) return "";
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric" });
};

function Card(props: { title?: string; hint?: string; actions?: ReactNode; children: ReactNode; pad?: boolean }) {
  return (
    <section className="rounded-2xl border border-gray-200 bg-white shadow-sm">
      {(props.title || props.actions) && (
        <header className="flex items-center gap-3 border-b border-gray-100 px-5 py-3.5">
          <div>
            <h2 className="text-sm font-bold text-gray-900">{props.title}</h2>
            {props.hint && <p className="text-[11px] text-gray-400">{props.hint}</p>}
          </div>
          <div className="ml-auto flex items-center gap-2">{props.actions}</div>
        </header>
      )}
      <div className={props.pad === false ? "" : "p-5"}>{props.children}</div>
    </section>
  );
}

function Btn(props: {
  children: ReactNode;
  onClick?: () => void;
  kind?: "primary" | "ghost" | "danger";
  disabled?: boolean;
  small?: boolean;
  title?: string;
}) {
  const kind = props.kind ?? "ghost";
  const base =
    kind === "primary"
      ? "bg-blue-600 text-white hover:bg-blue-700 shadow-sm"
      : kind === "danger"
      ? "border border-rose-200 bg-rose-50 text-rose-600 hover:bg-rose-100"
      : "border border-gray-200 bg-white text-gray-600 hover:bg-gray-50 hover:text-gray-900";
  return (
    <button
      onClick={props.onClick}
      disabled={props.disabled}
      title={props.title}
      className={`rounded-lg font-semibold transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${
        props.small ? "px-2.5 py-1 text-[11px]" : "px-3.5 py-2 text-xs"
      } ${base}`}
    >
      {props.children}
    </button>
  );
}

function Toggle(props: { on: boolean; onChange: (v: boolean) => void; disabled?: boolean }) {
  return (
    <button
      onClick={() => !props.disabled && props.onChange(!props.on)}
      className={`relative h-5.5 w-10 rounded-full transition-colors ${
        props.on ? "bg-emerald-500" : "bg-gray-200"
      } ${props.disabled ? "cursor-not-allowed opacity-50" : ""}`}
      style={{ height: 22 }}
    >
      <span
        className="absolute top-[3px] h-4 w-4 rounded-full bg-white shadow transition-all"
        style={{ left: props.on ? 22 : 3 }}
      />
    </button>
  );
}

function Chip(props: { children: ReactNode; tone?: "green" | "gray" | "blue" | "amber" | "rose" | "violet" }) {
  const tones: Record<string, string> = {
    green: "bg-emerald-50 text-emerald-700 border-emerald-200",
    blue: "bg-blue-50 text-blue-700 border-blue-200",
    amber: "bg-amber-50 text-amber-700 border-amber-200",
    rose: "bg-rose-50 text-rose-600 border-rose-200",
    violet: "bg-violet-50 text-violet-600 border-violet-200",
    gray: "bg-gray-50 text-gray-500 border-gray-200",
  };
  return (
    <span className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${tones[props.tone ?? "gray"]}`}>
      {props.children}
    </span>
  );
}

function Input(props: {
  value: string;
  onChange: (v: string) => void;
  placeholder?: string;
  mono?: boolean;
  wide?: boolean;
  onEnter?: () => void;
}) {
  return (
    <input
      value={props.value}
      onChange={(e) => props.onChange(e.target.value)}
      onKeyDown={(e) => e.key === "Enter" && props.onEnter?.()}
      placeholder={props.placeholder}
      className={`rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs text-gray-800 placeholder-gray-300 outline-none transition-colors focus:border-blue-400 ${
        props.mono ? "font-mono tnum" : ""
      } ${props.wide ? "w-full" : "w-44"}`}
    />
  );
}

function Th(props: { children?: ReactNode; right?: boolean }) {
  return (
    <th className={`whitespace-nowrap px-4 py-2.5 text-[10px] font-bold uppercase tracking-wider text-gray-400 ${props.right ? "text-right" : "text-left"}`}>
      {props.children}
    </th>
  );
}

function Empty(props: { children: ReactNode }) {
  return <div className="grid place-items-center px-6 py-14 text-center text-xs text-gray-400">{props.children}</div>;
}

function Notice(props: { msg: string | null; tone: "ok" | "err"; onClose: () => void }) {
  if (!props.msg) return null;
  return (
    <div
      className={`fixed bottom-6 left-1/2 z-50 flex -translate-x-1/2 items-center gap-3 rounded-xl border px-4 py-2.5 shadow-lg ${
        props.tone === "ok" ? "border-emerald-200 bg-white" : "border-rose-200 bg-white"
      }`}
    >
      <span className={`text-xs font-medium ${props.tone === "ok" ? "text-gray-800" : "text-rose-600"}`}>{props.msg}</span>
      <button onClick={props.onClose} className="text-gray-400 hover:text-gray-700">✕</button>
    </div>
  );
}

/* --------------------------------- shell --------------------------------- */

const NAV: { section: string; items: { key: AdminPage; label: string; icon: ReactNode }[] }[] = [
  {
    section: "Phone System",
    items: [
      { key: "numbers", label: "Phone Numbers", icon: <path d="M15.5 14.5 13 17a15 15 0 0 1-6-6l2.5-2.5L8 4H4a16 16 0 0 0 16 16v-4z" /> },
      { key: "buy", label: "Buy a Number", icon: (<><circle cx="11" cy="11" r="7" /><path d="m21 21-4.35-4.35M11 8v6M8 11h6" /></>) },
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
    section: "Messaging",
    items: [
      { key: "templates", label: "SMS Templates", icon: (<><path d="M21 11a8 8 0 0 1-8 8H4l1.5-3A8 8 0 1 1 21 11z" /><path d="M8.5 10h7M8.5 13h4" /></>) },
    ],
  },
  {
    section: "Account",
    items: [
      { key: "settings", label: "Settings", icon: (<><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" /></>) },
    ],
  },
];

const TITLES: Record<AdminPage, [string, string]> = {
  numbers: ["Phone Numbers", "Inventory, routing and caller-ID assignment"],
  buy: ["Buy a Number", "Search Twilio's available inventory — purchases bill the live account"],
  users: ["Users & Caller IDs", "Per-agent outbound caller ID and inbound ring membership"],
  dnc: ["DNC / Suppression", "Numbers blocked from all outbound calls and texts"],
  templates: ["SMS Templates", "First-party templates for threads and strategy fallbacks"],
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

  const [title, subtitle] = TITLES[page];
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
            {page === "numbers" && <NumbersPage say={say} onBuy={() => go("buy")} />}
            {page === "buy" && <BuyPage say={say} onDone={() => go("numbers")} />}
            {page === "users" && <UsersPage say={say} />}
            {page === "dnc" && <DncPage say={say} />}
            {page === "templates" && <TemplatesPage say={say} />}
            {page === "settings" && <SettingsPage say={say} />}
          </div>
        </main>
      </div>
      <Notice msg={notice} tone={errTone} onClose={() => setNotice(null)} />
    </div>
  );
}

type Say = (msg: string, tone?: "ok" | "err") => void;

/* ------------------------------ Numbers page ------------------------------ */

function NumbersPage({ say, onBuy }: { say: Say; onBuy: () => void }) {
  const [numbers, setNumbers] = useState<OwnedNumber[] | null>(null);
  const [editing, setEditing] = useState<OwnedNumber | null>(null);
  const [releasing, setReleasing] = useState<OwnedNumber | null>(null);

  const load = useCallback(() => {
    fetchNumbers().then((d) => setNumbers(d.numbers)).catch((e) => say(String(e.message || e), "err"));
  }, [say]);
  useEffect(load, [load]);

  return (
    <>
      <Card
        title={`Number inventory ${numbers ? `· ${numbers.length}` : ""}`}
        hint="Numbers owned by the CRM's Twilio account"
        actions={<Btn kind="primary" onClick={onBuy}>+ Buy a Number</Btn>}
        pad={false}
      >
        {!numbers ? (
          <Empty>Loading…</Empty>
        ) : numbers.length === 0 ? (
          <Empty>
            <div>
              <p className="mb-1 font-semibold text-gray-500">No numbers yet</p>
              <p>Buy your first number to activate calling and texting.</p>
            </div>
          </Empty>
        ) : (
          <table className="w-full text-xs">
            <thead className="border-b border-gray-100 bg-gray-50/60">
              <tr>
                <Th>Number</Th>
                <Th>Friendly name</Th>
                <Th>Capabilities</Th>
                <Th>Routing</Th>
                <Th>Agents</Th>
                <Th>Purchased</Th>
                <Th right />
              </tr>
            </thead>
            <tbody>
              {numbers.map((n) => (
                <tr key={n.sid} className="border-b border-gray-50 transition-colors hover:bg-gray-50/50">
                  <td className="px-4 py-3">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-[13px] font-semibold tnum text-gray-900">{fmtPhone(n.phone_number)}</span>
                      {n.is_default_caller_id && <Chip tone="blue">default</Chip>}
                    </div>
                    {n.notes && <div className="mt-0.5 text-[11px] text-gray-400">{n.notes}</div>}
                  </td>
                  <td className="px-4 py-3 text-gray-600">{n.friendly_name || "—"}</td>
                  <td className="px-4 py-3">
                    <div className="flex gap-1">
                      {Object.entries(n.capabilities)
                        .filter(([, v]) => v)
                        .map(([k]) => (
                          <Chip key={k} tone="gray">{k.toUpperCase()}</Chip>
                        ))}
                    </div>
                  </td>
                  <td className="px-4 py-3">
                    {n.wired_to_crm ? (
                      <Chip tone="green">● CRM inbound</Chip>
                    ) : (
                      <div className="flex items-center gap-2">
                        <Chip tone="amber">unwired</Chip>
                        <Btn small onClick={() =>
                          patchNumber(n.sid, { wire_to_crm: true })
                            .then(() => { say("Webhooks pointed at the CRM"); load(); })
                            .catch((e) => say(String(e.message || e), "err"))
                        }>
                          Wire to CRM
                        </Btn>
                      </div>
                    )}
                  </td>
                  <td className="px-4 py-3 text-gray-500">
                    {n.assigned_agents.length ? n.assigned_agents.map((a) => a.split("@")[0]).join(", ") : "—"}
                  </td>
                  <td className="px-4 py-3 text-gray-400">{timeAgo(n.date_created)}</td>
                  <td className="px-4 py-3 text-right">
                    <div className="flex justify-end gap-1.5">
                      <Btn small onClick={() => setEditing(n)}>Edit</Btn>
                      <Btn small kind="danger" onClick={() => setReleasing(n)}>Release</Btn>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>

      {editing && (
        <EditNumberModal
          number={editing}
          onClose={() => setEditing(null)}
          onSaved={() => { setEditing(null); say("Number updated"); load(); }}
          say={say}
        />
      )}
      {releasing && (
        <ReleaseModal
          number={releasing}
          onClose={() => setReleasing(null)}
          onReleased={() => { setReleasing(null); say(`Released ${fmtPhone(releasing.phone_number)}`); load(); }}
          say={say}
        />
      )}
    </>
  );
}

function Modal(props: { title: string; children: ReactNode; onClose: () => void }) {
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-gray-900/30 p-6" onClick={props.onClose}>
      <div
        className="w-full max-w-md rounded-2xl border border-gray-200 bg-white p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <h3 className="text-sm font-bold text-gray-900">{props.title}</h3>
          <button onClick={props.onClose} className="text-gray-400 hover:text-gray-700">✕</button>
        </div>
        {props.children}
      </div>
    </div>
  );
}

function EditNumberModal(props: { number: OwnedNumber; onClose: () => void; onSaved: () => void; say: Say }) {
  const [name, setName] = useState(props.number.friendly_name || "");
  const [notes, setNotes] = useState(props.number.notes || "");
  return (
    <Modal title={`Edit ${fmtPhone(props.number.phone_number)}`} onClose={props.onClose}>
      <div className="space-y-3">
        <label className="block">
          <span className="mb-1 block text-[11px] font-semibold text-gray-500">Friendly name</span>
          <Input value={name} onChange={setName} wide placeholder="e.g. Jackson MS pool" />
        </label>
        <label className="block">
          <span className="mb-1 block text-[11px] font-semibold text-gray-500">Notes (CRM-only)</span>
          <Input value={notes} onChange={setNotes} wide placeholder="What this number is for" />
        </label>
        <div className="flex justify-end gap-2 pt-1">
          <Btn onClick={props.onClose}>Cancel</Btn>
          <Btn
            kind="primary"
            onClick={() =>
              patchNumber(props.number.sid, { friendly_name: name, notes })
                .then(props.onSaved)
                .catch((e) => props.say(String(e.message || e), "err"))
            }
          >
            Save
          </Btn>
        </div>
      </div>
    </Modal>
  );
}

function ReleaseModal(props: { number: OwnedNumber; onClose: () => void; onReleased: () => void; say: Say }) {
  const [confirm, setConfirm] = useState("");
  const match = confirm.replace(/\D/g, "").slice(-10) === (props.number.phone_number || "").replace(/\D/g, "").slice(-10);
  return (
    <Modal title="Release number" onClose={props.onClose}>
      <div className="space-y-3">
        <p className="text-xs leading-relaxed text-gray-600">
          Releasing <span className="font-mono font-semibold">{fmtPhone(props.number.phone_number)}</span> gives it
          back to Twilio <span className="font-semibold text-rose-600">permanently</span>. Inbound calls and texts to
          it will stop, and you may not be able to get it back.
        </p>
        <label className="block">
          <span className="mb-1 block text-[11px] font-semibold text-gray-500">Type the number to confirm</span>
          <Input value={confirm} onChange={setConfirm} wide mono placeholder={fmtPhone(props.number.phone_number)} />
        </label>
        <div className="flex justify-end gap-2 pt-1">
          <Btn onClick={props.onClose}>Cancel</Btn>
          <Btn
            kind="danger"
            disabled={!match}
            onClick={() =>
              releaseNumber(props.number.sid, confirm)
                .then(props.onReleased)
                .catch((e) => props.say(String(e.message || e), "err"))
            }
          >
            Release permanently
          </Btn>
        </div>
      </div>
    </Modal>
  );
}

/* -------------------------------- Buy page -------------------------------- */

function BuyPage({ say, onDone }: { say: Say; onDone: () => void }) {
  const [areaCode, setAreaCode] = useState("");
  const [contains, setContains] = useState("");
  const [type, setType] = useState<"local" | "tollfree">("local");
  const [results, setResults] = useState<AvailableNumber[] | null>(null);
  const [priceNote, setPriceNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [buying, setBuying] = useState<AvailableNumber | null>(null);

  const search = () => {
    setBusy(true);
    searchAvailable({ area_code: areaCode, contains, number_type: type })
      .then((d) => { setResults(d.numbers); setPriceNote(d.price_note); })
      .catch((e) => say(String(e.message || e), "err"))
      .finally(() => setBusy(false));
  };

  return (
    <>
      <Card title="Search available numbers" hint="Searching is free — buying charges the Twilio account">
        <div className="flex flex-wrap items-end gap-3">
          <label className="block">
            <span className="mb-1 block text-[11px] font-semibold text-gray-500">Area code</span>
            <Input value={areaCode} onChange={setAreaCode} mono placeholder="662" onEnter={search} />
          </label>
          <label className="block">
            <span className="mb-1 block text-[11px] font-semibold text-gray-500">Contains (digits/letters)</span>
            <Input value={contains} onChange={setContains} mono placeholder="e.g. 360" onEnter={search} />
          </label>
          <div>
            <span className="mb-1 block text-[11px] font-semibold text-gray-500">Type</span>
            <div className="flex overflow-hidden rounded-lg border border-gray-200">
              {(["local", "tollfree"] as const).map((t) => (
                <button
                  key={t}
                  onClick={() => setType(t)}
                  className={`px-3 py-2 text-[11px] font-semibold transition-colors ${
                    type === t ? "bg-gray-900 text-white" : "bg-white text-gray-500 hover:bg-gray-50"
                  }`}
                >
                  {t === "local" ? "Local" : "Toll-free"}
                </button>
              ))}
            </div>
          </div>
          <Btn kind="primary" onClick={search} disabled={busy}>
            {busy ? "Searching…" : "Search"}
          </Btn>
          {priceNote && <span className="pb-2 text-[11px] text-gray-400">{priceNote}</span>}
        </div>
      </Card>

      {results && (
        <Card title={`Available · ${results.length}`} pad={false}>
          {results.length === 0 ? (
            <Empty>No matches — try a nearby area code.</Empty>
          ) : (
            <table className="w-full text-xs">
              <thead className="border-b border-gray-100 bg-gray-50/60">
                <tr>
                  <Th>Number</Th>
                  <Th>Region</Th>
                  <Th>Capabilities</Th>
                  <Th right />
                </tr>
              </thead>
              <tbody>
                {results.map((n) => (
                  <tr key={n.phone_number} className="border-b border-gray-50 transition-colors hover:bg-gray-50/50">
                    <td className="px-4 py-3 font-mono text-[13px] font-semibold tnum text-gray-900">
                      {fmtPhone(n.phone_number)}
                    </td>
                    <td className="px-4 py-3 text-gray-500">
                      {[n.locality, n.region].filter(Boolean).join(", ") || "—"}
                    </td>
                    <td className="px-4 py-3">
                      <div className="flex gap-1">
                        {Object.entries(n.capabilities)
                          .filter(([, v]) => v)
                          .map(([k]) => (
                            <Chip key={k} tone="gray">{k.toUpperCase()}</Chip>
                          ))}
                      </div>
                    </td>
                    <td className="px-4 py-3 text-right">
                      <Btn small kind="primary" onClick={() => setBuying(n)}>Buy</Btn>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>
      )}

      {buying && (
        <BuyConfirmModal
          number={buying}
          onClose={() => setBuying(null)}
          onBought={(msg) => { setBuying(null); say(msg); onDone(); }}
          say={say}
        />
      )}
    </>
  );
}

function BuyConfirmModal(props: {
  number: AvailableNumber;
  onClose: () => void;
  onBought: (msg: string) => void;
  say: Say;
}) {
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <Modal title={`Buy ${fmtPhone(props.number.phone_number)}`} onClose={props.onClose}>
      <div className="space-y-3">
        <p className="text-xs leading-relaxed text-gray-600">
          This purchases the number on the <span className="font-semibold">live Twilio account</span> (~$1.15/mo
          recurring) and wires its inbound call + SMS webhooks to the CRM automatically.
        </p>
        <label className="block">
          <span className="mb-1 block text-[11px] font-semibold text-gray-500">Friendly name (optional)</span>
          <Input value={name} onChange={setName} wide placeholder="e.g. Oxford MS pool" />
        </label>
        <div className="flex justify-end gap-2 pt-1">
          <Btn onClick={props.onClose}>Cancel</Btn>
          <Btn
            kind="primary"
            disabled={busy}
            onClick={() => {
              setBusy(true);
              buyNumber(props.number.phone_number, name || undefined)
                .then((r) => props.onBought(`Purchased ${fmtPhone(r.phone_number)}${r.wired_to_crm ? " — inbound wired to the CRM" : ""}`))
                .catch((e) => { setBusy(false); props.say(String(e.message || e), "err"); });
            }}
          >
            {busy ? "Purchasing…" : "Confirm purchase"}
          </Btn>
        </div>
      </div>
    </Modal>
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

/* ----------------------------- Templates page ----------------------------- */

const SAMPLE = { first_name: "Sarah", name: "Sarah Miller", city: "Oxford", state: "MS" };
const renderSample = (tpl: string) =>
  Object.entries(SAMPLE).reduce((s, [k, v]) => s.replaceAll(`{${k}}`, v), tpl);

function TemplatesPage({ say }: { say: Say }) {
  const [templates, setTemplates] = useState<SmsTemplate[] | null>(null);
  const [editing, setEditing] = useState<SmsTemplate | "new" | null>(null);

  const load = useCallback(() => {
    fetchSmsTemplates().then((d) => setTemplates(d.templates)).catch((e) => say(String(e.message || e), "err"));
  }, [say]);
  useEffect(load, [load]);

  return (
    <>
      <Card
        title={`Templates ${templates ? `· ${templates.length}` : ""}`}
        hint="Used by the inbox composer and as strategy no-answer fallbacks. Merge fields: {first_name} {name} {city} {state}"
        actions={<Btn kind="primary" onClick={() => setEditing("new")}>+ New Template</Btn>}
        pad={false}
      >
        {!templates ? (
          <Empty>Loading…</Empty>
        ) : templates.length === 0 ? (
          <Empty>No templates yet — create the first one.</Empty>
        ) : (
          <table className="w-full text-xs">
            <thead className="border-b border-gray-100 bg-gray-50/60">
              <tr>
                <Th>Name</Th>
                <Th>Body</Th>
                <Th>Status</Th>
                <Th>Updated</Th>
                <Th right />
              </tr>
            </thead>
            <tbody>
              {templates.map((t) => (
                <tr key={t.id} className="border-b border-gray-50 transition-colors hover:bg-gray-50/50">
                  <td className="whitespace-nowrap px-4 py-3 font-semibold text-gray-900">{t.name}</td>
                  <td className="max-w-md px-4 py-3 text-gray-500">
                    <span className="line-clamp-2">{t.body}</span>
                  </td>
                  <td className="px-4 py-3">{t.enabled ? <Chip tone="green">enabled</Chip> : <Chip>disabled</Chip>}</td>
                  <td className="whitespace-nowrap px-4 py-3 text-gray-400">{timeAgo(t.updated_at)}</td>
                  <td className="px-4 py-3 text-right">
                    <div className="flex justify-end gap-1.5">
                      <Btn small onClick={() => setEditing(t)}>Edit</Btn>
                      <Btn
                        small
                        kind="danger"
                        onClick={() =>
                          deleteSmsTemplate(t.id)
                            .then(() => { say("Template deleted"); load(); })
                            .catch((e) => say(String(e.message || e), "err"))
                        }
                      >
                        Delete
                      </Btn>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>

      {editing && (
        <TemplateModal
          template={editing === "new" ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={() => { setEditing(null); say("Template saved"); load(); }}
          say={say}
        />
      )}
    </>
  );
}

function TemplateModal(props: {
  template: SmsTemplate | null;
  onClose: () => void;
  onSaved: () => void;
  say: Say;
}) {
  const [name, setName] = useState(props.template?.name || "");
  const [body, setBody] = useState(props.template?.body || "");
  const [enabled, setEnabled] = useState(props.template?.enabled ?? true);
  const preview = useMemo(() => renderSample(body), [body]);
  const hasStop = /stop/i.test(body);

  const save = () => {
    const t = { name: name.trim(), body: body.trim(), enabled };
    if (!t.name || !t.body) return props.say("Name and body are required", "err");
    (props.template ? updateSmsTemplate(props.template.id, t) : createSmsTemplate(t))
      .then(props.onSaved)
      .catch((e) => props.say(String(e.message || e), "err"));
  };

  return (
    <Modal title={props.template ? `Edit "${props.template.name}"` : "New template"} onClose={props.onClose}>
      <div className="space-y-3">
        <label className="block">
          <span className="mb-1 block text-[11px] font-semibold text-gray-500">Name</span>
          <Input value={name} onChange={setName} wide placeholder="e.g. No-answer follow-up" />
        </label>
        <label className="block">
          <span className="mb-1 block text-[11px] font-semibold text-gray-500">Message</span>
          <textarea
            value={body}
            onChange={(e) => setBody(e.target.value)}
            rows={4}
            placeholder="Hi {first_name}, …"
            className="w-full rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs text-gray-800 placeholder-gray-300 outline-none transition-colors focus:border-blue-400"
          />
        </label>
        <div className="flex flex-wrap gap-1">
          {Object.keys(SAMPLE).map((k) => (
            <button
              key={k}
              onClick={() => setBody((b) => b + `{${k}}`)}
              className="rounded-full border border-gray-200 bg-gray-50 px-2 py-0.5 font-mono text-[10px] text-gray-500 transition-colors hover:border-blue-300 hover:text-blue-600"
            >
              {"{" + k + "}"}
            </button>
          ))}
        </div>
        {body.trim() && (
          <div className="rounded-xl border border-gray-100 bg-gray-50 p-3">
            <div className="mb-1 text-[10px] font-bold uppercase tracking-wide text-gray-400">Preview</div>
            <p className="text-xs leading-relaxed text-gray-700">{preview}</p>
            {!hasStop && (
              <p className="mt-1.5 text-[10px] text-amber-600">
                “Reply STOP to opt out.” will be appended automatically at send time.
              </p>
            )}
          </div>
        )}
        <div className="flex items-center gap-2">
          <Toggle on={enabled} onChange={setEnabled} />
          <span className="text-[11px] font-medium text-gray-500">Enabled (visible in pickers)</span>
        </div>
        <div className="flex justify-end gap-2 pt-1">
          <Btn onClick={props.onClose}>Cancel</Btn>
          <Btn kind="primary" onClick={save}>Save template</Btn>
        </div>
      </div>
    </Modal>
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
          label="Surplus-human policy"
          hint="When more than one human answers at once: hang up the extras, or play the identification clip (both count as abandoned)."
        >
          <select
            value={settings.pd_surplus_policy}
            onChange={(e) => put({ pd_surplus_policy: e.target.value as PhoneSettings["pd_surplus_policy"] })}
            className="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs text-gray-700 outline-none focus:border-blue-400"
          >
            <option value="hangup">Hang up</option>
            <option value="message">Play ID message</option>
          </select>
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
