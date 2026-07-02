import { useState } from "react";
import type { Lead, Strategy } from "./api";
import type { Disposition } from "./lib";
import { CoachStack, type CoachCardData } from "./coach";
import { LiveCoachPanel } from "./coachPanel";
import { PlaylistView } from "./playlist";

/* DEV-ONLY visual harness (`?coachui` / `?coachui=stack`) so the live-call coach
 * surfaces can be screenshotted without a live Twilio call. Gated to dev builds
 * in App.tsx — never reachable in production. */

const DEMO_LEAD = {
  podio_item_id: 11874,
  app_item_id: 11874,
  full_name: "Derrek Shipley",
  phones: ["+1 (602) 503-3011"],
  lead_temperature: "HOT",
  lead_status: "Interested — Set Offer",
  lead_source: "Google Adwords",
  market_state: "Indiana",
  property_address: { formatted: "Angola, IN", city: "Angola", state: "IN" },
  assigned_to: { title: "Oscar Martinez" },
  attempt_count: 6,
  bucket: "past_due",
} as unknown as Lead;

const DEMO_CARDS: CoachCardData[] = [
  { id: 2, trigger: "objection", read: "Anchored on a higher number", stage: "Solution Awareness",
    say: "What's making you feel it's worth that, even with the repairs it'd need?",
    tone: "concerned-skeptical", why: "Reframe price as condition", section: "§8.2", talkRatio: 53 },
  { id: 1, trigger: "motivation", read: "Vacant rental, wants it gone fast", stage: "Problem Awareness",
    say: "What's changed lately that's making you want to be done with this place?",
    tone: "curious", why: "Uncover the real driver", section: "§5.3", talkRatio: 34 },
];

export function CoachPreview({ which }: { which: "panel" | "stack" }) {
  if (which === "panel") {
    return <LiveCoachPanel lead={DEMO_LEAD} callSecs={31} live onClose={() => {}} />;
  }
  return (
    <div className="h-full bg-gray-50">
      <CoachStack cards={DEMO_CARDS} onOpenFullCoach={() => {}} />
    </div>
  );
}

/* ---------------- Playlist preview ---------------- */
const DEMO_STRATEGY = {
  id: 1, name: "Past Due — Warm", max_attempts: 3, delay_min_sec: 30, delay_max_sec: 90,
  sms_enabled: true, sms_template_id: 1, sms_template_title: "No-answer follow-up", is_default: true,
  sms_before_call: false, sms_before_delay_sec: 0, vm_recording_id: 1,
} as Strategy;

const mkLead = (id: number, name: string, phone: string, city: string, state: string, temp: string, status: string, blocked?: "dnc" | "hours"): Lead =>
  ({
    podio_item_id: id, app_item_id: id, full_name: name, phones: [phone],
    lead_temperature: temp, lead_status: status, lead_source: "Cold Calling", market_state: state,
    property_address: { formatted: `${city}, ${state}`, city, state },
    assigned_to: { title: "Oscar Martinez" }, seller_asking: temp === "HOT" ? 240000 : 185000,
    mao: temp === "HOT" ? 176000 : 128000, latest_conv_notes: "Out-of-state landlord; vacancy is bleeding money each month.",
    bucket: "past_due",
    compliance: blocked
      ? { callable: false, suppressed: blocked === "dnc", reasons: [blocked === "dnc" ? "On DNC list" : "After-hours in AZ"] }
      : { callable: true, reasons: [] },
  } as unknown as Lead);

const DEMO_LEADS: Lead[] = [
  mkLead(1, "Derrek Shipley", "+1 (602) 503-3011", "Angola", "IN", "WARM", "Interested — Set Offer"),
  mkLead(2, "Tracy Poynter", "+1 (470) 419-9934", "Loganville", "GA", "HOT", "Hot — Make Offer"),
  mkLead(3, "Maria Gonzalez", "+1 (214) 660-1188", "Dallas", "TX", "WARM", "Interested — Follow Up"),
  mkLead(4, "James Carter", "+1 (843) 220-7741", "Charlotte", "NC", "COLD", "Attempting"),
  mkLead(5, "Wade Foster", "+1 (480) 559-2210", "Tucson", "AZ", "WARM", "Attempting", "hours"),
  mkLead(6, "Tara Whitfield", "+1 (305) 771-0420", "Tampa", "FL", "HOT", "Interested — Follow Up"),
];

export function PlaylistPreview({ run }: { run: boolean }) {
  const [worked, setWorked] = useState<Record<number, Disposition>>({});
  return (
    <div className="flex h-full flex-col bg-gray-50">
      <PlaylistView
        strategies={[DEMO_STRATEGY]}
        pickStrategyId={1}
        onPickStrategy={() => {}}
        leads={DEMO_LEADS}
        worked={worked}
        onDispose={(id, d) => setWorked((w) => ({ ...w, [id]: d }))}
        onBackToDesk={() => {}}
        onRunChange={() => {}}
        startInRun={run}
        onOpenFullCoach={() => {}}
      />
    </div>
  );
}
