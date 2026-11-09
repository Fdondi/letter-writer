import { BATCH, LIVE, consumeModeSwitch, intakePathFor, modeOfSlot, opportunityOfSlot } from "../workMode";

test("slots map to their route", () => {
  expect(modeOfSlot("live")).toBe(LIVE);
  expect(modeOfSlot(null)).toBe(LIVE);
  expect(modeOfSlot("batch")).toBe(BATCH);
  expect(modeOfSlot("batch:job-1")).toBe(BATCH);
  expect(opportunityOfSlot("batch:job-1")).toBe("job-1");
  expect(opportunityOfSlot("batch")).toBeNull();
  expect(opportunityOfSlot("live")).toBeNull();
});

test("back from a letter goes to its own route", () => {
  expect(intakePathFor("live")).toBe("/write");
  expect(intakePathFor(null)).toBe("/write");
  expect(intakePathFor("batch:job-1")).toBe("/jobs/ready");
});

test("a mode switch is read once after the reload", () => {
  expect(consumeModeSwitch()).toBeNull();
  sessionStorage.setItem("letter-writer-mode-switch", JSON.stringify({ openLetter: true, notice: "hi" }));
  expect(consumeModeSwitch()).toEqual({ openLetter: true, notice: "hi" });
  expect(consumeModeSwitch()).toBeNull();
});
