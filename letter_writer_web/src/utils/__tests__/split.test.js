import { forceSplitSentences, splitIntoParagraphs } from "../split";

test("blank-line split keeps paragraphs, vendor and ids", () => {
  const paras = splitIntoParagraphs("Dear team,\n\nFirst para\nstill first.\n\nSecond.", "gemini");
  expect(paras.map((p) => p.text)).toEqual(["Dear team,", "First para\nstill first.", "Second."]);
  expect(paras.every((p) => p.vendor === "gemini" && p.id)).toBe(true);
  expect(splitIntoParagraphs("")).toEqual([]);
  expect(splitIntoParagraphs("   ")).toEqual([]);
});

test("a single-line block with more than 5 sentences is force-split every 5", () => {
  const sentences = Array.from({ length: 12 }, (_, i) => `S${i + 1}.`);
  const paras = splitIntoParagraphs(sentences.join(" "), "gemini");
  expect(paras.map((p) => p.text)).toEqual([
    sentences.slice(0, 5).join(" "),
    sentences.slice(5, 10).join(" "),
    sentences.slice(10, 12).join(" "),
  ]);
});

test("single-line blocks with up to 5 sentences and blocks with line breaks stay whole", () => {
  expect(forceSplitSentences("One. Two. Three.")).toEqual(["One. Two. Three."]);
  expect(forceSplitSentences("No punctuation at all")).toEqual(["No punctuation at all"]);
  const wrapped = `${Array.from({ length: 8 }, (_, i) => `S${i + 1}.`).join(" ")}\nsecond line.`;
  expect(forceSplitSentences(wrapped)).toEqual([wrapped]);
  // Mixed input: only the line-break-free block gets force-split
  const mixed = `A.\n\n${Array.from({ length: 7 }, (_, i) => `B${i + 1}.`).join(" ")}`;
  expect(splitIntoParagraphs(mixed, "gemini").map((p) => p.text)).toEqual([
    "A.",
    Array.from({ length: 5 }, (_, i) => `B${i + 1}.`).join(" "),
    "B6. B7.",
  ]);
});
