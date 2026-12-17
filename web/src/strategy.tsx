import { useEffect, useRef, useState } from "react";
import {
  fetchStrategies,
  fetchTemplates,
  createStrategy,
  updateStrategy,
  deleteStrategy,
  fetchVmRecordings,
  uploadVmRecording,
  deleteVmRecording,
  fetchManagedTemplates,
  saveManagedTemplate,
  deleteManagedTemplate,
  type Strategy,
  type StrategyInput,
  type SmsTemplate,
  type ManagedSmsTemplate,
  type VmRecording,
} from "./api";
import { VmRecordings } from "./components";
import { useDialer, loadCallerIds } from "./dialer";
import { cx, Ic, I } from "./leadsPage";
import { COLOR, colorOf, field, Modal } from "./libraryKit";
import type { Playlist } from "./agendas";

/* ============================================================================
 * Dialing Patterns — the cadence layer of Manage Agendas v2. A pattern is the
 * play the auto-dialer runs on every lead in a playlist: text-first, calls,
 * voicemail drop, no-answer text. UI copy says "pattern"; code + API keep the
 * original Strategy naming (crm.dial_strategies).
 * ========================================================================== */

const BLANK: StrategyInput = {
  name: "",
  max_attempts: 3,
  delay_min_sec: 1,
  delay_max_sec: 5,
  sms_enabled: false,
  sms_template_id: null,
  sms_template_title: null,
  is_default: false,
  sms_before_call: true, // the new default flow: text → wait → call
  sms_before_delay_sec: 10,
  vm_recording_id: null,
  parallel_lines: 1, // 1 = sequential; 2..4 = multi-line Power Dialer run
  caller_numbers: [], // outbound caller-ID pool (empty = dialer's own pick)
};

/** +14705551234 → (470) 555-1234 for the number chips; other shapes pass through. */
const fmtNum = (n: string) => n.replace(/^\+1(\d{3})(\d{3})(\d{4})$/, "($1) $2-$3");

/* Stable per-pattern accent — cycles the shared library palette by id, so the
 * grid gets the Filters tab's color variety without a schema change. */
const PALETTE = Object.keys(COLOR);
const accentOf = (id?: number) => colorOf(id == null ? "violet" : PALETTE[id % PALETTE.length]);

/* ------------------------------------------------------------- flow chips -- */
type Step = { label: string; sub?: string };

/** The ordered play a pattern runs on a lead — drives the card + builder preview. */
function patternSteps(s: StrategyInput, vmName?: string | null): Step[] {
  const steps: Step[] = [];
  if (s.sms_before_call && s.sms_template_id != null)
    steps.push({ label: "Text first", sub: `wait ${s.sms_before_delay_sec}s` });
  steps.push({
    label: s.max_attempts === 1 ? "Call once" : `Call ×${s.max_attempts}`,
    sub: s.max_attempts > 1 ? `${s.delay_min_sec}–${s.delay_max_sec}s apart` : undefined,
  });
  if (s.vm_recording_id != null) steps.push({ label: "VM drop", sub: vmName || undefined });
  if (s.sms_enabled && s.sms_template_id != null) steps.push({ label: "Text if no answer" });
  return steps;
}

function FlowChips(props: { steps: Step[]; c: ReturnType<typeof colorOf>; onTinted?: boolean }) {
  return (
    <div className="flex flex-wrap items-center gap-x-1.5 gap-y-2">
      {props.steps.map((st, i) => (
        <span key={i} className="flex items-center gap-1.5">
          {i > 0 && (
            <span className="text-gray-300">
              <Ic d={I.chevR} s={10} sw={3} />
            </span>
          )}
          <span
            title={st.sub ? `${st.label} · ${st.sub}` : st.label}
            className={cx(
              "inline-flex max-w-[200px] items-baseline gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold",
              props.onTinted ? "bg-white/80 text-gray-700 ring-1 ring-black/5" : cx(props.c.soft, props.c.text),
            )}
          >
            {st.label}
            {st.sub && <span className="truncate font-medium opacity-60">· {st.sub}</span>}
          </span>
        </span>
      ))}
    </div>
  );
}

/* ----------------------------------------------------------------- ⋯ menu -- */
function PatternMenu(props: {
  isDefault: boolean;
  onEdit: () => void;
  onDuplicate: () => void;
  onMakeDefault: () => void;
  onDelete: () => void;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const onDoc = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) props.onClose(); };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, [props]);
  const item = "flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-[12.5px] font-medium text-gray-700 hover:bg-gray-50";
  return (
    <div ref={ref} className="absolute right-3 top-11 z-30 w-52 rounded-xl bg-white p-1.5 shadow-[0_20px_48px_-12px_rgba(16,24,40,0.28)] ring-1 ring-gray-100">
      <button className={item} onClick={props.onEdit}>Edit</button>
      <button className={item} onClick={props.onDuplicate}>Duplicate</button>
      {!props.isDefault && <button className={item} onClick={props.onMakeDefault}>Make default</button>}
      <div className="my-1 h-px bg-gray-100" />
      <button className={cx(item, "text-rose-600 hover:bg-rose-50")} onClick={props.onDelete}>Delete</button>
    </div>
  );
}

/* ------------------------------------------------------------ pattern card -- */
function PatternCard(props: {
  s: Strategy;
  vms: VmRecording[];
  /** null = playlists unknown (legacy standalone page) */
  usedBy: number | null;
  onEdit: () => void;
  onDuplicate: () => void;
  onMakeDefault: () => void;
  onDelete: () => void;
}) {
  const { s } = props;
  const c = accentOf(s.id);
  const [menu, setMenu] = useState(false);
  const vmName = s.vm_recording_id != null ? props.vms.find((r) => r.id === s.vm_recording_id)?.name || null : null;
  const steps = patternSteps(s, vmName);
  const texting = s.sms_template_id != null && (s.sms_enabled || s.sms_before_call);
  return (
    <div className="group relative flex flex-col rounded-2xl border border-gray-200/80 bg-white shadow-sm transition-shadow hover:shadow-md">
      <span className={cx("absolute left-0 top-0 h-full w-1 rounded-l-2xl", c.bar)} />
      <div className="flex items-start gap-2 px-5 pt-4">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <h3 className="truncate text-[15px] font-bold text-gray-900">{s.name}</h3>
            {s.is_default && (
              <span className="shrink-0 rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-emerald-700">Default</span>
            )}
            {s.parallel_lines > 1 && (
              <span className="shrink-0 rounded-full bg-violet-50 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-violet-700">
                {s.parallel_lines} lines
              </span>
            )}
          </div>
          <p className="mt-0.5 text-[12px] text-gray-400">
            <span className="font-bold text-gray-700 tnum">{s.max_attempts}×</span> call attempts
            {s.max_attempts > 1 && <> · {s.delay_min_sec}–{s.delay_max_sec}s between</>}
            {s.caller_numbers.length > 0 && (
              <> · rotates <span className="font-bold text-gray-700 tnum">{s.caller_numbers.length}</span> caller ID{s.caller_numbers.length > 1 ? "s" : ""}</>
            )}
          </p>
        </div>
        <div className={cx("flex shrink-0 items-center gap-1 transition-opacity", menu ? "opacity-100" : "opacity-0 group-hover:opacity-100")}>
          <button onClick={props.onEdit} title="Edit" className="grid h-7 w-7 place-items-center rounded-full text-gray-400 hover:bg-gray-100 hover:text-gray-700">
            <Ic d={<path d="M4 20h4L18.5 9.5a2.12 2.12 0 0 0-3-3L5 17v3zM13.5 6.5l3 3" />} s={14} />
          </button>
          <button onClick={() => setMenu((m) => !m)} title="More" className={cx("grid h-7 w-7 place-items-center rounded-full text-gray-400 hover:bg-gray-100 hover:text-gray-700", menu && "bg-gray-100 text-gray-700")}>
            <Ic d={<path d="M5 12h.01M12 12h.01M19 12h.01" />} s={16} sw={3} />
          </button>
        </div>
      </div>
      {menu && (
        <PatternMenu
          isDefault={s.is_default}
          onEdit={() => { setMenu(false); props.onEdit(); }}
          onDuplicate={() => { setMenu(false); props.onDuplicate(); }}
          onMakeDefault={() => { setMenu(false); props.onMakeDefault(); }}
          onDelete={() => { setMenu(false); props.onDelete(); }}
          onClose={() => setMenu(false)}
        />
      )}
      <div className="px-5 py-3">
        <FlowChips steps={steps} c={c} />
      </div>
      <div className="mt-auto flex items-center gap-1.5 border-t border-gray-100 px-5 py-2.5">
        <Ic d={I.bolt} s={12} />
        <span className="truncate text-[12px] font-medium text-gray-500">
          {props.usedBy == null
            ? "Dialing pattern"
            : props.usedBy === 0
              ? "Not in a playlist yet"
              : props.usedBy === 1
                ? "Used by 1 playlist"
                : `Used by ${props.usedBy} playlists`}
        </span>
        <span className="ml-auto truncate text-[11px] text-gray-400">
          {texting ? <>texts “{s.sms_template_title || `#${s.sms_template_id}`}”</> : "no texting"}
        </span>
      </div>
    </div>
  );
}

/** "Dialing Patterns" — manage the named auto-dial plays the desk runner uses. */
export function StrategyManager(props: { playlists?: Playlist[] }) {
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [templates, setTemplates] = useState<SmsTemplate[]>([]);
  const [editing, setEditing] = useState<StrategyInput & { id?: number } | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState<string | null>(null);

  const [vms, setVms] = useState<VmRecording[]>([]);
  const refresh = () => fetchStrategies().then(setStrategies);
  const refreshVms = () => fetchVmRecordings().then(setVms);
  useEffect(() => {
    Promise.all([fetchStrategies(), fetchTemplates(), fetchVmRecordings()])
      .then(([s, t, v]) => {
        setStrategies(s);
        setTemplates(t);
        setVms(v);
      })
      .catch((e) => setErr(String(e?.message || e)))
      .finally(() => setLoading(false));
  }, []);
  const onVmUpload = async (name: string, blob: Blob) => {
    await uploadVmRecording(name, blob);
    refreshVms();
  };
  const onVmDelete = async (id: number) => {
    await deleteVmRecording(id);
    refreshVms();
  };

  const save = async () => {
    if (!editing) return;
    setErr(null);
    const { id, ...body } = editing;
    // attach the template title so the list/runner can show it without a lookup
    const tpl = templates.find((t) => t.id === body.sms_template_id);
    body.sms_template_title = tpl?.title ?? null;
    try {
      if (id) await updateStrategy(id, body);
      else await createStrategy(body);
      setEditing(null);
      await refresh();
    } catch (e) {
      setErr(String((e as Error)?.message || e));
    }
  };

  const remove = async (s: Strategy) => {
    if (!confirm(`Delete the “${s.name}” dialing pattern?`)) return;
    await deleteStrategy(s.id);
    refresh();
  };
  const duplicate = async (s: Strategy) => {
    const { id: _id, ...body } = s;
    await createStrategy({ ...body, name: `${s.name} (copy)`, is_default: false });
    refresh();
  };
  const makeDefault = async (s: Strategy) => {
    const { id, ...body } = s;
    await updateStrategy(id, { ...body, is_default: true });
    refresh();
  };

  const usedBy = (id: number) =>
    props.playlists ? props.playlists.filter((p) => p.strategy_id === id).length : null;

  const ghostTile = (
    <button
      onClick={() => setEditing({ ...BLANK })}
      className="grid min-h-[150px] place-items-center rounded-2xl border-2 border-dashed border-gray-200 text-gray-400 transition-colors hover:border-gray-400 hover:text-gray-600"
    >
      <span className="flex flex-col items-center gap-1.5">
        <span className="grid h-10 w-10 place-items-center rounded-full bg-gray-100"><Ic d={I.plus} s={18} sw={2.2} /></span>
        <span className="text-[13px] font-semibold">New pattern</span>
      </span>
    </button>
  );

  return (
    <div className="scroll min-h-0 flex-1 overflow-y-auto p-1">
      <div className="mb-2 flex items-center gap-2 px-1">
        <p className="text-[12px] text-gray-400">The play the auto-dialer runs on a lead — each playlist picks one.</p>
        <button
          onClick={() => setEditing({ ...BLANK })}
          className="ml-auto inline-flex items-center gap-1.5 rounded-full bg-gray-900 px-4 py-2 text-[12.5px] font-semibold text-white shadow-[0_6px_16px_-6px_rgba(16,24,40,0.5)] hover:bg-black"
        >
          <Ic d={I.plus} s={13} sw={2.2} /> New pattern
        </button>
      </div>

      {err && <p className="mb-3 rounded-xl bg-rose-50 px-3 py-2 text-xs text-rose-600">{err}</p>}

      {loading ? (
        <p className="px-1 text-sm text-gray-400">Loading…</p>
      ) : strategies.length === 0 ? (
        <div className="grid place-items-center py-16">
          <div className="text-center">
            <span className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-gray-100 text-gray-400"><Ic d={I.bolt} s={22} /></span>
            <p className="text-[14px] font-semibold text-gray-700">No dialing patterns yet</p>
            <p className="mt-1 text-[12px] text-gray-400">A pattern is the play the auto-dialer runs — texts, call attempts and voicemail drops.</p>
            <button onClick={() => setEditing({ ...BLANK })} className="mt-4 rounded-full bg-gray-900 px-4 py-2 text-[13px] font-semibold text-white hover:bg-black">Create your first pattern</button>
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {strategies.map((s) => (
            <PatternCard
              key={s.id}
              s={s}
              vms={vms}
              usedBy={usedBy(s.id)}
              onEdit={() => setEditing({ ...s })}
              onDuplicate={() => duplicate(s)}
              onMakeDefault={() => makeDefault(s)}
              onDelete={() => remove(s)}
            />
          ))}
          {ghostTile}
        </div>
      )}

      {editing && (
        <StrategyForm
          value={editing}
          templates={templates}
          recordings={vms}
          onChange={setEditing}
          onCancel={() => {
            setEditing(null);
            setErr(null);
          }}
          onSave={save}
        />
      )}

      {/* Templates live here alongside the VM drop clips (user request 2026-07-11):
          the same texts the patterns' no-answer fallback, the inbox composer and
          SMS drops pick from. Changes refresh the builder's picker above. */}
      <div className="mt-6 grid items-start gap-4 lg:grid-cols-2">
        <VmRecordings recordings={vms} onUpload={onVmUpload} onDelete={onVmDelete} />
        <SmsTemplatesPanel onChanged={() => fetchTemplates().then(setTemplates)} />
      </div>
    </div>
  );
}

/* ------------------------------ SMS templates ------------------------------ */

const MERGE_SAMPLE = { first_name: "Sarah", name: "Sarah Miller", city: "Oxford", state: "MS" };
const renderMergeSample = (tpl: string) =>
  Object.entries(MERGE_SAMPLE).reduce((s, [k, v]) => s.replaceAll(`{${k}}`, v), tpl);

function SmsTemplatesPanel(props: { onChanged: () => void }) {
  const [templates, setTemplates] = useState<ManagedSmsTemplate[] | null>(null);
  const [editing, setEditing] = useState<{ id?: number; name: string; body: string; enabled: boolean } | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const refresh = () => fetchManagedTemplates().then(setTemplates);
  useEffect(() => {
    refresh();
  }, []);

  const save = async () => {
    if (!editing) return;
    if (!editing.name.trim() || !editing.body.trim()) {
      setErr("Name and message are required");
      return;
    }
    setErr(null);
    try {
      await saveManagedTemplate({ ...editing, name: editing.name.trim(), body: editing.body.trim() });
      setEditing(null);
      await refresh();
      props.onChanged();
    } catch (e) {
      setErr(String((e as Error)?.message || e));
    }
  };

  const remove = async (t: ManagedSmsTemplate) => {
    if (!confirm(`Delete template "${t.name}"?`)) return;
    await deleteManagedTemplate(t.id);
    await refresh();
    props.onChanged();
  };

  return (
    <section className="rounded-xl border border-gray-200 bg-white">
      <header className="flex items-center gap-3 border-b border-gray-100 px-4 py-3">
        <div>
          <h2 className="text-sm font-semibold text-gray-900">SMS templates</h2>
          <p className="text-[11px] text-gray-500">
            What the patterns text on no-answer — also used by the inbox composer and SMS drops.
            "Reply STOP to opt out." is appended automatically at send time.
          </p>
        </div>
        <button
          onClick={() => setEditing({ name: "", body: "", enabled: true })}
          className="ml-auto rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white shadow-sm hover:bg-blue-700"
        >
          + New template
        </button>
      </header>

      <div className="space-y-2 p-4">
        {err && <p className="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-600">{err}</p>}
        {!templates ? (
          <p className="text-xs text-gray-400">Loading…</p>
        ) : templates.length === 0 && !editing ? (
          <p className="rounded-xl border border-dashed border-gray-300 p-5 text-center text-xs text-gray-500">
            No templates yet — create the first one so patterns have a no-answer text to send.
          </p>
        ) : (
          templates.map((t) => (
            <div key={t.id} className="flex items-center gap-3 rounded-xl border border-gray-200 px-3.5 py-2.5">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="truncate text-xs font-semibold text-gray-900">{t.name}</span>
                  {!t.enabled && (
                    <span className="rounded bg-gray-100 px-1.5 py-0.5 text-[10px] font-semibold text-gray-500">disabled</span>
                  )}
                </div>
                <p className="mt-0.5 truncate text-[11px] text-gray-500">{t.body}</p>
              </div>
              <button
                onClick={() => setEditing({ id: t.id, name: t.name, body: t.body, enabled: t.enabled })}
                className="rounded-md border border-gray-300 bg-white px-2.5 py-1 text-[11px] font-medium text-gray-600 hover:bg-gray-50"
              >
                Edit
              </button>
              <button
                onClick={() => remove(t)}
                className="rounded-md border border-rose-200 bg-white px-2.5 py-1 text-[11px] font-medium text-rose-600 hover:bg-rose-50"
              >
                Delete
              </button>
            </div>
          ))
        )}

        {editing && (
          <div className="space-y-3 rounded-xl border border-blue-200 bg-blue-50/40 p-4">
            <label className="block">
              <span className="mb-1 block text-[11px] font-medium text-gray-600">Name</span>
              <input
                value={editing.name}
                onChange={(e) => setEditing({ ...editing, name: e.target.value })}
                placeholder="e.g. No-answer follow-up"
                className="w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-xs text-gray-800 outline-none focus:border-blue-400"
              />
            </label>
            <label className="block">
              <span className="mb-1 block text-[11px] font-medium text-gray-600">Message</span>
              <textarea
                value={editing.body}
                onChange={(e) => setEditing({ ...editing, body: e.target.value })}
                rows={3}
                placeholder="Hi {first_name}, …"
                className="w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-xs text-gray-800 outline-none focus:border-blue-400"
              />
            </label>
            <div className="flex flex-wrap gap-1">
              {Object.keys(MERGE_SAMPLE).map((k) => (
                <button
                  key={k}
                  onClick={() => setEditing({ ...editing, body: editing.body + `{${k}}` })}
                  className="rounded-full border border-gray-300 bg-white px-2 py-0.5 font-mono text-[10px] text-gray-500 hover:border-blue-300 hover:text-blue-600"
                >
                  {"{" + k + "}"}
                </button>
              ))}
            </div>
            {editing.body.trim() && (
              <p className="rounded-lg bg-white px-3 py-2 text-[11px] leading-relaxed text-gray-600">
                <span className="mr-1 font-semibold text-gray-400">Preview:</span>
                {renderMergeSample(editing.body)}
              </p>
            )}
            <label className="flex items-center gap-2 text-[11px] font-medium text-gray-600">
              <input
                type="checkbox"
                checked={editing.enabled}
                onChange={(e) => setEditing({ ...editing, enabled: e.target.checked })}
              />
              Enabled (visible in pickers)
            </label>
            <div className="flex justify-end gap-2">
              <button
                onClick={() => {
                  setEditing(null);
                  setErr(null);
                }}
                className="rounded-lg border border-gray-300 bg-white px-3 py-1.5 text-xs font-medium text-gray-600 hover:bg-gray-50"
              >
                Cancel
              </button>
              <button
                onClick={save}
                className="rounded-lg bg-blue-600 px-3.5 py-1.5 text-xs font-medium text-white shadow-sm hover:bg-blue-700"
              >
                Save template
              </button>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}

/* ------------------------------ pattern builder ---------------------------- */

const LABEL = "mb-1.5 block text-[11px] font-bold uppercase tracking-wider text-gray-400";

function NumberField(props: {
  label: string;
  value: number;
  min?: number;
  max?: number;
  step?: number;
  onChange: (n: number) => void;
}) {
  return (
    <label className="block">
      <span className={LABEL}>{props.label}</span>
      <input
        type="number"
        value={props.value}
        min={props.min}
        max={props.max}
        step={props.step ?? 1}
        onChange={(e) => props.onChange(Number(e.target.value))}
        className={field}
      />
    </label>
  );
}

function StrategyForm(props: {
  value: StrategyInput & { id?: number };
  templates: SmsTemplate[];
  recordings: VmRecording[];
  onChange: (v: StrategyInput & { id?: number }) => void;
  onCancel: () => void;
  onSave: () => void;
}) {
  const { value: v, onChange } = props;
  const set = (patch: Partial<StrategyInput>) => onChange({ ...v, ...patch });
  const c = accentOf(v.id);
  const vmName = v.vm_recording_id != null ? props.recordings.find((r) => r.id === v.vm_recording_id)?.name || null : null;
  const steps = patternSteps(v, vmName);
  const templateMissing = (v.sms_before_call || v.sms_enabled) && v.sms_template_id == null;
  // the account's owned Twilio numbers, for the caller-ID pool chips
  const { callerIds } = useDialer();
  useEffect(() => {
    loadCallerIds();
  }, []);
  const ownedNums = Object.keys(callerIds);
  const parallel = v.parallel_lines > 1;
  const toggleNum = (n: string) =>
    set({
      caller_numbers: v.caller_numbers.includes(n)
        ? v.caller_numbers.filter((x) => x !== n)
        : [...v.caller_numbers, n],
    });
  return (
    <Modal onClose={props.onCancel} className="max-w-2xl">
      {/* header */}
      <div className="flex items-center gap-3 border-b border-gray-100 px-6 py-4">
        <span className={cx("h-8 w-1.5 rounded-full", c.bar)} />
        <div>
          <h2 className="text-[17px] font-bold text-gray-900">{v.id ? "Edit dialing pattern" : "New dialing pattern"}</h2>
          <p className="text-[12px] text-gray-400">The play the auto-dialer runs on every lead — texts, calls, voicemail.</p>
        </div>
        <button onClick={props.onCancel} className="ml-auto grid h-9 w-9 place-items-center rounded-full text-gray-400 hover:bg-gray-100 hover:text-gray-700">
          <Ic d={I.x} s={15} sw={2} />
        </button>
      </div>

      {/* body */}
      <div className="scroll min-h-0 flex-1 space-y-4 overflow-y-auto bg-gray-50/60 p-5">
        {/* live play preview — updates as the fields below change */}
        <div className={cx("rounded-2xl border p-4", c.border, c.soft)}>
          <p className="mb-2 text-[11px] font-bold uppercase tracking-wider text-gray-500">The play — what a lead experiences</p>
          <FlowChips steps={steps} c={c} onTinted />
        </div>

        <div>
          <span className={LABEL}>Pattern name</span>
          <input
            value={v.name}
            autoFocus
            placeholder="e.g. Aggressive follow-up"
            onChange={(e) => set({ name: e.target.value })}
            className={field}
          />
        </div>

        <div className="grid grid-cols-3 gap-3">
          <NumberField
            label="Times to call"
            value={v.max_attempts}
            min={1}
            max={10}
            onChange={(n) => set({ max_attempts: n })}
          />
          <NumberField
            label="Retry delay min (s)"
            value={v.delay_min_sec}
            min={0}
            max={60}
            step={0.5}
            onChange={(n) => set({ delay_min_sec: n })}
          />
          <NumberField
            label="Retry delay max (s)"
            value={v.delay_max_sec}
            min={0}
            max={60}
            step={0.5}
            onChange={(n) => set({ delay_max_sec: n })}
          />
        </div>

        <div className="space-y-3 rounded-2xl border border-gray-200 bg-white p-4">
          <div className="text-[11px] font-bold uppercase tracking-wider text-gray-400">Texting</div>
          <label className="flex flex-col gap-1">
            <span className="text-[11px] font-medium text-gray-600">SMS template</span>
            <select
              value={v.sms_template_id ?? ""}
              onChange={(e) => set({ sms_template_id: e.target.value ? Number(e.target.value) : null })}
              className={field}
            >
              <option value="">— pick a template —</option>
              {props.templates.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.title}
                </option>
              ))}
            </select>
            {v.sms_template_id != null && (
              <p className="mt-1 line-clamp-2 text-[11px] text-gray-400">
                {props.templates.find((t) => t.id === v.sms_template_id)?.preview}
              </p>
            )}
          </label>
          <label className="flex flex-wrap items-center gap-2">
            <input
              type="checkbox"
              checked={v.sms_before_call}
              onChange={(e) => set({ sms_before_call: e.target.checked })}
              className="h-4 w-4 rounded border-gray-300"
            />
            <span className="text-xs font-medium text-gray-700">Text before calling, then wait</span>
            <input
              type="number"
              min={0}
              max={120}
              value={v.sms_before_delay_sec}
              disabled={!v.sms_before_call}
              onChange={(e) => set({ sms_before_delay_sec: Number(e.target.value) })}
              className="w-16 rounded-lg border border-gray-200 px-2 py-1 text-sm text-gray-800 outline-none focus:border-gray-900/40 disabled:bg-gray-50"
            />
            <span className="text-xs text-gray-600">sec before the call</span>
          </label>
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={v.sms_enabled}
              onChange={(e) => set({ sms_enabled: e.target.checked })}
              className="h-4 w-4 rounded border-gray-300"
            />
            <span className="text-xs font-medium text-gray-700">Text again if every call goes unanswered</span>
          </label>
          {templateMissing && (
            <p className="text-[11px] font-medium text-amber-600">Pick a template above — the texting steps only fire with one.</p>
          )}
        </div>

        <div className="rounded-2xl border border-gray-200 bg-white p-4">
          <label className="flex flex-col gap-1">
            <span className="text-[11px] font-bold uppercase tracking-wider text-gray-400">
              Voicemail drop
            </span>
            <select
              value={v.vm_recording_id ?? ""}
              onChange={(e) => set({ vm_recording_id: e.target.value ? Number(e.target.value) : null })}
              className={cx(field, "mt-1")}
            >
              <option value="">— don't drop a voicemail —</option>
              {props.recordings.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.name}
                </option>
              ))}
            </select>
            {props.recordings.length === 0 && (
              <span className="mt-1 text-[11px] text-amber-600">
                No clips yet — record one in "Voicemail drop clips" below, then pick it here.
              </span>
            )}
          </label>
        </div>

        <div className="space-y-3 rounded-2xl border border-gray-200 bg-white p-4">
          <div className="text-[11px] font-bold uppercase tracking-wider text-gray-400">Parallel dialing</div>
          <label className="flex flex-wrap items-center gap-2">
            <input
              type="checkbox"
              checked={parallel}
              onChange={(e) => set({ parallel_lines: e.target.checked ? 2 : 1 })}
              className="h-4 w-4 rounded border-gray-300"
            />
            <span className="text-xs font-medium text-gray-700">Dial several leads at once (multi-line Power Dialer)</span>
            {parallel && (
              <>
                <select
                  value={v.parallel_lines}
                  onChange={(e) => set({ parallel_lines: Number(e.target.value) })}
                  className="w-16 rounded-lg border border-gray-200 px-2 py-1 text-sm text-gray-800 outline-none focus:border-gray-900/40"
                >
                  {[2, 3, 4].map((n) => (
                    <option key={n} value={n}>{n}</option>
                  ))}
                </select>
                <span className="text-xs text-gray-600">lines</span>
              </>
            )}
          </label>
          <p className="text-[11px] leading-relaxed text-gray-400">
            {parallel
              ? `Playing this pattern opens the Power Dialer: ${v.parallel_lines} leads ring at once, answering machines are detected (VM drop above), the first human connects to you — an abandon-rate governor throttles lines automatically.`
              : "Off — leads are dialed one at a time."}
          </p>
        </div>

        <div className="space-y-3 rounded-2xl border border-gray-200 bg-white p-4">
          <div className="text-[11px] font-bold uppercase tracking-wider text-gray-400">Calling numbers</div>
          {ownedNums.length === 0 ? (
            <p className="text-[11px] text-gray-400">
              Couldn't load the account's Twilio numbers — calls will use the dialer's "Call from" pick.
            </p>
          ) : (
            <div className="flex flex-wrap gap-1.5">
              {ownedNums.map((n) => {
                const on = v.caller_numbers.includes(n);
                // Twilio's friendly name often IS the number — only show it when it adds info
                const label = callerIds[n];
                const named = label && label.replace(/\D/g, "").slice(-10) !== n.replace(/\D/g, "").slice(-10);
                return (
                  <button
                    key={n}
                    type="button"
                    onClick={() => toggleNum(n)}
                    className={cx(
                      "rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors",
                      on ? "border-gray-900 bg-gray-900 text-white" : "border-gray-200 bg-white text-gray-600 hover:border-gray-400",
                    )}
                  >
                    {fmtNum(n)}
                    {named ? <span className={on ? "text-white/60" : "text-gray-400"}> · {label}</span> : null}
                  </button>
                );
              })}
            </div>
          )}
          <p className="text-[11px] leading-relaxed text-gray-400">
            {v.caller_numbers.length > 1
              ? `Calls under this pattern rotate through the ${v.caller_numbers.length} selected numbers — spreads volume across caller IDs.`
              : v.caller_numbers.length === 1
                ? "Every call under this pattern goes out from the selected number."
                : "None selected — calls use the dialer's \"Call from\" pick (or the account default)."}
          </p>
        </div>

        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={v.is_default}
            onChange={(e) => set({ is_default: e.target.checked })}
            className="h-4 w-4 rounded border-gray-300"
          />
          <span className="text-xs font-medium text-gray-700">Make this the default pattern</span>
        </label>
      </div>

      {/* footer */}
      <div className="flex items-center gap-2 border-t border-gray-100 px-6 py-3.5">
        <p className="text-[12px] text-gray-400">Playlists pick one pattern; the desk runner follows it live.</p>
        <div className="ml-auto flex gap-2">
          <button onClick={props.onCancel} className="rounded-full border border-gray-200 bg-white px-4 py-2 text-[13px] font-semibold text-gray-600 hover:bg-gray-50">Cancel</button>
          <button
            onClick={props.onSave}
            disabled={!v.name.trim()}
            className="rounded-full bg-gray-900 px-5 py-2 text-[13px] font-semibold text-white shadow-sm hover:bg-black disabled:cursor-not-allowed disabled:opacity-40"
          >
            {v.id ? "Save changes" : "Create pattern"}
          </button>
        </div>
      </div>
    </Modal>
  );
}
