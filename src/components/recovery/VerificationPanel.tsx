import { Check } from "lucide-react";
import { useState } from "react";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { formatTimestamp } from "@/lib/utils";
import type { IncidentStatus, ManualVerificationState } from "@/types/recon";

interface VerificationPanelProps {
  incidentStatus: IncidentStatus;
  verification: ManualVerificationState;
  isSubmitting: boolean;
  error: string | null;
  onConfirmClose: (payload: {
    payment_provider_confirmed: boolean;
    commerce_system_confirmed: boolean;
  }) => void;
}

export function VerificationPanel({
  incidentStatus,
  verification,
  isSubmitting,
  error,
  onConfirmClose,
}: VerificationPanelProps) {
  const [providerChecked, setProviderChecked] = useState(
    verification.payment_provider_confirmed
  );
  const [commerceChecked, setCommerceChecked] = useState(
    verification.commerce_system_confirmed
  );
  const [dialogOpen, setDialogOpen] = useState(false);

  const isClosed = incidentStatus === "recovered" && verification.closed_at !== null;
  const bothChecked = providerChecked && commerceChecked;

  return (
    <section
      aria-labelledby="manual-verification-heading"
      className="border border-[#D8D8D8] bg-white p-5"
    >
      <div className="flex flex-col gap-1 border-b border-[#D8D8D8] pb-4">
        <h2
          id="manual-verification-heading"
          className="text-sm font-medium text-[#111111]"
        >
          Manual verification required before closure
        </h2>
        <p className="text-xs text-[#777777]">
          This incident will not be marked fully closed until both
          confirmations are recorded by the backend.
        </p>
      </div>

      {isClosed ? (
        <div className="mt-4 flex items-start gap-3 border border-[#111111] bg-[#F7F7F7] p-4">
          <Check className="mt-0.5 h-4 w-4 shrink-0 text-[#111111]" />
          <div className="text-xs">
            <p className="font-medium text-[#111111]">
              Incident verified and closed
            </p>
            <p className="mt-1 text-[#777777]">
              Confirmed by{" "}
              <span className="text-[#111111]">
                {verification.confirmed_by || "Operator"}
              </span>{" "}
              at{" "}
              <span className="font-mono text-[#111111] tabular-nums">
                {formatTimestamp(verification.closed_at)}
              </span>
              .
            </p>
          </div>
        </div>
      ) : (
        <div className="mt-4 space-y-3">
          <label className="flex cursor-pointer items-start gap-3 border border-[#D8D8D8] p-3.5 hover:border-[#111111]">
            <input
              type="checkbox"
              checked={providerChecked}
              onChange={(e) => setProviderChecked(e.target.checked)}
              className="mt-0.5 h-4 w-4 accent-[#111111]"
            />
            <span className="text-xs leading-relaxed text-[#111111]">
              1. Confirm the original payment status with the payment provider.
            </span>
          </label>

          <label className="flex cursor-pointer items-start gap-3 border border-[#D8D8D8] p-3.5 hover:border-[#111111]">
            <input
              type="checkbox"
              checked={commerceChecked}
              onChange={(e) => setCommerceChecked(e.target.checked)}
              className="mt-0.5 h-4 w-4 accent-[#111111]"
            />
            <span className="text-xs leading-relaxed text-[#111111]">
              2. Confirm the recovered order and transaction reference in the
              commerce system.
            </span>
          </label>

          {error ? (
            <div className="border border-[#111111] bg-[#F7F7F7] p-3 text-xs text-[#111111]">
              {error}
            </div>
          ) : null}

          <div className="pt-2">
            <button
              type="button"
              disabled={!bothChecked || isSubmitting}
              onClick={() => setDialogOpen(true)}
              className="w-full sm:w-auto border border-[#111111] bg-[#111111] px-5 py-2.5 text-xs font-medium text-white hover:bg-[#111111]/90 disabled:opacity-40"
            >
              Confirm and close incident
            </button>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        title="Record final verification"
        description="Confirm that both the payment provider and commerce system have been manually verified. This closes the incident."
        confirmLabel="Close incident"
        isSubmitting={isSubmitting}
        onConfirm={() => {
          onConfirmClose({
            payment_provider_confirmed: providerChecked,
            commerce_system_confirmed: commerceChecked,
          });
          setDialogOpen(false);
        }}
      />
    </section>
  );
}
