import { useQuery } from "@tanstack/react-query";
import { reconApi } from "@/api/client";
import { AttentionList } from "@/components/dashboard/AttentionList";
import { OnboardingGuide } from "@/components/dashboard/OnboardingGuide";
import { OverviewMetrics } from "@/components/dashboard/OverviewMetrics";
import { RecentActivity } from "@/components/dashboard/RecentActivity";
import { AppShell } from "@/components/layout/AppShell";
import { ErrorState, LoadingState } from "@/components/ui/StatePanels";
import { useRecon } from "@/context/ReconContext";

export function OverviewPage() {
  const { session, demoMode, setDemoMode } = useRecon();
  const opts = { token: session?.token ?? null, demoMode };

  const { data, isLoading, isError, error, refetch, isFetching } = useQuery({
    queryKey: ["overview", demoMode, session?.token],
    queryFn: () => reconApi.getOverview(opts),
  });

  const healthQuery = useQuery({
    queryKey: ["system-health", demoMode, session?.token],
    queryFn: () => reconApi.getSystemHealth(opts),
  });

  return (
    <AppShell
      title="Overview"
      onRefresh={() => {
        void refetch();
        void healthQuery.refetch();
      }}
      isRefreshing={isFetching}
    >
      <div className="mb-8">
        <h1 className="font-serif text-3xl tracking-tight text-[#111111] sm:text-4xl">
          Your transactions. Under control.
        </h1>
        <p className="mt-1 text-xs text-[#777777]">
          Live operational summary of monitored transactions, open incidents, and verified recoveries.
        </p>
      </div>

      {/* Compact System Health Strip */}
      <OnboardingGuide operatorKey={session?.user?.email || (demoMode ? "demo" : "anonymous")} />

      {healthQuery.data ? (
        <div className="mb-6 grid grid-cols-1 gap-px border border-[#D8D8D8] bg-[#D8D8D8] sm:grid-cols-2 lg:grid-cols-4 text-xs">
          <div className="bg-[#F7F7F7] px-4 py-3">
            <span className="block text-[10px] uppercase tracking-wider text-[#777777]">
              Database
            </span>
            <span className="mt-0.5 block font-medium text-[#111111]">
              {healthQuery.data.database_health === "HEALTHY"
                ? "Operational database healthy"
                : "Database unavailable"}
            </span>
          </div>
          <div className="bg-[#F7F7F7] px-4 py-3">
            <span className="block text-[10px] uppercase tracking-wider text-[#777777]">
              Event stream
            </span>
            <span className="mt-0.5 block font-medium text-[#111111]">
              {healthQuery.data.kafka_mode === "SIMULATED_SQLITE"
                ? "Simulated local event stream"
                : healthQuery.data.kafka_health === "HEALTHY"
                  ? `Event stream healthy (${healthQuery.data.consumers?.filter((c) => c.healthy).length ?? 0}/${healthQuery.data.consumers?.length ?? 0} groups)`
                  : `Event stream ${String(healthQuery.data.kafka_health || "degraded").toLowerCase()}`}
            </span>
          </div>
          <div className="bg-[#F7F7F7] px-4 py-3">
            <span className="block text-[10px] uppercase tracking-wider text-[#777777]">
              Background monitoring
            </span>
            <span className="mt-0.5 block font-medium text-[#111111]">
              {healthQuery.data.worker_status === "HEALTHY" || healthQuery.data.worker_status === "RUNNING"
                ? "Operational monitoring healthy"
                : healthQuery.data.worker_status === "STARTING"
                  ? "Monitoring starting"
                  : healthQuery.data.worker_status === "STALE"
                    ? "Monitoring heartbeat stale"
                    : "Monitoring stopped"}
            </span>
          </div>
          <div className="bg-[#F7F7F7] px-4 py-3">
            <span className="block text-[10px] uppercase tracking-wider text-[#777777]">
              AI investigation
            </span>
            <span className="mt-0.5 block font-medium text-[#111111]">
              {healthQuery.data.ai_health?.provider_available
                ? "Live AI investigation active"
                : healthQuery.data.ai_health?.routing_enabled
                  ? "AI provider unavailable (fallback active)"
                  : "AI investigation using fallback mode"}
            </span>
          </div>
        </div>
      ) : null}

      {isLoading ? (
        <LoadingState label="Loading reconciliation overview..." />
      ) : isError ? (
        <ErrorState
          message={
            error instanceof Error
              ? error.message
              : "Failed to load overview data."
          }
          onRetry={() => void refetch()}
          showDemoOption={!demoMode}
          onEnableDemo={() => setDemoMode(true)}
        />
      ) : data ? (
        <>
          <OverviewMetrics data={data.metrics} />
          {data.metrics.synthetic_profile?.profile ? (
            <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border border-[#D8D8D8] bg-[#F7F7F7] px-4 py-2 text-[11px] font-mono text-[#111111]">
              <span>
                SYNTHETIC DATASET: {data.metrics.synthetic_profile.profile} (seed{" "}
                {data.metrics.synthetic_profile.seed})
              </span>
              <span>
                Healthy: {data.metrics.healthy_transactions?.toLocaleString() ?? 0} ·
                Investigated: {data.metrics.investigations_completed ?? 0} ·
                Verified: {data.metrics.verified_recoveries ?? 0}
              </span>
            </div>
          ) : null}
          <AttentionList transactions={data.requires_attention} />
          <RecentActivity activities={data.recent_activity} />

          {healthQuery.data && healthQuery.data.recent_deployments.length > 0 ? (
            <section className="mt-8 border border-[#D8D8D8] bg-white">
              <div className="border-b border-[#D8D8D8] bg-[#F7F7F7] px-4 py-2.5">
                <h2 className="text-xs font-medium uppercase tracking-wider text-[#777777]">
                  Recent deployments
                </h2>
              </div>
              <div className="divide-y divide-[#D8D8D8]">
                {healthQuery.data.recent_deployments.map((dep) => (
                  <div
                    key={dep.id}
                    className="flex flex-col gap-1 px-4 py-3 text-xs sm:flex-row sm:items-center sm:justify-between"
                  >
                    <div>
                      <span className="font-mono font-medium text-[#111111]">
                        {dep.service_name} {dep.version}
                      </span>{" "}
                      <span className="font-mono text-[#777777]">
                        ({dep.commit_sha})
                      </span>
                      {dep.notes ? (
                        <p className="mt-0.5 text-[#777777]">{dep.notes}</p>
                      ) : null}
                    </div>
                    <span className="font-mono text-[11px] uppercase text-[#111111]">
                      {dep.status}
                    </span>
                  </div>
                ))}
              </div>
            </section>
          ) : null}
        </>
      ) : null}
    </AppShell>
  );
}

