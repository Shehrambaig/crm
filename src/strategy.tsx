import { useEffect, useState } from "react";
import {
  fetchStrategies,
  fetchTemplates,
  createStrategy,
  updateStrategy,
  deleteStrategy,
  fetchVmRecordings,
  uploadVmRecording,
  deleteVmRecording,
  type Strategy,
  type StrategyInput,
  type SmsTemplate,
  type VmRecording,
} from "./api";
import { VmRecordings } from "./components";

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
};

/** "Set Strategy" — manage the named auto-dial rule sets the desk runner uses. */
export function StrategyManager() {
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
    if (!confirm(`Delete strategy "${s.name}"?`)) return;
    await deleteStrategy(s.id);
    refresh();
  };

  return (
    <div className="min-h-0 flex-1 overflow-auto">
      <div className="mx-auto w-full max-w-3xl px-6 py-6">
        <div className="mb-5 flex items-center gap-3">
          <div>
            <h1 className="text-base font-semibold text-gray-900">Calling strategies</h1>
            <p className="text-xs text-gray-500">
              Define how the auto-dialer calls a lead — attempts, retry delay, and the text it
              sends if nobody picks up.
            </p>
          </div>
          <button
            onClick={() => setEditing({ ...BLANK })}
            className="ml-auto rounded-lg bg-blue-600 px-3.5 py-2 text-sm font-medium text-white shadow-sm hover:bg-blue-700"
          >
            + New strategy
          </button>
        </div>

        {err && <p className="mb-3 rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-600">{err}</p>}

        {loading ? (
          <p className="text-sm text-gray-400">Loading…</p>
        ) : strategies.length === 0 && !editing ? (
          <div className="rounded-xl border border-dashed border-gray-300 bg-white p-8 text-center">
            <p className="text-sm font-medium text-gray-700">No strategies yet</p>
            <p className="mt-1 text-xs text-gray-500">
              Create one to power the desk's auto-dialer (e.g. "Aggressive — 4 calls then text").
            </p>
          </div>
        ) : (
          <div className="space-y-2.5">
            {strategies.map((s) => (
              <div
                key={s.id}
                className="flex items-center gap-3 rounded-xl border border-gray-200 bg-white px-4 py-3"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="truncate text-sm font-semibold text-gray-900">{s.name}</span>
                    {s.is_default && (
                      <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
                        default
                      </span>
                    )}
                  </div>
                  <div className="mt-0.5 text-[11px] text-gray-500">
                    {s.max_attempts}× call · retry {s.delay_min_sec}–{s.delay_max_sec}s ·{" "}
                    {s.sms_enabled && s.sms_template_id
                      ? `texts "${s.sms_template_title || `#${s.sms_template_id}`}" on no-answer`
                      : "no SMS fallback"}
                  </div>
                </div>
                <button
                  onClick={() => setEditing({ ...s })}
                  className="ml-auto rounded-md border border-gray-300 bg-white px-2.5 py-1 text-[11px] font-medium text-gray-600 hover:bg-gray-50"
                >
                  Edit
                </button>
                <button
                  onClick={() => remove(s)}
                  className="rounded-md border border-rose-200 bg-white px-2.5 py-1 text-[11px] font-medium text-rose-600 hover:bg-rose-50"
                >
                  Delete
                </button>
              </div>
            ))}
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

        <div className="mt-6">
          <VmRecordings recordings={vms} onUpload={onVmUpload} onDelete={onVmDelete} />
        </div>
      </div>
    </div>
  );
}

function NumberField(props: {
  label: string;
  value: number;
  min?: number;
  max?: number;
  step?: number;
  onChange: (n: number) => void;
}) {
  return (
    <label className="flex flex-col gap-1">
      <span className="text-[11px] font-medium text-gray-600">{props.label}</span>
      <input
        type="number"
        value={props.value}
        min={props.min}
        max={props.max}
        step={props.step ?? 1}
        onChange={(e) => props.onChange(Number(e.target.value))}
        className="w-full rounded-lg border border-gray-200 px-3 py-2 text-sm text-gray-800 focus:border-blue-400 focus:outline-none"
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
  return (
    <div className="mt-4 rounded-xl border border-blue-200 bg-blue-50/40 p-5">
      <h2 className="mb-4 text-sm font-semibold text-gray-900">
        {v.id ? "Edit strategy" : "New strategy"}
      </h2>
      <div className="space-y-4">
        <label className="flex flex-col gap-1">
          <span className="text-[11px] font-medium text-gray-600">Name</span>
          <input
            value={v.name}
            autoFocus
            placeholder="e.g. Aggressive follow-up"
            onChange={(e) => set({ name: e.target.value })}
            className="w-full rounded-lg border border-gray-200 px-3 py-2 text-sm text-gray-800 focus:border-blue-400 focus:outline-none"
          />
        </label>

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

        <div className="space-y-3 rounded-lg border border-gray-200 bg-white p-3">
          <div className="text-xs font-semibold text-gray-700">Texting</div>
          <label className="flex flex-col gap-1">
            <span className="text-[11px] font-medium text-gray-600">SMS template</span>
            <select
              value={v.sms_template_id ?? ""}
              onChange={(e) => set({ sms_template_id: e.target.value ? Number(e.target.value) : null })}
              className="w-full rounded-lg border border-gray-200 px-3 py-2 text-sm text-gray-800 focus:border-blue-400 focus:outline-none"
            >
              <option value="">— pick a smrtPhone template —</option>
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
              className="w-16 rounded-lg border border-gray-200 px-2 py-1 text-sm text-gray-800 focus:border-blue-400 focus:outline-none disabled:bg-gray-50"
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
        </div>

        <div className="rounded-lg border border-gray-200 bg-white p-3">
          <label className="flex flex-col gap-1">
            <span className="text-xs font-semibold text-gray-700">
              Drop a voicemail when the call reaches voicemail
            </span>
            <select
              value={v.vm_recording_id ?? ""}
              onChange={(e) => set({ vm_recording_id: e.target.value ? Number(e.target.value) : null })}
              className="mt-1 w-full rounded-lg border border-gray-200 px-3 py-2 text-sm text-gray-800 focus:border-blue-400 focus:outline-none"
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

        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={v.is_default}
            onChange={(e) => set({ is_default: e.target.checked })}
            className="h-4 w-4 rounded border-gray-300"
          />
          <span className="text-xs font-medium text-gray-700">Make this the default strategy</span>
        </label>

        <div className="flex gap-2 pt-1">
          <button
            onClick={props.onCancel}
            className="flex-1 rounded-lg border border-gray-300 bg-white py-2 text-sm font-medium text-gray-600 hover:bg-gray-50"
          >
            Cancel
          </button>
          <button
            onClick={props.onSave}
            disabled={!v.name.trim()}
            className="flex-1 rounded-lg bg-blue-600 py-2 text-sm font-semibold text-white hover:bg-blue-700 disabled:bg-gray-300"
          >
            {v.id ? "Save changes" : "Create strategy"}
          </button>
        </div>
      </div>
    </div>
  );
}
