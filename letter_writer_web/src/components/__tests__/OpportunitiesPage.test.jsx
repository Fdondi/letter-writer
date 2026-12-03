import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import OpportunitiesPage, { errorReason, READY_SECTIONS, tabForStatus } from "../OpportunitiesPage";
import { fetchWithHeartbeat } from "../../utils/apiHelpers";
import { markOpportunityDone } from "../../utils/opportunityCache";

jest.mock("../../utils/apiHelpers", () => ({
  fetchWithHeartbeat: jest.fn(),
}));

// One job per tab, as the backend lists them (no capture text in lists).
const JOBS = [
  { id: "p1", status: "proposed", title: "Proposed Engineer", company: "Alpha AG", location: "Zug", source: "jobs.ch", url: "https://www.jobs.ch/x", has_capture: true },
  { id: "a1", status: "approved", title: "Waiting Engineer", company: "Beta AG", url: "https://www.linkedin.com/jobs/view/1" },
  { id: "c1", status: "captured", title: "Queued Engineer", company: "Gamma AG" },
  {
    id: "f1",
    status: "failed",
    title: "Failed Engineer",
    company: "Delta AG",
    vendors_failed: { openai: "boom" },
  },
  {
    id: "r1",
    status: "ready",
    title: "Ready Engineer",
    company: "Epsilon AG",
    vendors_done: ["claude_code", "openai"],
    vendors_failed: { gemini: "limit" },
    input_needed_count: 2,
    input_needed: [
      { id: "q1", vendor: "openai", category: "accuracy", observation: "The migration result is missing.", user_instructions: "Say what the migration achieved, or skip.", quote: "I led the migration." },
      { id: "q2", vendor: "claude_code", category: "goal_fit", observation: "The goal is vague.", user_instructions: "", quote: "I want to grow." },
    ],
    fit_summary: { matched: ["C++", "CUDA"], gaps: ["Rust"] },
  },
  { id: "s1", status: "skipped", title: "Skipped Engineer", skip_reason: "Location" },
  {
    id: "rt1",
    status: "rated",
    title: "Rated Engineer",
    company: "Eta AG",
    fit_score: 3.5,
    fit_summary: { matched: ["C++"], gaps: ["Rust"] },
  },
  {
    id: "rt2",
    status: "rated",
    title: "Overridden Engineer",
    company: "Iota AG",
    fit_score: 2.5,
    fit_score_user: 4.5,
  },
  {
    id: "ar1",
    status: "archived",
    title: "Archived Engineer",
    company: "Theta AG",
    fit_score: 2.5,
    archive_reason: "Not drafted within 3 days.",
    archived_at: "2026-10-20T10:00:00+00:00",
    vendors_failed: { mistral: "RuntimeError: Draft letter generation failed after 2 attempts: [ThinkChunk(thinking=[TextChunk(text='The user wants')])]" },
  },
  {
    id: "ap1",
    status: "applied",
    title: "Applied Engineer",
    company: "Zeta AG",
    document_id: "doc-1",
    outcome: { stage: "interview", interviews: 2, result: "rejected", positive_feedback: true, feedback_quotes: ["Strong letter."] },
  },
];

/** What the backend answers for `jobs`: `/counts/`, or one page of `?status=…&limit=…&after=…`. */
function serve(jobs, url) {
  const u = new URL(url, "http://test");
  if (u.pathname.endsWith("/counts/")) {
    const counts = {};
    for (const j of jobs) counts[j.status] = (counts[j.status] || 0) + 1;
    return { counts, in_progress: jobs.filter((j) => j.in_progress) };
  }
  const statuses = (u.searchParams.get("status") || "").split(",").filter(Boolean);
  const matching = statuses.length ? jobs.filter((j) => statuses.includes(j.status)) : jobs;
  const limit = Number(u.searchParams.get("limit") || matching.length);
  const after = u.searchParams.get("after");
  const start = after ? matching.findIndex((j) => j.id === after) + 1 : 0;
  const page = matching.slice(start, start + limit);
  return { opportunities: page, next: start + limit < matching.length ? page[page.length - 1].id : null };
}

function mockList(jobs = JOBS) {
  global.fetch = jest.fn((url) => Promise.resolve({ ok: true, json: () => Promise.resolve(serve(jobs, url)) }));
}

let clipboardWrite;

beforeEach(() => {
  sessionStorage.clear();
  mockList();
  fetchWithHeartbeat.mockReset();
  fetchWithHeartbeat.mockResolvedValue({ data: { status: "ok", message: "Done." } });
  // jsdom ships its own navigator.clipboard; replace its writeText with a mock we can assert on.
  clipboardWrite = jest.fn(() => Promise.resolve());
  navigator.clipboard.writeText = clipboardWrite;
});

test("tabs count jobs by status and open on the first tab with work", async () => {
  render(<OpportunitiesPage />);
  expect(await screen.findByText("Proposed Engineer")).toBeInTheDocument();
  // The legacy "approved" job (no text yet) is reviewed with the proposals: there is no "Needs text" step.
  expect(screen.getByRole("tab", { name: "Proposed (2)" })).toHaveAttribute("aria-selected", "true");
  expect(screen.queryByRole("tab", { name: /Needs text/ })).not.toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Drafting (2)" })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Ready (1)" })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Rated (2)" })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Applied (1)" })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Skipped (1)" })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Archived (1)" })).toBeInTheDocument();
  expect(screen.queryByText("Ready Engineer")).not.toBeInTheDocument();
});

test("vendor errors across jobs show as one banner with a counter at the top, not per error", async () => {
  const user = userEvent.setup();
  mockList([...JOBS, { id: "f2", status: "captured", title: "Requeued Engineer", vendors_failed: { gemini: "limit" } }]);
  render(<OpportunitiesPage stage="drafting" />);
  // f1 has one failed vendor, f2 another: still a single banner with the total count.
  const banners = await screen.findAllByTestId("vendor-error-banner");
  expect(banners).toHaveLength(1);
  expect(banners[0]).toHaveTextContent("2 vendor errors across 2 jobs");
  await user.click(screen.getByRole("button", { name: "Dismiss vendor error summary" }));
  expect(screen.queryByTestId("vendor-error-banner")).not.toBeInTheDocument();
});

test("errorReason keeps the reason and drops the exception class and dumps", () => {
  expect(errorReason(JOBS.find((j) => j.id === "ar1").vendors_failed.mistral)).toBe("Draft letter generation failed after 2 attempts");
  expect(errorReason("FileNotFoundError: [WinError 206] The filename or extension is too long")).toBe(
    "[WinError 206] The filename or extension is too long",
  );
  expect(errorReason("RuntimeError: Gemini generate_content failed: 404 NOT_FOUND. {'error': {'code': 404}}")).toBe(
    "Gemini generate_content failed: 404 NOT_FOUND.",
  );
  expect(errorReason("CursorError: cursor-agent exited with 1: ⚠ Workspace Trust Required\n\n  Cursor Agent can execute code")).toBe(
    "cursor-agent exited with 1: ⚠ Workspace Trust Required",
  );
  expect(errorReason("boom")).toBe("boom");
});

test("a settled job still shows its vendor error: the reason first, the whole error in a popup", async () => {
  const user = userEvent.setup();
  render(<OpportunitiesPage />);
  await screen.findByText("Proposed Engineer");
  await user.click(screen.getByRole("tab", { name: /Archived/ }));
  const card = await screen.findByTestId("opportunity-ar1");
  // Settled: its error stays on the card, out of the banner.
  expect(screen.queryByTestId("vendor-error-banner")).not.toBeInTheDocument();
  expect(within(card).getByText("mistral failed")).toBeInTheDocument();
  expect(within(card).getByText("Draft letter generation failed after 2 attempts")).toBeInTheDocument();
  expect(within(card).queryByText(/ThinkChunk/)).not.toBeInTheDocument();
  await user.click(within(card).getByRole("button", { name: "Details" }));
  expect(screen.getByRole("dialog", { name: "mistral failed" })).toHaveTextContent("ThinkChunk(thinking=");
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test("clicking a vendor error copies the full error; the Details popup copies it too", async () => {
  const user = userEvent.setup();
  render(<OpportunitiesPage />);
  await screen.findByText("Proposed Engineer");
  await user.click(screen.getByRole("tab", { name: /Archived/ }));
  const card = await screen.findByTestId("opportunity-ar1");
  const full = JOBS.find((j) => j.id === "ar1").vendors_failed.mistral;

  // The short reason on the card copies the whole error on click.
  await user.click(within(card).getByRole("button", { name: "Draft letter generation failed after 2 attempts" }));
  expect(clipboardWrite).toHaveBeenCalledWith(full);
  expect(within(card).getByText("copied")).toBeInTheDocument();

  // The popup's Copy button (and its text) copies it as well.
  await user.click(within(card).getByRole("button", { name: "Details" }));
  const dialog = screen.getByRole("dialog", { name: "mistral failed" });
  await user.click(within(dialog).getByRole("button", { name: "Copy" }));
  expect(clipboardWrite).toHaveBeenCalledTimes(2);
  expect(clipboardWrite).toHaveBeenLastCalledWith(full);
  expect(within(dialog).getByRole("button", { name: "Copied!" })).toBeInTheDocument();
  await user.keyboard("{Escape}");
});

test("the questions chip expands to list the open questions the drafts ask", async () => {
  const user = userEvent.setup();
  render(<OpportunitiesPage />);
  await screen.findByText("Proposed Engineer");
  await user.click(screen.getByRole("tab", { name: /Ready/ }));
  const card = await screen.findByTestId("opportunity-r1");
  const chip = within(card).getByRole("button", { name: /2 questions for you/ });
  expect(within(card).queryByText("Say what the migration achieved, or skip.")).not.toBeInTheDocument();

  await user.click(chip);
  expect(within(card).getByText("Say what the migration achieved, or skip.")).toBeInTheDocument();
  expect(within(card).getByText("The migration result is missing.")).toBeInTheDocument();
  expect(within(card).getByText(/I led the migration\./)).toBeInTheDocument();
  expect(within(card).getByText("openai · accuracy")).toBeInTheDocument();
  // An item without a question falls back to its observation.
  expect(within(card).getByText("The goal is vague.")).toBeInTheDocument();

  await user.click(chip);
  expect(within(card).queryByText("Say what the migration achieved, or skip.")).not.toBeInTheDocument();
});

test("no vendor errors, no banner", async () => {
  mockList(JOBS.filter((j) => !j.vendors_failed));
  render(<OpportunitiesPage />);
  expect(await screen.findByText("Proposed Engineer")).toBeInTheDocument();
  expect(screen.queryByTestId("vendor-error-banner")).not.toBeInTheDocument();
});

test("each tab renders its jobs and actions", async () => {
  const user = userEvent.setup();
  render(<OpportunitiesPage />);
  await screen.findByText("Proposed Engineer");

  const proposed = screen.getByTestId("opportunity-p1");
  expect(within(proposed).getByText("Alpha AG · Zug · jobs.ch")).toBeInTheDocument();
  expect(within(proposed).getByRole("link", { name: "Proposed Engineer" })).toHaveAttribute("rel", "noopener noreferrer");
  expect(within(proposed).getByRole("button", { name: "Approve" })).toBeInTheDocument();

  const textless = screen.getByTestId("opportunity-a1");
  expect(within(textless).getByRole("button", { name: "Paste text" })).toBeInTheDocument();
  expect(within(textless).queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  expect(within(textless).getByText(/open the posting in Firefox/)).toBeInTheDocument();

  await user.click(screen.getByRole("tab", { name: /Drafting/ }));
  expect(await screen.findByText("queued for the next desktop run")).toBeInTheDocument();
  const failed = screen.getByTestId("opportunity-f1");
  expect(within(failed).getByText("openai failed")).toBeInTheDocument();
  expect(within(failed).getByRole("button", { name: "Retry" })).toBeInTheDocument();

  await user.click(screen.getByRole("tab", { name: /Ready/ }));
  const ready = await screen.findByTestId("opportunity-r1");
  expect(within(ready).getByText("Anthropic [Code]")).toBeInTheDocument();
  expect(within(ready).getByText("gemini failed")).toBeInTheDocument();
  expect(within(ready).getByText("2 questions for you")).toBeInTheDocument();
  expect(within(ready).getByText("gap: Rust")).toBeInTheDocument();
  expect(within(ready).getByRole("button", { name: "Craft letter" })).toBeInTheDocument();

  await user.click(screen.getByRole("tab", { name: /Skipped/ }));
  expect(await screen.findByText("Skipped: Location")).toBeInTheDocument();

  await user.click(screen.getByRole("tab", { name: /Applied/ }));
  const applied = await screen.findByTestId("opportunity-ap1");
  expect(within(applied).getByText("interview ×2")).toBeInTheDocument();
  expect(within(applied).getByText("rejected")).toBeInTheDocument();
  expect(within(applied).getByText("praised").parentElement).toHaveAttribute("title", "Strong letter.");
  expect(within(applied).getByText("letter from this app")).toBeInTheDocument();
});

test("approve, skip with a reason, and paste text call the API and reload", async () => {
  const user = userEvent.setup();
  render(<OpportunitiesPage />);
  await screen.findByText("Proposed Engineer");
  await user.click(screen.getByRole("button", { name: "Approve" }));
  expect(fetchWithHeartbeat).toHaveBeenCalledWith("/api/opportunities/p1/approve/", { method: "POST", body: "{}" });

  await user.click(within(screen.getByTestId("opportunity-p1")).getByRole("button", { name: "Skip" }));
  await user.click(screen.getByRole("button", { name: "Salary" }));
  expect(fetchWithHeartbeat).toHaveBeenCalledWith("/api/opportunities/p1/skip/", { method: "POST", body: JSON.stringify({ reason: "Salary" }) });

  await user.click(within(screen.getByTestId("opportunity-a1")).getByRole("button", { name: "Paste text" }));
  await user.type(screen.getByLabelText("Posting text"), "Full posting");
  await user.click(screen.getByRole("button", { name: "Send to the desktop" }));
  expect(fetchWithHeartbeat).toHaveBeenCalledWith("/api/opportunities/a1/capture/", { method: "POST", body: JSON.stringify({ text: "Full posting" }) });
  await waitFor(() => expect(global.fetch.mock.calls.length).toBeGreaterThanOrEqual(4));
});

test("detail reasons (\"Not my field\", \"Location\") ask for the detail and store it with the reason", async () => {
  const user = userEvent.setup();
  render(<OpportunitiesPage />);
  await screen.findByText("Proposed Engineer");
  let card = screen.getByTestId("opportunity-p1");
  await user.click(within(card).getByRole("button", { name: "Skip" }));
  await user.click(within(card).getByRole("button", { name: "Not my field" }));
  await user.type(within(card).getByLabelText("Which field does it lean towards?"), "data science");
  await user.click(within(card).getByRole("button", { name: "Confirm skip" }));
  expect(fetchWithHeartbeat).toHaveBeenCalledWith("/api/opportunities/p1/skip/", {
    method: "POST",
    body: JSON.stringify({ reason: "Not my field — data science" }),
  });

  // Left empty, the reason stays the bare "Not my field".
  card = screen.getByTestId("opportunity-p1");
  await user.click(within(card).getByRole("button", { name: "Skip" }));
  await user.click(within(card).getByRole("button", { name: "Not my field" }));
  await user.click(within(card).getByRole("button", { name: "Confirm skip" }));
  expect(fetchWithHeartbeat).toHaveBeenCalledWith("/api/opportunities/p1/skip/", {
    method: "POST",
    body: JSON.stringify({ reason: "Not my field" }),
  });

  // "Location" asks which location we've seen too much of.
  card = screen.getByTestId("opportunity-p1");
  await user.click(within(card).getByRole("button", { name: "Skip" }));
  await user.click(within(card).getByRole("button", { name: "Location" }));
  await user.type(within(card).getByLabelText("Which location have we seen too much of?"), "Zug");
  await user.click(within(card).getByRole("button", { name: "Confirm skip" }));
  expect(fetchWithHeartbeat).toHaveBeenCalledWith("/api/opportunities/p1/skip/", {
    method: "POST",
    body: JSON.stringify({ reason: "Location — Zug" }),
  });
});

test("approving with an incipit and outline sends both", async () => {
  const user = userEvent.setup();
  render(<OpportunitiesPage />);
  await screen.findByText("Proposed Engineer");
  const texted = screen.getByTestId("opportunity-p1");
  await user.click(within(texted).getByRole("button", { name: "Incipit / outline…" }));
  await user.type(within(texted).getByLabelText("Incipit"), "Dear team,");
  await user.type(within(texted).getByLabelText("Outline"), "Stack first");
  await user.click(within(texted).getByRole("button", { name: "Approve with guidance" }));
  expect(fetchWithHeartbeat).toHaveBeenCalledWith("/api/opportunities/p1/approve/", {
    method: "POST",
    body: JSON.stringify({ incipit: "Dear team,", outline: "Stack first" }),
  });
});

test("no letter needed approves without queuing: marks the job done", async () => {
  const user = userEvent.setup();
  render(<OpportunitiesPage />);
  await screen.findByText("Proposed Engineer");
  await user.click(within(screen.getByTestId("opportunity-p1")).getByRole("button", { name: "No letter needed" }));
  expect(fetchWithHeartbeat).toHaveBeenCalledWith("/api/opportunities/p1/done/", { method: "POST", body: JSON.stringify({ no_letter: true }) });
});

test("a proposal that came with its posting text says approving queues it", async () => {
  mockList([
    { id: "p2", status: "proposed", title: "Texted Engineer", has_capture: true },
    { id: "p3", status: "proposed", title: "Bare Engineer", has_capture: false },
  ]);
  fetchWithHeartbeat.mockResolvedValue({ data: { status: "ok", message: "Approved. The posting text is already here." } });
  const user = userEvent.setup();
  render(<OpportunitiesPage />);
  const texted = await screen.findByTestId("opportunity-p2");
  expect(within(texted).getByText(/Posting text included/)).toBeInTheDocument();
  expect(within(screen.getByTestId("opportunity-p3")).queryByText(/Posting text included/)).not.toBeInTheDocument();
  await user.click(within(texted).getByRole("button", { name: "Approve" }));
  expect(await screen.findByText("Approved. The posting text is already here.")).toBeInTheDocument();
});

test("crafting the letter of a ready job hands its session to the caller", async () => {
  const user = userEvent.setup();
  const onOpened = jest.fn();
  fetchWithHeartbeat.mockResolvedValue({ data: { session_state: { vendors: { openai: {} } }, session_id: "s1", opportunity: { id: "r1", title: "Ready Engineer" } } });
  render(<OpportunitiesPage stage="ready" onOpened={onOpened} highlightId="r1" />);
  await screen.findByText("Ready Engineer");
  await user.click(screen.getByRole("button", { name: "Craft letter" }));
  expect(fetchWithHeartbeat).toHaveBeenCalledWith("/api/opportunities/r1/open/", { method: "POST", body: JSON.stringify({ reload: false }) });
  expect(onOpened).toHaveBeenCalledWith({ vendors: { openai: {} } }, "s1", { id: "r1", title: "Ready Engineer" }, false);
  await waitFor(() => expect(screen.getByRole("button", { name: "Craft letter" })).not.toBeDisabled());
});

test("one stage: no tabs, its jobs only, and a way home", async () => {
  const user = userEvent.setup();
  const onHome = jest.fn();
  render(<OpportunitiesPage stage="rated" onHome={onHome} />);
  expect(await screen.findByText("Rated Engineer")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Rated (2)" })).toBeInTheDocument();
  expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
  expect(screen.queryByText("Ready Engineer")).not.toBeInTheDocument();
  // Adding a job by hand belongs to the stages that start a job, not to this one.
  expect(screen.queryByText("Add a job by hand")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "← Home" }));
  expect(onHome).toHaveBeenCalled();
});

test("a letter in progress is continued, or reloaded from the desktop after a confirmation", async () => {
  const user = userEvent.setup();
  const onOpened = jest.fn();
  mockList([{ id: "r2", status: "ready", title: "Half-done Engineer", in_progress: true }]);
  fetchWithHeartbeat.mockResolvedValue({ data: { session_state: {}, session_id: "s2", opportunity: { id: "r2" }, resumed: true } });
  const confirm = jest.spyOn(window, "confirm");
  render(<OpportunitiesPage stage="ready" onOpened={onOpened} />);
  await user.click(await screen.findByRole("button", { name: "Continue letter" }));
  expect(fetchWithHeartbeat).toHaveBeenLastCalledWith("/api/opportunities/r2/open/", { method: "POST", body: JSON.stringify({ reload: false }) });
  expect(onOpened).toHaveBeenLastCalledWith({}, "s2", { id: "r2" }, true);

  confirm.mockReturnValueOnce(false);
  await user.click(screen.getByRole("button", { name: "Reload drafts" }));
  expect(fetchWithHeartbeat).toHaveBeenCalledTimes(1);
  confirm.mockReturnValueOnce(true);
  await user.click(screen.getByRole("button", { name: "Reload drafts" }));
  expect(fetchWithHeartbeat).toHaveBeenLastCalledWith("/api/opportunities/r2/open/", { method: "POST", body: JSON.stringify({ reload: true }) });
  confirm.mockRestore();
});

test("a failed action shows the error and keeps the list", async () => {
  const user = userEvent.setup();
  fetchWithHeartbeat.mockRejectedValue(new Error("This job is now 'drafting'"));
  render(<OpportunitiesPage />);
  await screen.findByText("Proposed Engineer");
  await user.click(screen.getByRole("button", { name: "Approve" }));
  // The vendor-error banner is also an alert; find the action error among them.
  const alerts = await screen.findAllByRole("alert");
  expect(alerts.some((a) => a.textContent.includes("This job is now 'drafting'"))).toBe(true);
  expect(screen.getByText("Proposed Engineer")).toBeInTheDocument();
});

test("an empty or failing list renders instead of crashing", async () => {
  mockList([]);
  const { unmount } = render(<OpportunitiesPage />);
  expect(await screen.findByText("Nothing here.")).toBeInTheDocument();
  unmount();
  global.fetch = jest.fn(() => Promise.resolve({ ok: false, status: 503, text: () => Promise.resolve("Firestore unavailable") }));
  render(<OpportunitiesPage />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Firestore unavailable");
});

test("the tab's last list shows while a slow refresh runs, with a finished letter's job done", async () => {
  const { unmount } = render(<OpportunitiesPage stage="ready" />);
  await screen.findByText("Ready Engineer");
  unmount();
  markOpportunityDone("r1");

  const pending = [];
  global.fetch = jest.fn((url) => new Promise((resolve) => pending.push(() => resolve({ ok: true, json: () => Promise.resolve(serve(JOBS, url)) }))));
  render(<OpportunitiesPage stage="ready" />);
  // No wait for the server: the cached counts and page, with the saved letter's job moved to done.
  expect(screen.getByRole("heading", { level: 2, name: "Ready (0)" })).toBeInTheDocument();
  expect(screen.queryByText("Ready Engineer")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Refreshing…" })).toBeInTheDocument();

  pending.forEach((respond) => respond());
  expect(await screen.findByRole("heading", { level: 2, name: "Ready (1)" })).toBeInTheDocument();
  expect(screen.getByText("Ready Engineer")).toBeInTheDocument();
});

test("a tab shows its newest jobs a page at a time", async () => {
  const many = Array.from({ length: 12 }, (_, n) => ({ id: `q${n}`, status: "proposed", title: `Engineer ${n}` }));
  mockList(many);
  const user = userEvent.setup();
  render(<OpportunitiesPage stage="proposed" />);
  expect(await screen.findByText("Engineer 9")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Proposed (12)" })).toBeInTheDocument();
  expect(screen.queryByText("Engineer 10")).not.toBeInTheDocument();
  expect(global.fetch).toHaveBeenCalledWith("/api/opportunities/?status=proposed%2Capproved&limit=10", { credentials: "include" });

  await user.click(screen.getByRole("button", { name: "Show more" }));
  expect(await screen.findByText("Engineer 11")).toBeInTheDocument();
  expect(screen.getByText("Engineer 0")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Show more" })).not.toBeInTheDocument();
});

test("stage tabs are color-coded by category, and an empty action tab is dashed and faded", async () => {
  const { unmount } = render(<OpportunitiesPage />);
  await screen.findByText("Proposed Engineer");
  const cat = (name) => screen.getByRole("tab", { name }).dataset.category;
  expect(cat("Proposed (2)")).toBe("action");
  expect(cat("Ready (1)")).toBe("action");
  expect(cat("Rated (2)")).toBe("auto");
  expect(cat("Drafting (2)")).toBe("auto");
  expect(cat("Applied (1)")).toBe("parked");
  expect(cat("Skipped (1)")).toBe("parked");
  expect(cat("Archived (1)")).toBe("parked");
  // Action tabs with items and auto tabs get a solid border in their category color.
  expect(screen.getByRole("tab", { name: "Proposed (2)" }).style.borderStyle).toBe("solid");
  expect(screen.getByRole("tab", { name: "Rated (2)" }).style.borderStyle).toBe("solid");
  expect(screen.getByRole("tab", { name: "Proposed (2)" })).toHaveAttribute("title");
  unmount();

  // Only a rated job: the action tabs are empty and must read as "nothing to act on".
  mockList([{ id: "rt9", status: "rated", title: "Solo Engineer", fit_score: 4 }]);
  render(<OpportunitiesPage />);
  await screen.findByText("Solo Engineer");
  const emptyAction = screen.getByRole("tab", { name: "Proposed (0)" });
  expect(emptyAction.dataset.category).toBe("action");
  expect(emptyAction.style.borderStyle).toBe("dashed");
  expect(emptyAction.style.opacity).toBe("0.55");
  expect(screen.getByRole("tab", { name: "Ready (0)" }).style.borderStyle).toBe("dashed");
  const auto = screen.getByRole("tab", { name: "Rated (1)" });
  expect(auto.dataset.category).toBe("auto");
  expect(auto.style.borderStyle).toBe("solid");
});

test("the proposed tab lists rated >3 first (green), unrated in the middle, rated <3 last (orange)", async () => {
  mockList([
    { id: "u1", status: "proposed", title: "Unrated Engineer" },
    { id: "g1", status: "proposed", title: "Good Engineer", has_capture: true, fit_score: 4.5, fit_summary: { matched: ["C++"], gaps: [] } },
    { id: "b1", status: "proposed", title: "Bad Engineer", has_capture: true, fit_score: 2.0 },
    { id: "m1", status: "approved", title: "Mid Engineer", fit_score: 3.0 },
  ]);
  render(<OpportunitiesPage />);
  await screen.findByText("Unrated Engineer");
  const order = screen.getAllByTestId(/^opportunity-/).map((el) => el.dataset.testid);
  expect(order).toEqual(["opportunity-g1", "opportunity-u1", "opportunity-m1", "opportunity-b1"]);
  expect(screen.getByTestId("opportunity-g1").dataset.ratingTone).toBe("good");
  expect(screen.getByTestId("opportunity-b1").dataset.ratingTone).toBe("warn");
  expect(screen.getByTestId("opportunity-u1").dataset.ratingTone).toBe("");
  // Exactly 3 is neutral: in the middle, no highlight.
  expect(screen.getByTestId("opportunity-m1").dataset.ratingTone).toBe("");
  expect(within(screen.getByTestId("opportunity-g1")).getByTestId("fit-line-g1")).toHaveTextContent("4.5");
  expect(within(screen.getByTestId("opportunity-b1")).getByTestId("fit-line-b1")).toHaveTextContent("2.0");
  expect(screen.queryByTestId("fit-line-u1")).not.toBeInTheDocument();
});

test("tabForStatus", () => {
  expect(tabForStatus("failed")).toBe("drafting");
  expect(tabForStatus("rated")).toBe("rated");
  expect(tabForStatus("archived")).toBe("archived");
  expect(tabForStatus("applied")).toBe("applied");
  expect(tabForStatus("skipped")).toBe("skipped");
  expect(tabForStatus("unknown")).toBe("proposed");
  // A ready job with a letter still out at a batch API stays in the ready tab (its section there).
  expect(tabForStatus("ready")).toBe("ready");
  expect(tabForStatus("ready", { vendors_pending: ["openai"] })).toBe("ready");
  expect(tabForStatus("ready", { vendors_pending: [] })).toBe("ready");
});

test("the ready tab splits its jobs into Ready and Partially ready sections", async () => {
  mockList([
    { id: "r1", status: "ready", title: "Ready Engineer", vendors_done: ["openai", "gemini", "claude_code"] },
    { id: "r2", status: "ready", title: "Partial Engineer", vendors_done: ["openai", "gemini", "claude_code"], vendors_pending: ["mistral"] },
  ]);
  const user = userEvent.setup();
  render(<OpportunitiesPage />);
  await user.click(await screen.findByRole("tab", { name: "Ready (2)" }));
  await screen.findByTestId("opportunity-r2");

  const readySection = screen.getByTestId("ready-section-ready");
  expect(within(readySection).getByRole("heading", { name: "Ready (1)" })).toBeInTheDocument();
  expect(within(readySection).getByTestId("opportunity-r1")).toBeInTheDocument();
  expect(within(readySection).queryByTestId("opportunity-r2")).not.toBeInTheDocument();

  const partialSection = screen.getByTestId("ready-section-partially_ready");
  expect(within(partialSection).getByRole("heading", { name: "Partially ready (1)" })).toBeInTheDocument();
  expect(within(partialSection).getByTestId("opportunity-r2")).toBeInTheDocument();
  expect(within(partialSection).getByText("mistral letter coming")).toBeInTheDocument();

  // The sections describe the ready tab: both jobs are tab members.
  expect(READY_SECTIONS.every((s) => s.match({ vendors_pending: [] }) !== s.match({ vendors_pending: ["openai"] }))).toBe(true);
});

test("the rated tab shows the fit score and saves a user rating", async () => {
  const user = userEvent.setup();
  render(<OpportunitiesPage />);
  await screen.findByText("Proposed Engineer");
  await user.click(screen.getByRole("tab", { name: "Rated (2)" }));

  const rated = await screen.findByTestId("opportunity-rt1");
  expect(within(rated).getByText("3.5")).toBeInTheDocument();
  expect(within(rated).getByText("★★★★☆")).toBeInTheDocument();
  expect(within(rated).getByText("C++")).toBeInTheDocument();
  expect(within(rated).getByText("gap: Rust")).toBeInTheDocument();
  expect(within(rated).getByRole("button", { name: "Skip" })).toBeInTheDocument();
  expect(within(rated).queryByRole("button", { name: "Reset to auto" })).not.toBeInTheDocument();

  await user.clear(within(rated).getByLabelText("Your fit rating"));
  await user.type(within(rated).getByLabelText("Your fit rating"), "4.5");
  await user.click(within(rated).getByRole("button", { name: "Save rating" }));
  expect(fetchWithHeartbeat).toHaveBeenCalledWith("/api/opportunities/rt1/rate/", {
    method: "POST",
    body: JSON.stringify({ score: 4.5 }),
  });
});

test("a user rating shows as the override and resets to the desktop's score", async () => {
  const user = userEvent.setup();
  render(<OpportunitiesPage />);
  await screen.findByText("Proposed Engineer");
  await user.click(screen.getByRole("tab", { name: "Rated (2)" }));

  const overridden = await screen.findByTestId("opportunity-rt2");
  expect(within(overridden).getByText("(yours)")).toBeInTheDocument();
  expect(within(overridden).getByLabelText("Your fit rating")).toHaveValue(4.5);
  await user.click(within(overridden).getByRole("button", { name: "Reset to auto" }));
  expect(fetchWithHeartbeat).toHaveBeenCalledWith("/api/opportunities/rt2/rate/", {
    method: "POST",
    body: JSON.stringify({ score: null }),
  });
});

test("the archived tab re-enables a job, optionally with a new fit estimate", async () => {
  const user = userEvent.setup();
  render(<OpportunitiesPage />);
  await screen.findByText("Proposed Engineer");
  await user.click(screen.getByRole("tab", { name: "Archived (1)" }));

  const archived = await screen.findByTestId("opportunity-ar1");
  expect(within(archived).getByText("Not drafted within 3 days.")).toBeInTheDocument();
  await user.click(within(archived).getByRole("button", { name: "Re-enable" }));
  expect(fetchWithHeartbeat).toHaveBeenCalledWith("/api/opportunities/ar1/reenable/", {
    method: "POST",
    body: JSON.stringify({ score: null }),
  });

  await user.type(within(archived).getByLabelText("New fit rating (optional)"), "4.5");
  await user.click(within(archived).getByRole("button", { name: "Re-enable" }));
  expect(fetchWithHeartbeat).toHaveBeenCalledWith("/api/opportunities/ar1/reenable/", {
    method: "POST",
    body: JSON.stringify({ score: 4.5 }),
  });
});
