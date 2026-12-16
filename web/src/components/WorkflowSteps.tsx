import { ArrowDown, ArrowUp, X } from "lucide-react";
import { Button } from "@nous-research/ui/ui/components/button";
import type { WorkflowStep } from "@/lib/cron-job";

interface WorkflowStepsProps {
  steps: WorkflowStep[];
  onChange: (steps: WorkflowStep[]) => void;
  onFinish: (prompt?: string) => void;
}

export function WorkflowSteps({ steps, onChange, onFinish }: WorkflowStepsProps) {
  function move(index: number, offset: number) {
    const reordered = [...steps];
    const [item] = reordered.splice(index, 1);
    reordered.splice(index + offset, 0, item);
    onChange(reordered);
  }

  const prompt = steps.map(({ text }, i) => `${i + 1}. ${text.trim()}`).join("\n\n");
  return (
    <fieldset className="grid min-w-0 gap-3">
      <legend className="text-sm font-medium">Workflow steps</legend>
      <p className="text-xs text-muted-foreground">
        These instructions run together in one scheduled agent session. Review the combined prompt before saving.
      </p>
      {steps.map(({ id, text }, index) => (
        <div key={id} className="grid min-w-0 gap-1">
          <div className="flex items-center gap-1">
            <label htmlFor={`workflow-step-${id}`} className="mr-auto text-sm">Step {index + 1}</label>
            <Button ghost className="size-11" aria-label={`Move step ${index + 1} up`}
              disabled={index === 0} onClick={() => move(index, -1)}><ArrowUp /></Button>
            <Button ghost className="size-11" aria-label={`Move step ${index + 1} down`}
              disabled={index === steps.length - 1} onClick={() => move(index, 1)}><ArrowDown /></Button>
            <Button ghost className="size-11" aria-label={`Remove step ${index + 1}`}
              disabled={steps.length === 1} onClick={() => onChange(steps.filter((step) => step.id !== id))}><X /></Button>
          </div>
          <textarea id={`workflow-step-${id}`} className="min-h-20 min-w-0 border border-border bg-background px-3 py-2 text-sm"
            value={text} onChange={(event) => onChange(steps.map((step) =>
              step.id === id ? { id, text: event.target.value } : step))} />
        </div>
      ))}
      <div className="flex flex-wrap gap-2">
        <Button ghost className="min-h-11" onClick={() => onChange([...steps, { id: Math.max(...steps.map((s) => s.id)) + 1, text: "" }])}>
          Add step
        </Button>
        <Button ghost className="min-h-11" onClick={() => onFinish()}>Discard steps</Button>
        <Button className="min-h-11" disabled={steps.some((step) => !step.text.trim())}
          onClick={() => onFinish(prompt)}>Review prompt</Button>
      </div>
    </fieldset>
  );
}
