import { StatusLabel } from "@/components/ui/StatusLabel";
import type { VerificationSummary as VerificationSummaryType } from "@/types/recon";

export function VerificationSummary({
  summary,
}: {
  summary: VerificationSummaryType;
}) {
  const checks = [
    {
      label: "Payment provider verification",
      check: summary.payment_provider_verification,
    },
    {
      label: "Order database verification",
      check: summary.order_database_verification,
    },
    {
      label: "Duplicate transaction check",
      check: summary.duplicate_transaction_check,
    },
    {
      label: "Amount and currency matching",
      check: summary.amount_currency_matching,
    },
    {
      label: "Settlement status",
      check: summary.settlement_status,
    },
  ];

  return (
    <section aria-labelledby="verification-summary-heading">
      <h2
        id="verification-summary-heading"
        className="text-xs font-medium uppercase tracking-[0.12em] text-[#777777]"
      >
        Verification summary
      </h2>
      <div className="mt-3 border border-[#D8D8D8] bg-white divide-y divide-[#D8D8D8]">
        {checks.map((item) => (
          <div
            key={item.label}
            className="flex flex-col gap-2 px-5 py-3.5 sm:flex-row sm:items-center sm:justify-between"
          >
            <div className="min-w-0">
              <p className="text-xs font-medium text-[#111111]">
                {item.label}
              </p>
              <p className="mt-0.5 text-xs text-[#777777]">
                {item.check.detail}
              </p>
            </div>
            <div className="shrink-0">
              <StatusLabel status={item.check.status} />
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
