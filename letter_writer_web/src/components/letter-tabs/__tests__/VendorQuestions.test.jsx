import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ParagraphQuestions, VendorQuestionsSection, splitQuestionsByParagraph } from "../VendorQuestions";

const QUESTIONS = [
  {
    id: "q1",
    vendor: "openai",
    category: "accuracy",
    observation: "The migration result is missing.",
    user_instructions: "Say what the migration achieved, or skip.",
    quote: "I led the migration.",
    matched_text: "I led the migration.",
  },
  {
    id: "q2",
    vendor: "openai",
    category: "goal_fit",
    observation: "The goal is vague.",
    user_instructions: "Say which team you want to join.",
    quote: "",
    matched_text: "",
  },
];

const PARAGRAPHS = [
  { id: "p1", text: "Dear team, thanks for reading." },
  { id: "p2", text: "At Acme in 2024 I led the migration. It moved 2M rows." },
];

describe("splitQuestionsByParagraph", () => {
  it("anchors a question to the paragraph containing its quote; the rest are whole-letter", () => {
    const { byParagraph, whole } = splitQuestionsByParagraph(PARAGRAPHS, QUESTIONS);
    expect(byParagraph.get("p2").map((q) => q.id)).toEqual(["q1"]);
    expect(byParagraph.has("p1")).toBe(false);
    expect(whole.map((q) => q.id)).toEqual(["q2"]);
  });

  it("matches the quote case/whitespace-insensitively", () => {
    const { byParagraph, whole } = splitQuestionsByParagraph([{ id: "p", text: "I  LED the Migration." }], [QUESTIONS[0]]);
    expect(byParagraph.get("p")).toHaveLength(1);
    expect(whole).toHaveLength(0);
  });
});

describe("ParagraphQuestions", () => {
  it("renders the question, observation and quote", () => {
    render(<ParagraphQuestions questions={[QUESTIONS[0]]} />);
    const note = screen.getByTestId("paragraph-questions");
    expect(note).toHaveTextContent("Say what the migration achieved, or skip.");
    expect(note).toHaveTextContent("The migration result is missing.");
    expect(note).toHaveTextContent("I led the migration.");
    expect(note).toHaveTextContent("accuracy");
  });

  it("renders nothing without questions", () => {
    const { container } = render(<ParagraphQuestions questions={[]} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("VendorQuestionsSection", () => {
  it("is collapsed by default and opens on click", async () => {
    const user = userEvent.setup();
    render(<VendorQuestionsSection questions={[QUESTIONS[1]]} />);
    const section = screen.getByTestId("vendor-questions");
    expect(section.tagName).toBe("DETAILS");
    expect(section.open).toBe(false);
    expect(screen.getByText("1 question for you")).toBeInTheDocument();
    await user.click(screen.getByText("1 question for you"));
    expect(section.open).toBe(true);
    expect(section).toHaveTextContent("Say which team you want to join.");
  });

  it("renders nothing without questions", () => {
    const { container } = render(<VendorQuestionsSection questions={[]} />);
    expect(container).toBeEmptyDOMElement();
  });
});
