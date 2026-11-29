import { applyRestoredSessionState } from "../applySessionRestore";

describe("applyRestoredSessionState", () => {
  it("returns vendor restore descriptor from session vendors", () => {
    const setters = {
      setPhaseSessionId: jest.fn(),
      setJobText: jest.fn(),
      setCompanyName: jest.fn(),
      setJobTitle: jest.fn(),
      setLocation: jest.fn(),
      setLanguage: jest.fn(),
      setSalary: jest.fn(),
      setAdditionalUserInfo: jest.fn(),
      setAdditionalCompanyInfo: jest.fn(),
      setShowAdditionalInfo: jest.fn(),
      setHireProblem: jest.fn(),
      setRequirements: jest.fn(),
      setCompetences: jest.fn(),
      setPointOfContact: jest.fn(),
      setShowPointOfContact: jest.fn(),
      setExtractedData: jest.fn(),
    };

    const result = applyRestoredSessionState(
      {
        job_text: "Engineer role",
        vendors: {
          openai: {
            draft_letter: "Dear hiring manager",
            final_letter: "Dear hiring manager, refined",
          },
        },
      },
      setters,
      { sessionId: "sess-123" }
    );

    expect(result.restored).toBe(true);
    expect(setters.setPhaseSessionId).toHaveBeenCalledWith("sess-123");
    expect(setters.setJobText).toHaveBeenCalledWith("Engineer role");
    expect(result.vendor).toMatchObject({
      vendorStage: "assembly",
      assemblyVisible: true,
      suppressPlanAutoApprove: true,
    });
    expect(result.vendor.shelfEntries.length).toBeGreaterThan(0);
    expect(result.vendor.letters.openai).toContain("refined");
    expect(result.vendorNames).toEqual(["openai"]);
  });

  it("stays on phases when some vendors still have unrefined drafts", () => {
    const setters = {
      setPhaseSessionId: jest.fn(),
      setJobText: jest.fn(),
      setCompanyName: jest.fn(),
      setJobTitle: jest.fn(),
      setLocation: jest.fn(),
      setLanguage: jest.fn(),
      setSalary: jest.fn(),
      setAdditionalUserInfo: jest.fn(),
      setAdditionalCompanyInfo: jest.fn(),
      setShowAdditionalInfo: jest.fn(),
      setHireProblem: jest.fn(),
      setRequirements: jest.fn(),
      setCompetences: jest.fn(),
      setPointOfContact: jest.fn(),
      setShowPointOfContact: jest.fn(),
      setExtractedData: jest.fn(),
    };

    const result = applyRestoredSessionState(
      {
        job_text: "Engineer role",
        vendors: {
          openai: { draft_letter: "Dear hiring manager" },
          anthropic: { draft_letter: "Sehr geehrte", final_letter: "Sehr geehrte refined" },
          gemini: { draft_letter: "same", final_letter: "same" },
        },
      },
      setters
    );

    expect(result.vendor.vendorStage).toBe("phases");
    expect(result.vendor.assemblyVisible).toBe(false);
    expect(result.vendor.letters).toEqual({ anthropic: "Sehr geehrte refined" });
    expect(result.vendor.suppressPlanAutoApprove).toBe(true);
  });

  it("forceAssembly jumps to crafting the final letter with drafts as candidates", () => {
    const setters = {
      setPhaseSessionId: jest.fn(),
      setJobText: jest.fn(),
      setCompanyName: jest.fn(),
      setJobTitle: jest.fn(),
      setLocation: jest.fn(),
      setLanguage: jest.fn(),
      setSalary: jest.fn(),
      setAdditionalUserInfo: jest.fn(),
      setAdditionalCompanyInfo: jest.fn(),
      setShowAdditionalInfo: jest.fn(),
      setHireProblem: jest.fn(),
      setRequirements: jest.fn(),
      setCompetences: jest.fn(),
      setPointOfContact: jest.fn(),
      setShowPointOfContact: jest.fn(),
      setExtractedData: jest.fn(),
    };

    const result = applyRestoredSessionState(
      {
        job_text: "Engineer role",
        vendors: {
          // Drafted but never rewritten (batch ran with --rewrite-rounds 0): the draft is the candidate.
          openai: { draft_letter: "Dear hiring manager" },
          anthropic: { draft_letter: "Sehr geehrte", final_letter: "Sehr geehrte refined" },
        },
      },
      setters,
      { forceAssembly: true }
    );

    expect(result.vendor).toMatchObject({
      vendorStage: "assembly",
      assemblyVisible: true,
      suppressPlanAutoApprove: true,
    });
    expect(result.vendor.letters).toEqual({
      openai: "Dear hiring manager",
      anthropic: "Sehr geehrte refined",
    });
  });

  it("restores the company report the vendors were written with", () => {
    const setSelectedCompanyReport = jest.fn();
    applyRestoredSessionState(
      {
        vendors: {
          openai: { draft_letter: "Dear hiring manager" },
          anthropic: { company_report: "Acme builds rockets", draft_letter: "Sehr geehrte" },
        },
      },
      { setExtractedData: jest.fn(), setSelectedCompanyReport },
      { forceAssembly: true }
    );
    expect(setSelectedCompanyReport).toHaveBeenCalledWith("Acme builds rockets");
  });

  it("forceAssembly keeps the inferred stage when nothing was drafted", () => {
    const setters = {
      setPhaseSessionId: jest.fn(),
      setJobText: jest.fn(),
      setCompanyName: jest.fn(),
      setJobTitle: jest.fn(),
      setLocation: jest.fn(),
      setLanguage: jest.fn(),
      setSalary: jest.fn(),
      setAdditionalUserInfo: jest.fn(),
      setAdditionalCompanyInfo: jest.fn(),
      setShowAdditionalInfo: jest.fn(),
      setHireProblem: jest.fn(),
      setRequirements: jest.fn(),
      setCompetences: jest.fn(),
      setPointOfContact: jest.fn(),
      setShowPointOfContact: jest.fn(),
      setExtractedData: jest.fn(),
    };

    const result = applyRestoredSessionState(
      {
        job_text: "Engineer role",
        vendors: { openai: { letter_plan: "Plan only, drafting failed" } },
      },
      setters,
      { forceAssembly: true }
    );

    expect(result.vendor.vendorStage).toBe("phases");
    expect(result.vendor.assemblyVisible).toBe(false);
    expect(result.vendor.letters).toEqual({});
  });

  it("returns agentic restore descriptor when agentic status present", () => {
    const setters = {
      setPhaseSessionId: jest.fn(),
      setJobText: jest.fn(),
      setCompanyName: jest.fn(),
      setJobTitle: jest.fn(),
      setLocation: jest.fn(),
      setLanguage: jest.fn(),
      setSalary: jest.fn(),
      setAdditionalUserInfo: jest.fn(),
      setAdditionalCompanyInfo: jest.fn(),
      setShowAdditionalInfo: jest.fn(),
      setHireProblem: jest.fn(),
      setRequirements: jest.fn(),
      setCompetences: jest.fn(),
      setPointOfContact: jest.fn(),
      setShowPointOfContact: jest.fn(),
      setExtractedData: jest.fn(),
    };

    const result = applyRestoredSessionState(
      {
        agentic: {
          status: "feedback",
          threads: { instruction: [] },
          topic_meta: {},
          max_rounds: 3,
        },
      },
      setters
    );

    expect(result.restored).toBe(true);
    expect(result.agentic).toMatchObject({
      stage: "agentic",
      maxRounds: 3,
    });
    expect(result.agentic.state.status).toBe("feedback");
  });

  it("does not return a vendor descriptor for intake-only backups", () => {
    const setters = {
      setPhaseSessionId: jest.fn(),
      setJobText: jest.fn(),
      setCompanyName: jest.fn(),
      setJobTitle: jest.fn(),
      setLocation: jest.fn(),
      setLanguage: jest.fn(),
      setSalary: jest.fn(),
      setAdditionalUserInfo: jest.fn(),
      setAdditionalCompanyInfo: jest.fn(),
      setShowAdditionalInfo: jest.fn(),
      setHireProblem: jest.fn(),
      setRequirements: jest.fn(),
      setCompetences: jest.fn(),
      setPointOfContact: jest.fn(),
      setShowPointOfContact: jest.fn(),
      setExtractedData: jest.fn(),
    };

    const result = applyRestoredSessionState(
      {
        job_text: "Early draft posting",
        metadata: { common: { company_name: "Acme", job_title: "Engineer" } },
      },
      setters,
      { sessionId: "sess-intake" }
    );

    expect(result.restored).toBe(true);
    expect(result.vendor).toBeNull();
    expect(result.agentic).toBeNull();
    expect(setters.setCompanyName).toHaveBeenCalledWith("Acme");
    expect(setters.setJobTitle).toHaveBeenCalledWith("Engineer");
  });

  it("extracts the drafts' open questions (INPUT_NEEDED) with their quote anchors", () => {
    const setters = { setPhaseSessionId: jest.fn(), setJobText: jest.fn() };
    const result = applyRestoredSessionState(
      {
        job_text: "Posting",
        vendors: {
          openai: {
            draft_letter: "Dear team,\n\nI led the migration.",
            feedback: {
              accuracy: [
                {
                  id: "q1",
                  observation: "The migration result is missing.",
                  type: "PLEASE_FIX",
                  status: "INPUT_NEEDED",
                  user_instructions: "Say what the migration achieved, or skip.",
                  quote: "I led the migration.",
                  matched_text: "I led the migration.",
                },
                { id: "q2", observation: "Whole-letter nit.", type: "PLEASE_FIX", status: "NOT_NEEDED" },
              ],
            },
          },
          mistral: {
            feedback: {
              goal_fit: [
                {
                  id: "q3",
                  observation: "The goal is vague.",
                  type: "PLEASE_FIX",
                  status: "INPUT_NEEDED",
                  user_instructions: "Say which team you want to join.",
                },
              ],
            },
          },
        },
      },
      setters,
      { sessionId: "s" }
    );
    expect(result.inputQuestions).toEqual([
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
        id: "q3",
        vendor: "mistral",
        category: "goal_fit",
        observation: "The goal is vague.",
        user_instructions: "Say which team you want to join.",
        quote: "",
        matched_text: "",
      },
    ]);
  });

  it("returns no questions without vendors", () => {
    const result = applyRestoredSessionState({}, {}, {});
    expect(result.inputQuestions).toEqual([]);
  });
});
