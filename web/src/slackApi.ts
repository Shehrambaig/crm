import { API_BASE, type SlackMessage } from "./api";

export type { SlackMessage };

export interface SlackChannel {
  id: string;
  name: string | null;
  is_member: boolean;
}

export interface SlackStatus {
  configured: boolean;
  connected: boolean;
  slack_user_id?: string;
  connected_at?: string | null;
}

/** URL the "Connect Slack" button navigates to (server redirects to Slack OAuth). */
export const slackConnectUrl = API_BASE + "/api/slack/oauth/start";

export async function fetchSlackStatus(): Promise<SlackStatus> {
  const r = await fetch(API_BASE + "/api/slack/status");
  if (!r.ok) return { configured: false, connected: false };
  return r.json();
}

export async function fetchSlackChannels(): Promise<SlackChannel[]> {
  const r = await fetch(API_BASE + "/api/slack/channels");
  if (!r.ok) return [];
  return (await r.json()).channels || [];
}

export async function fetchSlackMessages(
  channel?: string,
  opts: { limit?: number; q?: string; since?: string } = {},
): Promise<SlackMessage[]> {
  const p = new URLSearchParams({ limit: String(opts.limit ?? 60) });
  if (channel) p.set("channel", channel);
  if (opts.q) p.set("q", opts.q);
  if (opts.since) p.set("since", opts.since);
  const r = await fetch(API_BASE + "/api/slack/messages?" + p.toString());
  if (!r.ok) return [];
  return (await r.json()).messages || [];
}

export async function sendSlackMessage(
  channel: string,
  text: string,
  thread_ts?: string,
): Promise<{ ok: boolean; message?: SlackMessage; error?: string }> {
  const r = await fetch(API_BASE + "/api/slack/send", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ channel, text, thread_ts }),
  });
  if (r.ok) return r.json();
  const detail = (await r.json().catch(() => null))?.detail;
  return { ok: false, error: detail || `send ${r.status}` };
}

export async function disconnectSlack(): Promise<void> {
  await fetch(API_BASE + "/api/slack/oauth/disconnect", { method: "POST" });
}
