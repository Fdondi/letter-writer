/**
 * The job counts and each tab's loaded pages this browser tab last saw. The job pages show them at
 * once and refresh in the background, since the server waits on Firestore. Per tab; cleared on sign-out.
 * Entries: `counts` ({counts: {status: n}, in_progress}) and `page:<tab>` ({items, next}).
 */
const KEY = "letter-writer-opportunities";

function readAll() {
  try {
    const all = JSON.parse(sessionStorage.getItem(KEY) || "null");
    return all && typeof all === "object" && !Array.isArray(all) ? all : {};
  } catch {
    return {};
  }
}

function writeAll(all) {
  try {
    sessionStorage.setItem(KEY, JSON.stringify(all));
  } catch {
    /* private mode or full: the pages wait for the server instead */
  }
}

export function readOpportunityCache(key) {
  return readAll()[key] ?? null;
}

export function writeOpportunityCache(key, value) {
  writeAll({ ...readAll(), [key]: value });
}

/** A saved letter finished this job: list it as done until the next refresh confirms it. */
export function markOpportunityDone(id) {
  if (!id) return;
  const all = readAll();
  let from = null;
  for (const [key, page] of Object.entries(all)) {
    if (!key.startsWith("page:") || !Array.isArray(page?.items)) continue;
    const job = page.items.find((o) => o.id === id);
    if (!job) continue;
    from = from || job.status;
    page.items = page.items.map((o) => (o.id === id ? { ...o, status: "done" } : o));
  }
  const counts = all.counts?.counts;
  if (counts && from && from !== "done") {
    counts[from] = Math.max(0, (counts[from] || 0) - 1);
    counts.done = (counts.done || 0) + 1;
  }
  writeAll(all);
}

export function clearOpportunityCache() {
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    /* nothing stored */
  }
}
