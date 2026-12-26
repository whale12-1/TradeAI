import { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Info,
  Loader2,
  XCircle,
} from "lucide-react";
import type { ReasoningStepEvent } from "../../types/aiWorkspace";

export interface ReasoningStepsTimelineProps {
  steps: ReasoningStepEvent[];
  streaming?: boolean;
  activeSkill?: string | null;
  defaultExpanded?: boolean;
}

function StepIcon({ type }: { type: ReasoningStepEvent["event_type"] }) {
  switch (type) {
    case "SUCCESS":
      return <CheckCircle2 className="h-3 w-3 shrink-0 text-[var(--color-up)]" strokeWidth={1.6} />;
    case "WARNING":
      return (
        <AlertTriangle className="h-3 w-3 shrink-0 text-[var(--color-warn)]" strokeWidth={1.6} />
      );
    case "ERROR":
      return <XCircle className="h-3 w-3 shrink-0 text-[var(--color-down)]" strokeWidth={1.6} />;
    default:
      return <Info className="h-3 w-3 shrink-0 text-[var(--color-accent)]" strokeWidth={1.6} />;
  }
}

export function ReasoningStepsTimeline({
  steps,
  streaming = false,
  activeSkill = null,
  defaultExpanded = false,
}: ReasoningStepsTimelineProps) {
  const [expanded, setExpanded] = useState(defaultExpanded);

  if (steps.length === 0 && !streaming) {
    return null;
  }

  const hasError = steps.some((s) => s.event_type === "ERROR");
  const hasWarn = steps.some((s) => s.event_type === "WARNING");

  return (
    <div
      data-testid="reasoning-steps-timeline"
      className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)]/70 overflow-hidden"
    >
      <button
        type="button"
        data-testid="reasoning-steps-toggle"
        aria-expanded={expanded}
        onClick={() => setExpanded((prev) => !prev)}
        className="w-full px-2 py-1 flex items-center gap-1.5 text-left text-[10px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.04] transition-colors cursor-pointer"
      >
        {expanded ? (
          <ChevronDown className="h-3 w-3 shrink-0 text-[var(--text-muted)]" strokeWidth={1.5} />
        ) : (
          <ChevronRight className="h-3 w-3 shrink-0 text-[var(--text-muted)]" strokeWidth={1.5} />
        )}
        {streaming && (
          <Loader2 className="h-3 w-3 shrink-0 animate-spin text-[var(--color-accent)]" strokeWidth={1.5} />
        )}
        <span
          className={`font-medium ${
            hasError
              ? "text-[var(--color-down)]"
              : hasWarn
                ? "text-[var(--color-warn)]"
                : "text-[var(--text-primary)]"
          }`}
        >
          Ход рассуждений ({steps.length})
        </span>
        {activeSkill && (
          <span
            data-testid="reasoning-active-skill"
            className="ml-auto px-1.5 py-0.25 rounded bg-[var(--color-accent-tint)] text-[var(--color-accent)] font-mono text-[9.5px]"
          >
            /{activeSkill}
          </span>
        )}
      </button>

      {expanded && (
        <div
          data-testid="reasoning-steps-list"
          className="border-t border-[var(--border-subtle)] px-2 py-1.5 space-y-1"
        >
          {steps.map((step) => {
            const detailEntries = step.details
              ? Object.entries(step.details).filter(
                  ([, v]) => v !== null && v !== undefined && v !== "",
                )
              : [];
            return (
              <div
                key={step.step_id}
                data-testid={`reasoning-step-${step.event_type.toLowerCase()}`}
                className="flex items-start gap-1.5 text-[10px]"
              >
                <span className="mt-0.5">
                  <StepIcon type={step.event_type} />
                </span>
                <div className="min-w-0 flex-1 space-y-0.5">
                  <div className="text-[var(--text-primary)] leading-snug break-words">
                    {step.message}
                  </div>
                  {detailEntries.length > 0 && (
                    <div className="flex flex-wrap gap-1">
                      {detailEntries.map(([k, v]) => (
                        <span
                          key={k}
                          className="px-1 py-0.25 rounded bg-white/[0.04] font-mono text-[9px] text-[var(--text-muted)]"
                        >
                          {k}: {String(v)}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
