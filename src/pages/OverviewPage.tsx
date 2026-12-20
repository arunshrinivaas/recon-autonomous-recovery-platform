import { useQuery } from "@tanstack/react-query";
import { reconApi } from "@/api/client";
import { AttentionList } from "@/components/dashboard/AttentionList";
import { OnboardingGuide } from "@/components/dashboard/OnboardingGuide";
import { OverviewMetrics } from "@/components/dashboard/OverviewMetrics";
import { RecentActivity } from "@/components/dashboard/RecentActivity";
import { AppShell } from "@/components/layout/AppShell";
import { ErrorState, LoadingState } from "@/components/ui/StatePanels";
import { useRecon } from "@/context/ReconContext";
import { formatTimestamp } from "@/lib/utils";

export function OverviewPage() {
  const { session, demoMode, setDemoMode } = useRecon();
  const opts = { token: session?.token ?? null, demoMode };

  const { data, isLoading, isError, error, refetch, isFetching, dataUpdatedAt } =
    useQuery({
      queryKey: ["overview", demoMode, session?.token],
      queryFn: () => reconApi.getOverview(opts),
      refetchInterval: 10_000,
      refetchIntervalInBackground: false,
      retry: 1,
    });

  const healthQuery = useQuery({
    queryKey: ["system-health", demoMode, session?.token],
    queryFn: () => reconApi.getSystemHealth(opts),
    refetchInterval: 10_000,
    refetchIntervalInBackground: false,
    retry: 1,
  });

  const notificationsQuery = useQuery({
    queryKey: ["system-notifications", demoMode, session?.token],
    queryFn: () => reconApi.getSystemNotifications(opts),
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
    retry: 1,
  });

  const consumers = healthQuery.data?.consumers ?? [];
  const dlqTotal = consumers.reduce((acc, c) => acc + (c.dlq_count || 0), 0);
  const failedConsumerEvents = consumers.reduce(
    (acc, c) => acc + (c.failed_count || 0),
    0
  );
  const unhealthyConsumers = consumers.filter((c) => !c.healthy).length;

  return (
    <AppShell
      title="Overview"
      onRefresh={() => {
        void refetch();
        void healthQuery.refetch();
        void notificationsQuery.refetch();
      }}
      isRefreshing={isFetching}
    >
      <div className="mb-8">
        <h1 className="font-serif text-3xl tracking-tight text-[#111111] sm:text-4xl">
          Your transactions. Under control.
        </h1>
        <p className="mt-1 text-xs text-[#777777]">
          Live operational summary of monitored transactions, open incidents, and verified recoveries.
          {dataUpdatedAt
            ? ` · Last updated ${formatTimestamp(new Date(dataUpdatedAt).toISOString())}`
            : ""}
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
                  ? `Event stream healthy (${consumers.filter((c) => c.healthy).length}/${consumers.length} groups · DLQ ${dlqTotal})`
                  : `Event stream ${String(healthQuery.data.kafka_health || "degraded").toLowerCase()} (DLQ ${dlqTotal})`}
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

          {dlqTotal > 0 || failedConsumerEvents > 0 || unhealthyConsumers > 0 ? (
            <section
              aria-label="Operational stream warnings"
              className="mt-8 border border-[#111111] bg-[#F7F7F7] px-4 py-3 text-xs text-[#111111]"
            >
              <p className="font-medium uppercase tracking-wider text-[11px]">
                CRITICAL / WARNING — Event stream & consumer alerts
              </p>
              <p className="mt-1 text-[#777777]">
                DLQ events: <span className="font-mono text-[#111111]">{dlqTotal}</span>{" "}
                · Consumer failures:{" "}
                <span className="font-mono text-[#111111]">{failedConsumerEvents}</span>{" "}
                · Unhealthy groups:{" "}
                <span className="font-mono text-[#111111]">{unhealthyConsumers}</span>
              </p>
            </section>
          ) : null}

          {notificationsQuery.data ? (
            <section className="mt-8 border border-[#D8D8D8] bg-white">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#D8D8D8] bg-[#F7F7F7] px-4 py-2.5">
                <h2 className="text-xs font-medium uppercase tracking-wider text-[#777777]">
                  Operational notifications
                </h2>
                <span className="font-mono text-[11px] text-[#777777]">
                  {notificationsQuery.data.external_delivery_enabled
                    ? "External delivery active"
                    : "Internally recorded only (external delivery disabled)"}
                </span>
              </div>
              {notificationsQuery.data.items.length === 0 ? (
                <div className="px-4 py-3 text-xs text-[#777777]">
                  No operational notifications recorded.
                </div>
              ) : (
                <div className="divide-y divide-[#D8D8D8]">
                  {notificationsQuery.data.items.slice(0, 5).map((n) => {
                    const upper = n.notification_type.toUpperCase();
                    const level =
                      upper.includes("FAILED") || upper.includes("REJECTED")
                        ? "CRITICAL"
                        : upper.includes("DETECTED") || upper.includes("WARNING")
                          ? "WARNING"
                          : "INFO";
                    return (
                      <div
                        key={n.id}
                        className="flex flex-col gap-1 px-4 py-2.5 text-xs sm:flex-row sm:items-center sm:justify-between"
                      >
                        <div className="min-w-0">
                          <span className="mr-2 border border-[#D8D8D8] bg-[#F7F7F7] px-1.5 py-0.5 font-mono text-[10px] text-[#111111]">
                            {level}
                          </span>
                          <span className="text-[#111111]">{n.message}</span>
                          <span className="ml-2 font-mono text-[11px] text-[#777777]">
                            ({n.target_entity_id})
                          </span>
                        </div>
                        <span className="shrink-0 font-mono text-[11px] text-[#777777] tabular-nums">
                          {formatTimestamp(n.created_at)}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          ) : null}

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

