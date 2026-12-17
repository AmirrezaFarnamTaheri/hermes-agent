// @vitest-environment jsdom
import { act, useState } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { parseWorkflow } from "@/lib/cron-job";
import { WorkflowSteps } from "./WorkflowSteps";
import { useProfileDraft } from "@/pages/useProfileDraft";

it("keeps both unreviewed steps and reviewed prompts in their source profile", async () => {
  const initial = () => ({ prompt: "", steps: [] as string[] });
  function Draft({ profile }: { profile: string }) {
    const [form, update] = useProfileDraft(profile, initial);
    return <button onClick={() => update(form.steps.length
      ? { steps: [], prompt: form.steps[0] }
      : { steps: ["private"], prompt: "" })}>{form.prompt || form.steps.join("")}</button>;
  }
  const host = document.createElement("div");
  const root = createRoot(host);
  const show = (profile: string) => act(async () => root.render(<Draft profile={profile} />));
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  try {
    await show("one");
    for (let i = 0; i < 2; i++) {
      await act(async () => host.querySelector("button")!.click());
      await show("two");
      expect(host.textContent).toBe("");
      await show("one");
      expect(host.textContent).toBe("private");
    }
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

it("keeps ordinary paragraphs intact and reopens numbered prompts", () => {
  expect(parseWorkflow("one\n\ntwo")).toEqual([{ id: 1, text: "one\n\ntwo" }]);
  expect(parseWorkflow("1. A\n\n2. B").map((s) => s.text)).toEqual(["A", "B"]);
});

it("reorders a draft and requires review before handing back the prompt", async () => {
  const finish = vi.fn();
  function Editor() {
    const [steps, setSteps] = useState(parseWorkflow("1. Report\n\n2. Inspect"));
    return <WorkflowSteps steps={steps} onChange={setSteps} onFinish={finish} />;
  }
  const host = document.createElement("div");
  const root = createRoot(host);
  const button = (label: string) => Array.from(host.querySelectorAll("button")).find(
    (el) => el.getAttribute("aria-label") === label || el.textContent === label,
  )!;
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  try {
    await act(async () => root.render(<Editor />));
    await act(async () => button("Move step 2 up").click());
    await act(async () => button("Add step").click());
    expect(button("Review prompt").disabled).toBe(true);
    await act(async () => button("Remove step 3").click());
    expect(finish).not.toHaveBeenCalled();
    await act(async () => button("Review prompt").click());
    expect(finish).toHaveBeenCalledWith("1. Inspect\n\n2. Report");
    await act(async () => button("Discard steps").click());
    expect(finish).toHaveBeenLastCalledWith();
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});
