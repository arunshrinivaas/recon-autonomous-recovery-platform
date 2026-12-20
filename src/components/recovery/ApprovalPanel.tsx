import { useState } from "react";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import type { IncidentStatus, RecoveryPrecheckSummary } from "@/types/recon";

interface ApprovalPanelProps {
  status: IncidentStatus;
  idempotencyReference: string;
  prechecks?: RecoveryPrecheckSummary | null;
  isAuthenticated: boolean;
  isApproving: boolean;
  isRejecting: boolean;
  actionError: string | null;
  onApprove: (note?: string) => void;
  onReject: (reason: string) => void;
}

export function ApprovalPanel({
  status,
  idempotencyReference,
  prechecks,
  isAuthenticated,
  isApproving,
  isRejecting,
  actionError,
  onApprove,
  onReject,
}: ApprovalPanelProps) {
  const [approveOpen, setApproveOpen] = useState(false);
  const [rejectOpen, setRejectOpen] = useState(false);
  const [note, setNote] = useState("");
  const [rejectReason, setRejectReason] = useState("");
  const [rejectValidation, setRejectValidation] = useState<string | null>(null);

  const canAct =
    status === "requires_attention" || status === "awaiting_approval";

  if (!canAct) {
    return null;
  }

  const approvalBlockedByPrecheck = Boolean(prechecks && !prechecks.can_approve);
  const visibleChecks =
    prechecks?.checks.filter((c) => c.status !== "NOT APPLICABLE") ?? [];

  const handleConfirmReject = () => {
    if (!rejectReason.trim()) {
      setRejectValidation("A rejection reason is required.");
      return;
    }
    setRejectValidation(null);
    onReject(rejectReason.trim());
    setRejectOpen(false);
  };

  return (
    <section
      aria-label="Recovery authorization"
      className="border border-[#111111] bg-white p-5"
    >
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h3 className="text-sm font-medium text-[#111111]">
            Operator authorization required
          </h3>
          <p className="mt-1 text-xs text-[#777777]">
            Approval is authenticated and enforced by the backend with
            idempotency key{" "}
            <span className="font-mono text-[#111111]">
              {idempotencyReference}
            </span>
            .
          </p>
        </div>

        <div className="flex flex-col gap-2 sm:flex-row sm:shrink-0">
          <button
            type="button"
            disabled={!isAuthenticated || isApproving || isRejecting}
            onClick={() => setRejectOpen(true)}
            className="w-full sm:w-auto border border-[#D8D8D8] bg-white px-4 py-2.5 text-xs font-medium text-[#111111] hover:border-[#111111] disabled:opacity-50"
          >
            Reject recovery
          </button>
          <button
            type="button"
            disabled={
              !isAuthenticated ||
              isApproving ||
              isRejecting ||
              approvalBlockedByPrecheck
            }
            onClick={() => setApproveOpen(true)}
            className="w-full sm:w-auto border border-[#111111] bg-[#111111] px-5 py-2.5 text-xs font-medium text-white hover:bg-[#111111]/90 disabled:opacity-50"
          >
            Approve recovery
          </button>
        </div>
      </div>

      {visibleChecks.length > 0 ? (
        <div className="mt-4 border border-[#D8D8D8] bg-[#F7F7F7]">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#D8D8D8] px-4 py-2.5">
            <span className="text-[11px] font-medium uppercase tracking-wider text-[#111111]">
              Pre-execution safety validations
            </span>
            <span className="font-mono text-[11px] text-[#111111]">
              Overall: {prechecks?.overall_status}
            </span>
          </div>
          <div className="divide-y divide-[#D8D8D8] bg-white">
            {visibleChecks.map((check) => (
              <div
                key={check.check_id}
                className="flex flex-col gap-1 px-4 py-2.5 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="min-w-0">
                  <p className="text-xs font-medium text-[#111111]">
                    {check.name}
                    {check.mandatory ? (
                      <span className="ml-1.5 font-mono text-[10px] text-[#777777]">
                        (mandatory)
                      </span>
                    ) : null}
                  </p>
                  <p className="text-[11px] text-[#777777]">{check.reason}</p>
                </div>
                <span
                  className={`shrink-0 self-start border px-2 py-0.5 font-mono text-[10px] sm:self-center ${
                    check.status === "PASS"
                      ? "border-[#111111] bg-[#111111] text-white"
                      : check.status === "FAIL"
                        ? "border-[#111111] bg-white font-semibold text-[#111111]"
                        : "border-[#D8D8D8] bg-[#F7F7F7] text-[#777777]"
                  }`}
                >
                  {check.status}
                </span>
              </div>
            ))}
          </div>
          {approvalBlockedByPrecheck ? (
            <div className="border-t border-[#D8D8D8] bg-[#F7F7F7] px-4 py-2.5 text-xs text-[#111111]">
              Approval is blocked because one or more mandatory safety
              validations failed. Execution also re-validates all checks.
            </div>
          ) : null}
        </div>
      ) : null}

      {!isAuthenticated ? (
        <p className="mt-3 text-xs text-[#777777]">
          Sign in to authorize or reject recovery operations.
        </p>
      ) : null}

      {actionError ? (
        <div className="mt-4 border border-[#111111] bg-[#F7F7F7] p-3 text-xs text-[#111111]">
          {actionError}
        </div>
      ) : null}

      <ConfirmDialog
        open={approveOpen}
        onOpenChange={setApproveOpen}
        title="Approve recovery plan"
        description="Confirming records your operator authorization on the backend. Execution requires a separate explicit step."
        confirmLabel="Confirm approval"
        isSubmitting={isApproving}
        onConfirm={() => {
          onApprove(note.trim() || undefined);
          setApproveOpen(false);
        }}
      >
        <label
          htmlFor="approval-note"
          className="block text-[11px] font-medium uppercase tracking-wider text-[#777777]"
        >
          Audit note (optional)
        </label>
        <input
          id="approval-note"
          type="text"
          value={note}
          onChange={(e) => setNote(e.target.value)}
          placeholder="Verified against provider dashboard"
          className="mt-1.5 w-full border border-[#D8D8D8] bg-white px-3 py-2 text-xs text-[#111111] focus:border-[#111111] focus:outline-none"
        />
      </ConfirmDialog>

      <ConfirmDialog
        open={rejectOpen}
        onOpenChange={setRejectOpen}
        title="Reject recovery plan"
        description="Rejecting marks this incident as rejected and prevents automated execution."
        confirmLabel="Confirm rejection"
        isSubmitting={isRejecting}
        onConfirm={handleConfirmReject}
      >
        <label
          htmlFor="rejection-reason"
          className="block text-[11px] font-medium uppercase tracking-wider text-[#777777]"
        >
          Rejection reason
        </label>
        <textarea
          id="rejection-reason"
          rows={3}
          value={rejectReason}
          onChange={(e) => setRejectReason(e.target.value)}
          placeholder="Specify why this recovery should not proceed..."
          className="mt-1.5 w-full border border-[#D8D8D8] bg-white px-3 py-2 text-xs text-[#111111] focus:border-[#111111] focus:outline-none"
        />
        {rejectValidation ? (
          <p className="mt-1.5 text-xs text-[#111111]">{rejectValidation}</p>
        ) : null}
      </ConfirmDialog>
    </section>
  );
}
