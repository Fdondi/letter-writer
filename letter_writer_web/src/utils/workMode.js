/**
 * The two routes of the app: writing a new letter ("live", /write) and the desktop pipeline's
 * jobs ("batch", /jobs). The server keeps each route's work in its own session slot
 * (letter_writer_server/core/work_slots.py); switching parks the current one.
 *
 * A switch reloads the page into the target route so every piece of client state starts pristine,
 * then the reload rehydration (useSessionRehydration) restores the target slot's work.
 */
import { fetchWithHeartbeat } from "./apiHelpers";

export const LIVE = "live";
export const BATCH = "batch";

export const LIVE_HOME = "/write";
export const BATCH_HOME = "/jobs";

const SWITCH_KEY = "letter-writer-mode-switch";

let leavingForSwitch = false;

export function modeOfSlot(slot) {
  return String(slot || "").split(":")[0] === BATCH ? BATCH : LIVE;
}

/** The job id of a batch slot (`batch:<id>`), else null. */
export function opportunityOfSlot(slot) {
  const [mode, id] = String(slot || "").split(":");
  return mode === BATCH && id ? id : null;
}

/** Where "back" from a letter goes: the intake of a new letter, or the job list. */
export function intakePathFor(slot) {
  return modeOfSlot(slot) === BATCH ? `${BATCH_HOME}/ready` : LIVE_HOME;
}

/** True while the page is reloading for a mode switch (the unsaved-work prompt must stay quiet). */
export function isLeavingForSwitch() {
  return leavingForSwitch;
}

/**
 * Reload into `path`. `info` reaches the rehydration after the reload:
 * `{ openLetter, forceAssembly, notice }`.
 */
export function reloadInto(path, info = {}) {
  try {
    sessionStorage.setItem(SWITCH_KEY, JSON.stringify(info || {}));
  } catch {
    /* private mode: the target still loads, just without restoring */
  }
  leavingForSwitch = true;
  window.location.assign(path);
}

/** The info of a switch that just reloaded the page (read once), else null. */
export function consumeModeSwitch() {
  try {
    const raw = sessionStorage.getItem(SWITCH_KEY);
    if (raw == null) return null;
    sessionStorage.removeItem(SWITCH_KEY);
    return JSON.parse(raw) || {};
  } catch {
    return null;
  }
}

export async function fetchWorkMode() {
  const res = await fetch("/api/phases/mode/", { credentials: "include" });
  if (!res.ok) throw new Error(`Could not read the current mode (${res.status})`);
  return res.json();
}

export async function postWorkMode(mode) {
  const result = await fetchWithHeartbeat("/api/phases/mode/", {
    method: "POST",
    body: JSON.stringify({ mode }),
  });
  return result?.data || result;
}

/** Opens a pipeline job's letter in its own slot; `reload` refetches the desktop's drafts. */
export async function openOpportunityLetter(opportunityId, { reload = false } = {}) {
  const result = await fetchWithHeartbeat(`/api/opportunities/${opportunityId}/open/`, {
    method: "POST",
    body: JSON.stringify({ reload }),
  });
  return result?.data || result;
}
