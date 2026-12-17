// Shared primitives for the Phone System /admin shell (RYVEN light): extracted
// from admin.tsx so feature pages (twilioAdmin.tsx) can reuse them without a
// module cycle. Visual language: white cards on gray-50, gray-200 hairlines,
// blue-600 primary, mono tabular numerals for anything phone- or money-shaped.
import { useState, type ReactNode } from "react";

export type Say = (msg: string, tone?: "ok" | "err") => void;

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

export function Card(props: { title?: string; hint?: string; actions?: ReactNode; children: ReactNode; pad?: boolean }) {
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

export function Btn(props: {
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

export function Toggle(props: { on: boolean; onChange: (v: boolean) => void; disabled?: boolean }) {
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

export function Chip(props: { children: ReactNode; tone?: "green" | "gray" | "blue" | "amber" | "rose" | "violet"; title?: string }) {
  const tones: Record<string, string> = {
    green: "bg-emerald-50 text-emerald-700 border-emerald-200",
    blue: "bg-blue-50 text-blue-700 border-blue-200",
    amber: "bg-amber-50 text-amber-700 border-amber-200",
    rose: "bg-rose-50 text-rose-600 border-rose-200",
    violet: "bg-violet-50 text-violet-600 border-violet-200",
    gray: "bg-gray-50 text-gray-500 border-gray-200",
  };
  return (
    <span
      title={props.title}
      className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${tones[props.tone ?? "gray"]}`}
    >
      {props.children}
    </span>
  );
}

export function Input(props: {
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

export function Th(props: { children?: ReactNode; right?: boolean }) {
  return (
    <th className={`whitespace-nowrap px-4 py-2.5 text-[10px] font-bold uppercase tracking-wider text-gray-400 ${props.right ? "text-right" : "text-left"}`}>
      {props.children}
    </th>
  );
}

export function Empty(props: { children: ReactNode }) {
  return <div className="grid place-items-center px-6 py-14 text-center text-xs text-gray-400">{props.children}</div>;
}

export function Notice(props: { msg: string | null; tone: "ok" | "err"; onClose: () => void }) {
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

export function Modal(props: { title: string; children: ReactNode; onClose: () => void; wide?: boolean }) {
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-gray-900/30 p-6" onClick={props.onClose}>
      <div
        className={`w-full ${props.wide ? "max-w-lg" : "max-w-md"} rounded-2xl border border-gray-200 bg-white p-5 shadow-xl`}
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

/** Copy-to-clipboard affordance for webhook URLs and SIDs. */
export function CopyBtn({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      onClick={() => {
        navigator.clipboard?.writeText(text).then(() => {
          setDone(true);
          setTimeout(() => setDone(false), 1200);
        });
      }}
      title="Copy"
      className={`shrink-0 rounded-md border px-1.5 py-0.5 text-[9px] font-bold uppercase tracking-wide transition-colors ${
        done ? "border-emerald-200 bg-emerald-50 text-emerald-600" : "border-gray-200 bg-white text-gray-400 hover:text-gray-700"
      }`}
    >
      {done ? "✓" : "copy"}
    </button>
  );
}
