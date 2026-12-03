import React from "react";
import { render, screen, within } from "@testing-library/react";
import SectionMatrix from "../paragraph-flow/SectionMatrix";
import { AllTestProviders } from "../../utils/__tests__/testUtils";

function draft(vendor, paragraphs, extra = {}) {
  return {
    id: `d-${vendor}`,
    kind: "letter",
    vendor,
    model: "m1",
    status: "ready",
    wholeLetterNotes: {},
    paragraphs: paragraphs.map((p) => ({
      status: "active",
      feedback: {},
      feedbackPending: [],
      feedbackErrors: {},
      stage: null,
      companies: [],
      competences: [],
      ...p,
    })),
    ...extra,
  };
}

const handlers = {
  usedIds: new Set(),
  vendors: ["openai", "gemini"],
  regeneratingIds: new Set(),
  requirements: ["Python"],
  onRetryDraft: jest.fn(),
  onDismissDraft: jest.fn(),
  onUse: jest.fn(),
  onDiscard: jest.fn(),
  onRestore: jest.fn(),
  onRegenerate: jest.fn(),
  onRetryFeedback: jest.fn(),
};

function renderMatrix(drafts) {
  return render(
    <AllTestProviders>
      <SectionMatrix drafts={drafts} vendorColors={{ openai: "#111", gemini: "#222" }} {...handlers} />
    </AllTestProviders>
  );
}

describe("SectionMatrix", () => {
  test("one row per stage in canonical order; each vendor's paragraph sits in its stage cell", () => {
    renderMatrix([
      draft("openai", [
        { id: "a1", text: "Dear Acme,", stage: "INTRO" },
        { id: "a2", text: "I shipped Python at Google.", stage: "I_AM_GREAT", companies: ["Google"], competences: ["Python"] },
      ]),
      draft("gemini", [
        { id: "b1", text: "Hello there,", stage: "INTRO" },
        { id: "b2", text: "You are a great company.", stage: "YOU_ARE_GREAT" },
      ]),
    ]);
    expect(screen.getAllByTestId("stage-row").map((el) => el.textContent)).toEqual([
      "Intro",
      "You are great",
      "I am great",
      "We are great together",
      "Call to action",
      "Outro",
    ]);
    expect(within(screen.getByTestId("cell-INTRO-d-openai")).getByText(/Dear Acme,/)).toBeInTheDocument();
    expect(within(screen.getByTestId("cell-INTRO-d-gemini")).getByText(/Hello there,/)).toBeInTheDocument();
    expect(within(screen.getByTestId("cell-YOU_ARE_GREAT-d-gemini")).getByText(/You are a great company\./)).toBeInTheDocument();
    // A vendor without that section has an empty cell in the same row.
    expect(screen.getByTestId("cell-YOU_ARE_GREAT-d-openai").textContent).toBe("");
    expect(screen.getByTestId("cell-I_AM_GREAT-d-gemini").textContent).toBe("");
  });

  test("untagged paragraphs land in an Other row at the end; variants nest under their root", () => {
    renderMatrix([
      draft("openai", [
        { id: "a1", text: "Hi.", stage: "INTRO" },
        { id: "a2", text: "No stage here.", stage: null },
        { id: "a3", text: "Regenerated variant.", parentId: "a1", vendor: "gemini" },
      ]),
    ]);
    const rows = screen.getAllByTestId("stage-row").map((el) => el.textContent);
    expect(rows[rows.length - 1]).toBe("Other");
    const other = screen.getByTestId("cell-other-d-openai");
    expect(within(other).getByText(/No stage here\./)).toBeInTheDocument();
    const intro = screen.getByTestId("cell-INTRO-d-openai");
    expect(within(intro).getByText(/Hi\./)).toBeInTheDocument();
    expect(within(intro).getByText(/Regenerated variant\./)).toBeInTheDocument();
  });

  test("duplicate company mention warns in that vendor's column header", () => {
    renderMatrix([
      draft("openai", [
        { id: "a1", text: "At Google I led a team.", stage: "I_AM_GREAT", companies: ["Google"] },
        { id: "a2", text: "Google taught me a lot.", stage: "WE_ARE_GREAT_TOGETHER", companies: ["Google"] },
      ]),
      draft("gemini", [{ id: "b1", text: "Hello.", stage: "INTRO" }]),
    ]);
    expect(screen.getByTestId("matrix-warnings-openai")).toHaveTextContent("Warning: Google mentioned 2 times");
    expect(screen.queryByTestId("matrix-warnings-gemini")).not.toBeInTheDocument();
  });

  test("loading and error drafts render full-width rows", () => {
    renderMatrix([
      draft("openai", [], { status: "loading" }),
      draft("gemini", [], { status: "error", error: "boom" }),
    ]);
    expect(screen.getByText(/Writing a draft… \(openai\)/)).toBeInTheDocument();
    expect(screen.getByText(/gemini: boom/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });
});
