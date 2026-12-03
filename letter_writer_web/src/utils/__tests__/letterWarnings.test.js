import {
  analyzeParagraphs,
  competenceCountsMap,
  countWordOccurrences,
  groupParagraphsByStage,
  warningText,
} from "../letterWarnings";
import {
  KNOWN_COMPANY_NAMES,
  LETTER_STAGES,
  normalizeStage,
  stageIndex,
  stageLabel,
} from "../../constants/letterStages";

describe("letterStages", () => {
  test("normalizeStage maps aliases to canonical stages", () => {
    expect(normalizeStage("you are great")).toBe("YOU_ARE_GREAT");
    expect(normalizeStage("WE_ARE_GREAT_TOGETHER")).toBe("WE_ARE_GREAT_TOGETHER");
    expect(normalizeStage("call-to-action")).toBe("CALL_TO_ACTION");
    expect(normalizeStage("Outro")).toBe("OUTRO");
    expect(normalizeStage("bogus")).toBeNull();
    expect(stageIndex("INTRO")).toBe(0);
    expect(stageIndex(null)).toBe(LETTER_STAGES.length);
    expect(stageLabel("I_AM_GREAT")).toBe("I am great");
    expect(stageLabel(null)).toBe("Other");
    expect(KNOWN_COMPANY_NAMES).toContain("F-Trust");
  });
});

describe("countWordOccurrences", () => {
  test("whole-word case-insensitive matches, hyphenated names work", () => {
    expect(countWordOccurrences("At Google and at google, not Googler.", "Google")).toBe(2);
    expect(countWordOccurrences("F-Trust and f-trust", "F-Trust")).toBe(2);
    expect(countWordOccurrences("nothing here", "Google")).toBe(0);
  });
});

describe("analyzeParagraphs", () => {
  const requirements = ["Python", "German"];

  test("structured tags drive competence coverage; addressed twice warns", () => {
    const paragraphs = [
      { id: "a", text: "I know Python well.", stage: "I_AM_GREAT", companies: [], competences: ["Python"] },
      { id: "b", text: "Python again, plus German.", stage: "WE_ARE_GREAT_TOGETHER", companies: ["Google"], competences: ["Python", "German"] },
    ];
    const res = analyzeParagraphs(paragraphs, requirements);
    expect(res.competenceCounts.Python).toEqual({ count: 2, paragraphIds: ["a", "b"] });
    expect(res.competenceCounts.German).toEqual({ count: 1, paragraphIds: ["b"] });
    expect(res.warnings).toEqual([{ type: "competence_twice", key: "Python", count: 2, paragraphIds: ["a", "b"] }]);
    expect(competenceCountsMap(res)).toEqual({ Python: 2, German: 1 });
  });

  test("company mentioned twice warns; once or never does not", () => {
    const paragraphs = [
      { id: "a", text: "At Randstad I led teams.", companies: ["Randstad"], competences: [] },
      { id: "b", text: "Randstad again, and Google once.", companies: ["Randstad", "Google"], competences: [] },
      { id: "c", text: "No company here.", companies: [], competences: [] },
    ];
    const res = analyzeParagraphs(paragraphs, [], KNOWN_COMPANY_NAMES);
    expect(res.companyCounts.Randstad.count).toBe(2);
    expect(res.companyCounts.Google.count).toBe(1);
    expect(res.companyCounts.Hoshii.count).toBe(0);
    expect(res.warnings).toEqual([{ type: "company_twice", key: "Randstad", count: 2, paragraphIds: ["a", "b"] }]);
  });

  test("untagged paragraphs fall back to text match", () => {
    const res = analyzeParagraphs([{ id: "x", text: "Python and python and Firebolt." }], ["Python"], ["Firebolt"]);
    expect(res.competenceCounts.Python).toEqual({ count: 1, paragraphIds: ["x"] });
    expect(res.companyCounts.Firebolt).toEqual({ count: 1, paragraphIds: ["x"] });
    const twice = analyzeParagraphs(
      [
        { id: "x", text: "Firebolt here." },
        { id: "y", text: "Firebolt there." },
      ],
      [],
      ["Firebolt"]
    );
    expect(twice.warnings).toEqual([{ type: "company_twice", key: "Firebolt", count: 2, paragraphIds: ["x", "y"] }]);
  });

  test("warningText formats lines", () => {
    expect(warningText({ type: "company_twice", key: "Google", count: 2 })).toBe("Google mentioned 2 times");
    expect(warningText({ type: "competence_twice", key: "Python", count: 3 })).toBe("Python addressed in 3 paragraphs");
  });
});

describe("groupParagraphsByStage", () => {
  test("groups in canonical order, untagged last", () => {
    const groups = groupParagraphsByStage([
      { id: "1", stage: "OUTRO", text: "bye" },
      { id: "2", stage: "INTRO", text: "hi" },
      { id: "3", text: "no stage" },
      { id: "4", stage: "I_AM_GREAT", text: "me" },
    ]);
    expect(groups.map((g) => g.stage)).toEqual(["INTRO", "I_AM_GREAT", "OUTRO", null]);
    expect(groups[0].items.map((it) => it.paragraph.id)).toEqual(["2"]);
    expect(groups[3].label).toBe("Other");
  });
});
