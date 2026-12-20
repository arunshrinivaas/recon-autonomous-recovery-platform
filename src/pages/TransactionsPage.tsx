import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { reconApi } from "@/api/client";
import { AppShell } from "@/components/layout/AppShell";
import { TransactionRow } from "@/components/transactions/TransactionRow";
import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "@/components/ui/StatePanels";
import { useRecon } from "@/context/ReconContext";
import { cn, formatTimestamp } from "@/lib/utils";
import type { IncidentStatus } from "@/types/recon";

const FILTERS: { label: string; value: "all" | IncidentStatus }[] = [
  { label: "All", value: "all" },
  { label: "Requires attention", value: "requires_attention" },
  { label: "Awaiting approval", value: "awaiting_approval" },
  { label: "Pending confirmation", value: "pending_confirmation" },
  { label: "Awaiting verification", value: "awaiting_verification" },
  { label: "Manual intervention", value: "manual_intervention" },
  { label: "Failed", value: "failed" },
  { label: "Recovered", value: "recovered" },
  { label: "Rejected", value: "rejected" },
];

export function TransactionsPage() {
  const { session, demoMode, setDemoMode } = useRecon();
  const [searchParams] = useSearchParams();
  const initialStatus = searchParams.get("status");
  const [filter, setFilter] = useState<"all" | IncidentStatus>(
    initialStatus && FILTERS.some((f) => f.value === initialStatus)
      ? (initialStatus as IncidentStatus)
      : "all"
  );

  useEffect(() => {
    if (initialStatus && FILTERS.some((f) => f.value === initialStatus)) {
      setFilter(initialStatus as IncidentStatus);
    } else if (!initialStatus) {
      setFilter("all");
    }
  }, [initialStatus]);

  const { data, isLoading, isError, error, refetch, isFetching, dataUpdatedAt } =
    useQuery({
      queryKey: ["transactions", demoMode, session?.token],
      queryFn: () =>
        reconApi.getTransactions({ token: session?.token ?? null, demoMode }),
      refetchInterval: 10_000,
      refetchIntervalInBackground: false,
      retry: 1,
    });

  const filtered = useMemo(() => {
    if (!data) return [];
    if (filter === "all") return data;
    return data.filter((t) => t.incident_status === filter);
  }, [data, filter]);

  return (
    <AppShell
      title="Transactions"
      onRefresh={() => void refetch()}
      isRefreshing={isFetching}
    >
      <div className="mb-6 flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="font-serif text-3xl tracking-tight text-[#111111]">
            Transactions
          </h1>
          <p className="mt-1 text-xs text-[#777777]">
            Inspect reconciliation discrepancies and recovery states.
            {dataUpdatedAt
              ? ` · Last updated ${formatTimestamp(new Date(dataUpdatedAt).toISOString())}`
              : ""}
          </p>
        </div>

        <div className="flex flex-wrap gap-1.5">
          {FILTERS.map((item) => (
            <button
              key={item.value}
              type="button"
              onClick={() => setFilter(item.value)}
              className={cn(
                "border px-2.5 py-1 text-[11px] font-medium transition-colors",
                filter === item.value
                  ? "border-[#111111] bg-[#111111] text-white"
                  : "border-[#D8D8D8] bg-white text-[#777777] hover:border-[#111111] hover:text-[#111111]"
              )}
            >
              {item.label}
            </button>
          ))}
        </div>
      </div>

      {isLoading ? (
        <LoadingState label="Loading transactions..." />
      ) : isError ? (
        <ErrorState
          message={
            error instanceof Error
              ? error.message
              : "Failed to load transactions."
          }
          onRetry={() => void refetch()}
          showDemoOption={!demoMode}
          onEnableDemo={() => setDemoMode(true)}
        />
      ) : filtered.length === 0 ? (
        <EmptyState
          title="No transactions match this filter"
          description="Select another status filter or refresh to check for newly detected discrepancies."
        />
      ) : (
        <div className="border border-[#D8D8D8] bg-white">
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
            {filtered.map((txn) => (
              <TransactionRow key={txn.id} transaction={txn} />
            ))}
          </div>
        </div>
      )}
    </AppShell>
  );
}
