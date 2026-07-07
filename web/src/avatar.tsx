import { useState } from "react";
import { API_BASE } from "./api";

/* ============================================================================
 * AgentAvatar — a teammate's face everywhere the CRM shows people.
 * Renders the deterministic pastel monogram immediately (same tints the app
 * has used all along), then lays the real profile photo over it once it loads
 * (GET /api/team/avatar/{email} — Podio photos cached in the CRM's own DB).
 * 404/failure just leaves the monogram; failures are remembered per session
 * so we never hammer the endpoint for photo-less teammates.
 * ========================================================================== */

const TINTS = [
  "bg-violet-100 text-violet-700",
  "bg-sky-100 text-sky-700",
  "bg-amber-100 text-amber-700",
  "bg-rose-100 text-rose-700",
  "bg-emerald-100 text-emerald-700",
  "bg-indigo-100 text-indigo-700",
] as const;
const tintFor = (s: string) => TINTS[[...s].reduce((a, c) => a + c.charCodeAt(0), 0) % TINTS.length];
const monogram = (name: string) => {
  const w = name.trim().split(/\s+/).filter(Boolean);
  return ((w[0]?.[0] ?? "") + (w[1]?.[0] ?? "")).toUpperCase() || "?";
};

const noPhoto = new Set<string>(); // emails that 404'd this session

export function AgentAvatar({
  email,
  name,
  size = 40,
  textClass = "text-[13px]",
  className = "",
}: {
  email?: string | null;
  name: string;
  size?: number;
  /** Monogram type size — scale with `size`. */
  textClass?: string;
  className?: string;
}) {
  const key = (email || "").toLowerCase();
  const [failed, setFailed] = useState(() => !key || noPhoto.has(key));
  return (
    <span
      className={`relative grid shrink-0 place-items-center overflow-hidden rounded-full font-bold ${tintFor(name)} ${textClass} ${className}`}
      style={{ width: size, height: size }}
    >
      {monogram(name)}
      {!failed && (
        <img
          src={`${API_BASE}/api/team/avatar/${encodeURIComponent(key)}?v=1`}
          alt=""
          loading="lazy"
          className="absolute inset-0 h-full w-full object-cover"
          onError={() => {
            noPhoto.add(key);
            setFailed(true);
          }}
        />
      )}
    </span>
  );
}
