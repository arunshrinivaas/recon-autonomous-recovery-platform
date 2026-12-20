import { VerificationSummary } from "@/components/transactions/VerificationSummary";
import { StatusLabel } from "@/components/ui/StatusLabel";
import { formatCurrency, formatTimestamp } from "@/lib/utils";
import type { TransactionRecord } from "@/types/recon";

export function TransactionDetails({
  transaction,
  showVerificationSummary = false,
}: {
  transaction: TransactionRecord;
  showVerificationSummary?: boolean;
}) {
  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="border border-[#D8D8D8] bg-white p-6">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
          <div>
            <p className="text-[11px] font-medium uppercase tracking-[0.12em] text-[#777777]">
              Transaction Reference
            </p>
            <h1 className="mt-1 font-mono text-2xl font-medium tracking-tight text-[#111111]">
              {transaction.transaction_reference}
            </h1>
            <p className="mt-1 text-xs text-[#777777]">
              {transaction.issue_type} · Detected{" "}
              <span className="font-mono tabular-nums">
                {formatTimestamp(transaction.detection_time)}
              </span>
            </p>
          </div>

          <div className="flex flex-col items-start gap-2 sm:items-end">
            <p className="font-mono text-2xl font-medium text-[#111111] tabular-nums">
              {formatCurrency(transaction.amount, transaction.currency)}{" "}
              <span className="text-sm text-[#777777]">
                {transaction.currency}
              </span>
            </p>
            <StatusLabel status={transaction.incident_status} />
          </div>
        </div>
      </div>

      {showVerificationSummary ? (
        <VerificationSummary summary={transaction.verification_summary} />
      ) : null}
    </div>
  );
}
