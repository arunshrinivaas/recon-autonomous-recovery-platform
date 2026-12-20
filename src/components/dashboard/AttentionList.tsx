import { TransactionRow } from "@/components/transactions/TransactionRow";
import { EmptyState } from "@/components/ui/StatePanels";
import type { TransactionRecord } from "@/types/recon";

export function AttentionList({
  transactions,
}: {
  transactions: TransactionRecord[];
}) {
  return (
    <section aria-labelledby="requires-attention-heading" className="mt-8">
      <div className="flex items-center justify-between border-b border-[#D8D8D8] pb-3">
        <h2
          id="requires-attention-heading"
          className="text-sm font-medium text-[#111111]"
        >
          Requires attention
        </h2>
        <span className="font-mono text-xs text-[#777777] tabular-nums">
          {transactions.length}
        </span>
      </div>

      {transactions.length === 0 ? (
        <div className="mt-4">
          <EmptyState
            title="No discrepancies requiring attention"
            description="All monitored transactions are currently reconciled across payment providers and commerce records."
          />
        </div>
      ) : (
        <div className="mt-4 border border-[#D8D8D8] bg-white">
          {/* Desktop header */}
          <div className="hidden xl:grid xl:grid-cols-[minmax(130px,1.4fr)_minmax(96px,1fr)_88px_88px_minmax(140px,1.5fr)_124px_84px] xl:gap-3 border-b border-[#D8D8D8] bg-[#F7F7F7] px-4 py-2.5 text-[11px] font-medium uppercase tracking-wider text-[#777777]">
            <div>Reference</div>
            <div>Amount</div>
            <div>Payment</div>
            <div>Order</div>
            <div>Issue type</div>
            <div>Detected</div>
            <div className="text-right">Action</div>
          </div>

          <div className="divide-y divide-[#D8D8D8]">
            {transactions.map((txn) => (
              <TransactionRow key={txn.id} transaction={txn} />
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
