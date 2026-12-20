import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { reconApi } from "@/api/client";
import { AppShell } from "@/components/layout/AppShell";
import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "@/components/ui/StatePanels";
import { StatusLabel } from "@/components/ui/StatusLabel";
import { useRecon } from "@/context/ReconContext";
import { cn, formatTimestamp } from "@/lib/utils";
import type { RecoveryActivityStatus } from "@/types/recon";

const STATUS_TABS: { label: string; value: "all" | RecoveryActivityStatus }[] = [
  { label: "All", value: "all" },
  { label: "Pending", value: "pending" },
  { label: "Approved", value: "approved" },
  { label: "Executing", value: "executing" },
  { label: "Pending confirmation", value: "pending_confirmation" },
  { label: "Awaiting verification", value: "awaiting_verification" },
  { label: "Manual intervention", value: "manual_intervention" },
  { label: "Recovered", value: "recovered" },
  { label: "Failed", value: "failed" },
  { label: "Rejected", value: "rejected" },
];

export function RecoveryActivityPage() {
  const { session, demoMode, setDemoMode } = useRecon();
  const [statusFilter, setStatusFilter] = useState<
    "all" | RecoveryActivityStatus
  >("all");

  const { data, isLoading, isError, error, refetch, isFetching } = useQuery({
    queryKey: ["recoveries", demoMode, session?.token],
    queryFn: () =>
      reconApi.getRecoveries({ token: session?.token ?? null, demoMode }),
  });

  const filtered = useMemo(() => {
    if (!data) return [];
    if (statusFilter === "all") return data;
    return data.filter((a) => a.status === statusFilter);
  }, [data, statusFilter]);

  return (
    <AppShell
      title="Recovery Activity"
      onRefresh={() => void refetch()}
      isRefreshing={isFetching}
    >
      <div className="mb-6 flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="font-serif text-3xl tracking-tight text-[#111111]">
            Recovery activity
          </h1>
          <p className="mt-1 text-xs text-[#777777]">
            Audit log of recovery operations, verification outcomes, and
            operator confirmations.
          </p>
        </div>

        <div className="flex flex-wrap gap-1.5">
          {STATUS_TABS.map((tab) => (
            <button
              key={tab.value}
              type="button"
              onClick={() => setStatusFilter(tab.value)}
              className={cn(
                "border px-2.5 py-1 text-[11px] font-medium transition-colors",
                statusFilter === tab.value
                  ? "border-[#111111] bg-[#111111] text-white"
                  : "border-[#D8D8D8] bg-white text-[#777777] hover:border-[#111111] hover:text-[#111111]"
              )}
            >
              {tab.label}
            </button>
          ))}
        </div>
      </div>

      {isLoading ? (
        <LoadingState label="Loading recovery activity..." />
      ) : isError ? (
        <ErrorState
          message={
            error instanceof Error
              ? error.message
              : "Failed to load recovery activity."
          }
          onRetry={() => void refetch()}
          showDemoOption={!demoMode}
          onEnableDemo={() => setDemoMode(true)}
        />
      ) : filtered.length === 0 ? (
        <EmptyState
          title="No recovery operations recorded"
          description="Operations matching the selected state will appear here as they are approved and executed."
        />
      ) : (
        <div className="border border-[#D8D8D8] bg-white">
          {/* Desktop header */}
          <div className="hidden lg:grid lg:grid-cols-12 lg:gap-3 border-b border-[#D8D8D8] bg-[#F7F7F7] px-4 py-2.5 text-[11px] font-medium uppercase tracking-wider text-[#777777]">
            <div className="col-span-2">Transaction</div>
            <div className="col-span-2">Recovery ref</div>
            <div className="col-span-3">Operation performed</div>
            <div className="col-span-2">Executed</div>
            <div className="col-span-2">Verification</div>
            <div className="col-span-1 text-right">Confirm</div>
          </div>

          <div className="divide-y divide-[#D8D8D8]">
            {filtered.map((item) => (
              <div key={item.id} className="px-4 py-3.5">
                {/* Desktop row */}
                <div className="hidden lg:grid lg:grid-cols-12 lg:items-center lg:gap-3">
                  <div className="col-span-2 min-w-0">
                    <Link
                      to={`/app/transactions/${item.transaction_id}`}
                      className="font-mono text-xs font-medium text-[#111111] hover:underline"
                    >
                      {item.transaction_reference}
                    </Link>
                    <div className="mt-1">
                      <StatusLabel status={item.status} />
                    </div>
                  </div>
                  <div className="col-span-2 font-mono text-xs text-[#111111] truncate">
                    {item.recovery_reference}
                  </div>
                  <div className="col-span-3 text-xs text-[#111111] truncate">
                    {item.operation_performed}
                  </div>
                  <div className="col-span-2 font-mono text-[11px] text-[#777777] tabular-nums">
                    {formatTimestamp(item.execution_timestamp)}
                  </div>
                  <div className="col-span-2 text-xs text-[#777777] truncate">
                    {item.verification_result}
                  </div>
                  <div className="col-span-1 flex justify-end">
                    <StatusLabel status={item.user_confirmation_status} />
                  </div>
                </div>

                {/* Mobile / Tablet stacked card */}
                <div className="flex flex-col gap-2.5 lg:hidden">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <Link
                        to={`/app/transactions/${item.transaction_id}`}
                        className="font-mono text-xs font-medium text-[#111111] underline"
                      >
                        {item.transaction_reference}
                      </Link>
                      <p className="mt-0.5 font-mono text-[11px] text-[#777777]">
                        {item.recovery_reference}
                      </p>
                    </div>
                    <StatusLabel status={item.status} />
                  </div>
                  <p className="text-xs text-[#111111]">
                    {item.operation_performed}
                  </p>
                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[#D8D8D8] pt-2 text-[11px] text-[#777777]">
                    <span className="font-mono tabular-nums">
                      {formatTimestamp(item.execution_timestamp)}
                    </span>
                    <StatusLabel status={item.user_confirmation_status} />
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </AppShell>
  );
}
