import { cn } from "@/lib/utils";
import type { IncidentStatus, RecoveryRecommendation } from "@/types/recon";

const STAGES = [
  "DETECTED",
  "INVESTIGATING",
  "AWAITING APPROVAL",
  "APPROVED",
  "EXECUTING",
  "VERIFYING",
  "VERIFIED",
  "RESOLVED",
] as const;

interface BackendRecoveryState {
  approval_status: string;
  execution_status: string;
  verification_status: string;
  target?: string;
}

interface RecoveryProgressionProps {
  incidentStatus: IncidentStatus;
  backendRecovery?: BackendRecoveryState | null;
  recommendation: RecoveryRecommendation;
  isAuthenticated: boolean;
  isExecuting: boolean;
  executeError: string | null;
  onExecute: () => void;
}

function getActiveStageIndex(
  incidentStatus: IncidentStatus,
  rec?: BackendRecoveryState | null
): number {
  if (incidentStatus === "recovered" || rec?.verification_status === "VERIFIED") {
    return 7;
  }
  if (rec?.verification_status === "AWAITING_EXTERNAL_CONFIRMATION") {
    return 5;
  }
  if (rec?.execution_status === "COMPLETED") {
    return 5;
  }
  if (rec?.execution_status === "EXECUTING") {
    return 4;
  }
  if (rec?.approval_status === "APPROVED") {
    return 3;
  }
  if (
    incidentStatus === "awaiting_approval" ||
    incidentStatus === "requires_attention" ||
    rec?.approval_status === "PENDING"
  ) {
    return 2;
  }
  return 1;
}

export function RecoveryProgression({
  incidentStatus,
  backendRecovery,
  recommendation,
  isAuthenticated,
  isExecuting,
  executeError,
  onExecute,
}: RecoveryProgressionProps) {
  const activeIdx = getActiveStageIndex(incidentStatus, backendRecovery);
  const execStatus = backendRecovery?.execution_status || "NOT_STARTED";
  const verStatus = backendRecovery?.verification_status || "PENDING";
  const appStatus = backendRecovery?.approval_status || "PENDING";

  const isBlockedOrFailed =
    execStatus === "FAILED" ||
    execStatus === "AWAITING_MANUAL_INTERVENTION" ||
    execStatus === "BLOCKED" ||
    execStatus === "PENDING_CONFIRMATION" ||
    appStatus === "REJECTED" ||
    verStatus === "BLOCKED" ||
    verStatus === "FAILED";

  const canExecuteOrRetry =
    appStatus === "APPROVED" &&
    (execStatus === "NOT_STARTED" || execStatus === "FAILED");

  const isExternalAuren =
    backendRecovery?.target === "auren_commerce_api" ||
    recommendation.idempotency_reference.includes("auren") ||
    recommendation.proposed_operation.toLowerCase().includes("auren");

  return (
    <section
      aria-labelledby="recovery-progression-heading"
      className="border border-[#D8D8D8] bg-white"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#D8D8D8] bg-[#F7F7F7] px-5 py-3">
        <div>
          <h2
            id="recovery-progression-heading"
            className="text-xs font-medium uppercase tracking-[0.12em] text-[#111111]"
          >
            Recovery lifecycle & verification
          </h2>
          <p className="mt-0.5 text-xs text-[#777777]">
            An incident is only closed after independent post-execution
            verification succeeds.
          </p>
        </div>
        <span className="font-mono text-[11px] text-[#111111]">
          Target: {isExternalAuren ? "AUREN Internal Recovery API" : "RECON Ledger"}
        </span>
      </div>

      {/* 8-stage stepper */}
      <div className="border-b border-[#D8D8D8] px-5 py-4">
        <ol
          aria-label="Recovery stages"
          className="grid grid-cols-2 gap-1.5 sm:grid-cols-4 lg:grid-cols-8"
        >
          {STAGES.map((stage, idx) => {
            const done = idx < activeIdx || (idx === 7 && activeIdx === 7);
            const current = idx === activeIdx && activeIdx < 7;
            return (
              <li
                key={stage}
                className={cn(
                  "border px-2 py-2 text-center font-mono text-[10px] leading-tight",
                  done
                    ? "border-[#111111] bg-[#111111] text-white"
                    : current
                      ? "border-[#111111] bg-[#F7F7F7] font-semibold text-[#111111]"
                      : "border-[#D8D8D8] bg-white text-[#777777]"
                )}
              >
                {stage}
              </li>
            );
          })}
        </ol>
      </div>

      {/* Plain-English operational contract */}
      <div className="grid grid-cols-1 divide-y divide-[#D8D8D8] md:grid-cols-3 md:divide-x md:divide-y-0">
        <div className="px-5 py-3.5">
          <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
            What this changes
          </p>
          <p className="mt-1 text-xs leading-relaxed text-[#111111]">
            {recommendation.proposed_operation}
          </p>
        </div>
        <div className="px-5 py-3.5">
          <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
            Why approval is required
          </p>
          <p className="mt-1 text-xs leading-relaxed text-[#111111]">
            State-changing operations require authenticated operator sign-off to
            prevent duplicate orders, stock corruption, or premature closure.
          </p>
        </div>
        <div className="px-5 py-3.5">
          <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
            What happens after approval
          </p>
          <p className="mt-1 text-xs leading-relaxed text-[#111111]">
            {recommendation.expected_result}
          </p>
        </div>
      </div>

      {/* Legitimate failure / intervention / retry banner */}
      {isBlockedOrFailed || canExecuteOrRetry ? (
        <div className="border-t border-[#D8D8D8] bg-[#F7F7F7] px-5 py-3.5 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="text-xs text-[#111111]">
            <span className="font-mono font-medium">
              {appStatus} / {execStatus} / {verStatus}
            </span>
            {execStatus === "PENDING_CONFIRMATION" ? (
              <span className="ml-2 text-[#777777]">
                — External outcome uncertain; verify target system before
                retrying.
              </span>
            ) : execStatus === "AWAITING_MANUAL_INTERVENTION" ||
              verStatus === "BLOCKED" ? (
              <span className="ml-2 text-[#777777]">
                — Blocked by safety guard; manual operator intervention
                required.
              </span>
            ) : appStatus === "REJECTED" ? (
              <span className="ml-2 text-[#777777]">
                — Rejected by operator; no mutation executed.
              </span>
            ) : canExecuteOrRetry ? (
              <span className="ml-2 text-[#777777]">
                — Approved and ready to execute idempotently.
              </span>
            ) : null}
          </div>

          {canExecuteOrRetry ? (
            <button
              type="button"
              disabled={!isAuthenticated || isExecuting}
              onClick={onExecute}
              className="border border-[#111111] bg-[#111111] px-4 py-2 text-xs font-medium text-white hover:bg-[#111111]/90 disabled:opacity-50"
            >
              {isExecuting
                ? "Executing & verifying..."
                : execStatus === "FAILED"
                  ? "Retry approved execution"
                  : "Execute approved recovery"}
            </button>
          ) : null}
        </div>
      ) : null}

      {executeError ? (
        <div className="border-t border-[#D8D8D8] bg-white px-5 py-3 text-xs text-[#111111]">
          {executeError}
        </div>
      ) : null}
    </section>
  );
}
