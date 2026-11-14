/**
 * The last job list this tab loaded. The job pages show it at once and refresh it in the
 * background, since the server's list waits on Firestore. Per tab; cleared on sign-out.
 */
const KEY = "letter-writer-opportunities";

export function readOpportunityCache() {
  try {
    const items = JSON.parse(sessionStorage.getItem(KEY) || "null");
    return Array.isArray(items) ? items : null;
  } catch {
    return null;
  }
}

export function writeOpportunityCache(items) {
  try {
    sessionStorage.setItem(KEY, JSON.stringify(items));
  } catch {
    /* private mode or full: the pages wait for the server instead */
  }
}

/** A saved letter finished this job: list it as done until the next refresh confirms it. */
export function markOpportunityDone(id) {
  const items = readOpportunityCache();
  if (items && id) writeOpportunityCache(items.map((o) => (o.id === id ? { ...o, status: "done" } : o)));
}

export function clearOpportunityCache() {
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    /* nothing stored */
  }
}
