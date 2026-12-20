import { ArrowUpRight } from "lucide-react";
import { Link } from "react-router-dom";
import { StatusLabel } from "@/components/ui/StatusLabel";
import { formatCurrency, formatTimestamp } from "@/lib/utils";
import type { TransactionRecord } from "@/types/recon";

export function TransactionRow({
  transaction,
}: {
  transaction: TransactionRecord;
}) {
  return (
    <div className="px-4 py-3.5 transition-colors hover:bg-[#F7F7F7]/60">
      {/* Desktop row */}
      <div className="hidden xl:grid xl:grid-cols-[minmax(130px,1.4fr)_minmax(96px,1fr)_88px_88px_minmax(140px,1.5fr)_124px_84px] xl:items-center xl:gap-3">
        <div className="min-w-0">
          <p className="font-mono text-xs font-medium text-[#111111] truncate">
            {transaction.transaction_reference}
          </p>
          <div className="mt-1 flex flex-wrap items-center gap-1.5">
            <StatusLabel status={transaction.incident_status} />
            {transaction.data_origin === "DEMO_SHOWCASE" ? (
              <span className="border border-[#111111] bg-[#F7F7F7] px-1.5 py-0.5 font-mono text-[10px] font-medium text-[#111111]">
                DEMO SHOWCASE
              </span>
            ) : null}
          </div>
        </div>
        <div className="font-mono text-xs font-medium text-[#111111] tabular-nums whitespace-nowrap">
          {formatCurrency(transaction.amount, transaction.currency)}{" "}
          <span className="text-[#777777]">{transaction.currency}</span>
        </div>
        <div className="text-xs text-[#111111] whitespace-nowrap">
          {transaction.payment_status}
        </div>
        <div className="text-xs text-[#777777] whitespace-nowrap">
          {transaction.order_status}
        </div>
        <div className="text-xs text-[#111111] truncate" title={transaction.issue_type}>
          {transaction.issue_type}
        </div>
        <div className="font-mono text-[11px] text-[#777777] tabular-nums whitespace-nowrap">
          {formatTimestamp(transaction.detection_time)}
        </div>
        <div className="flex justify-end">
          <Link
            to={`/app/transactions/${transaction.id}`}
            className="inline-flex items-center gap-1 border border-[#111111] bg-white px-2.5 py-1 text-[11px] font-medium text-[#111111] hover:bg-[#111111] hover:text-white transition-colors"
          >
            <span>Review</span>
            <ArrowUpRight className="h-3 w-3" />
          </Link>
        </div>
      </div>

      {/* Mobile / Tablet stacked card */}
      <div className="flex flex-col gap-3 xl:hidden">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <p className="font-mono text-xs font-medium text-[#111111]">
              {transaction.transaction_reference}
            </p>
            <p className="mt-0.5 text-xs text-[#777777]">
              {transaction.issue_type}
            </p>
          </div>
          <p className="font-mono text-xs font-medium text-[#111111] tabular-nums shrink-0">
            {formatCurrency(transaction.amount, transaction.currency)}
          </p>
        </div>

        <div className="grid grid-cols-3 gap-2 border-t border-[#D8D8D8] pt-2.5 text-[11px]">
          <div>
            <span className="block text-[#777777]">Payment</span>
            <span className="font-medium text-[#111111]">
              {transaction.payment_status}
            </span>
          </div>
          <div>
            <span className="block text-[#777777]">Order</span>
            <span className="font-medium text-[#111111]">
              {transaction.order_status}
            </span>
          </div>
          <div>
            <span className="block text-[#777777]">Detected</span>
            <span className="font-mono text-[#111111] tabular-nums">
              {formatTimestamp(transaction.detection_time)}
            </span>
          </div>
        </div>

        <div className="flex items-center justify-between gap-3 pt-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <StatusLabel status={transaction.incident_status} />
            {transaction.data_origin === "DEMO_SHOWCASE" ? (
              <span className="border border-[#111111] bg-[#F7F7F7] px-1.5 py-0.5 font-mono text-[10px] font-medium text-[#111111]">
                DEMO SHOWCASE
              </span>
            ) : null}
          </div>
          <Link
            to={`/app/transactions/${transaction.id}`}
            className="inline-flex items-center gap-1 border border-[#111111] bg-[#111111] px-3 py-1.5 text-xs font-medium text-white"
          >
            <span>Review</span>
            <ArrowUpRight className="h-3.5 w-3.5" />
          </Link>
        </div>
      </div>
    </div>
  );
}
