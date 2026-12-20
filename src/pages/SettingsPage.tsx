import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { reconApi, resetDemoState } from "@/api/client";
import { AppShell } from "@/components/layout/AppShell";
import { useRecon } from "@/context/ReconContext";

export function SettingsPage() {
  const queryClient = useQueryClient();
  const { session, demoMode, setDemoMode, signOut } = useRecon();
  const opts = { token: session?.token ?? null, demoMode };
  const [profile, setProfile] = useState<"DEVELOPMENT" | "DEMONSTRATION" | "STRESS">("DEVELOPMENT");
  const [activeJobId, setActiveJobId] = useState<string | null>(null);

  const healthQuery = useQuery({
    queryKey: ["system-health", demoMode, session?.token],
    queryFn: () => reconApi.getSystemHealth(opts),
  });

  const syntheticGenMutation = useMutation({
    mutationFn: () => reconApi.generateSynthetic(profile, opts),
    onSuccess: (res) => {
      setActiveJobId(res.job_id);
    },
  });

  const jobStatusQuery = useQuery({
    queryKey: ["synthetic-job", activeJobId],
    queryFn: () => reconApi.getSyntheticStatus(activeJobId!, opts),
    enabled: Boolean(activeJobId),
    refetchInterval: (query) =>
      query.state.data?.status === "RUNNING" ? 1000 : false,
  });

  useEffect(() => {
    if (jobStatusQuery.data?.status === "COMPLETED") {
      void queryClient.invalidateQueries();
    }
  }, [jobStatusQuery.data?.status, queryClient]);

  const resetMutation = useMutation({
    mutationFn: () => reconApi.resetSynthetic(opts),
    onSuccess: async () => {
      setActiveJobId(null);
      await queryClient.invalidateQueries();
    },
  });

  const handleToggleDemo = async () => {
    setDemoMode(!demoMode);
    await queryClient.invalidateQueries();
  };

  const handleResetDemo = async () => {
    resetDemoState();
    await queryClient.invalidateQueries();
  };

  return (
    <AppShell title="Settings">
      <div className="mb-8">
        <h1 className="font-serif text-3xl tracking-tight text-[#111111]">
          Settings
        </h1>
        <p className="mt-1 text-xs text-[#777777]">
          Operator session, backend connection, and environment controls.
        </p>
      </div>

      <div className="space-y-6">
        {/* User Profile */}
        <section className="border border-[#D8D8D8] bg-white">
          <div className="border-b border-[#D8D8D8] bg-[#F7F7F7] px-5 py-3">
            <h2 className="text-xs font-medium uppercase tracking-[0.12em] text-[#111111]">
              User profile
            </h2>
          </div>
          <div className="p-5">
            {session ? (
              <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
                <div className="space-y-1">
                  <p className="text-sm font-medium text-[#111111]">
                    {session.user.name}
                  </p>
                  <p className="font-mono text-xs text-[#777777]">
                    {session.user.email}
                  </p>
                  <p className="text-xs text-[#777777]">{session.user.role}</p>
                </div>
                <button
                  type="button"
                  onClick={signOut}
                  className="w-full sm:w-auto border border-[#D8D8D8] bg-white px-4 py-2 text-xs font-medium text-[#111111] hover:border-[#111111]"
                >
                  Sign out
                </button>
              </div>
            ) : (
              <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <p className="text-xs text-[#777777]">
                  No active operator session. Sign in to authorize recovery
                  operations.
                </p>
                <Link
                  to="/signin"
                  className="inline-block border border-[#111111] bg-[#111111] px-4 py-2 text-center text-xs font-medium text-white"
                >
                  Sign in
                </Link>
              </div>
            )}
          </div>
        </section>

        {/* Environment Mode */}
        <section className="border border-[#D8D8D8] bg-white">
          <div className="border-b border-[#D8D8D8] bg-[#F7F7F7] px-5 py-3">
            <h2 className="text-xs font-medium uppercase tracking-[0.12em] text-[#111111]">
              Environment
            </h2>
          </div>
          <div className="divide-y divide-[#D8D8D8]">
            <div className="flex flex-col gap-4 p-5 sm:flex-row sm:items-center sm:justify-between">
              <div>
                <p className="text-sm font-medium text-[#111111]">
                  Demonstration mode
                </p>
                <p className="mt-1 text-xs leading-relaxed text-[#777777]">
                  When enabled, RECON uses clearly labelled simulated
                  transactions instead of live FastAPI endpoints.
                </p>
              </div>
              <button
                type="button"
                onClick={() => void handleToggleDemo()}
                className="w-full sm:w-auto shrink-0 border border-[#111111] bg-white px-4 py-2 text-xs font-medium text-[#111111] hover:bg-[#111111] hover:text-white"
              >
                {demoMode ? "Disable demo mode" : "Enable demo mode"}
              </button>
            </div>

            {demoMode ? (
              <div className="flex flex-col gap-4 p-5 sm:flex-row sm:items-center sm:justify-between">
                <div>
                  <p className="text-sm font-medium text-[#111111]">
                    Reset demonstration dataset
                  </p>
                  <p className="mt-1 text-xs text-[#777777]">
                    Restore the sample discrepancies to their initial state.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => void handleResetDemo()}
                  className="w-full sm:w-auto shrink-0 border border-[#D8D8D8] bg-[#F7F7F7] px-4 py-2 text-xs font-medium text-[#111111] hover:border-[#111111]"
                >
                  Reset demo data
                </button>
              </div>
            ) : null}

            <div className="p-5 space-y-2">
              <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
                Runtime & API Endpoint
              </p>
              <p className="font-mono text-xs text-[#111111]">
                {import.meta.env.VITE_API_BASE_URL ||
                  (typeof window !== "undefined" ? `${window.location.origin}/api` : "/api")}
              </p>
              {healthQuery.data ? (
                <p className="text-xs text-[#777777]">
                  Environment: {healthQuery.data.environment} · Database:{" "}
                  {healthQuery.data.database_mode || "SQLITE"} · Event bus:{" "}
                  {healthQuery.data.kafka_mode === "SIMULATED_SQLITE"
                    ? "Simulated"
                    : "Apache Kafka"}
                </p>
              ) : null}
            </div>
          </div>
        </section>

        {!demoMode ? (
          <section className="border border-[#D8D8D8] bg-white">
            <div className="border-b border-[#D8D8D8] bg-[#F7F7F7] px-5 py-3">
              <h2 className="text-xs font-medium uppercase tracking-[0.12em] text-[#111111]">
                Simulation & synthetic data (admin)
              </h2>
            </div>
            <div className="flex flex-col gap-4 p-5 sm:flex-row sm:items-center sm:justify-between">
              <div>
                <p className="text-sm font-medium text-[#111111]">
                  Generate synthetic transaction dataset
                </p>
                <p className="mt-1 text-xs text-[#777777]">
                  Populate isolated synthetic Indian e-commerce records for load
                  testing or demonstrations.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <select
                  aria-label="Synthetic dataset profile"
                  value={profile}
                  onChange={(e) =>
                    setProfile(
                      e.target.value as "DEVELOPMENT" | "DEMONSTRATION" | "STRESS"
                    )
                  }
                  className="border border-[#D8D8D8] bg-white px-2.5 py-1.5 text-xs font-medium text-[#111111] focus:border-[#111111] focus:outline-none"
                >
                  <option value="DEVELOPMENT">DEVELOPMENT (10k)</option>
                  <option value="DEMONSTRATION">DEMONSTRATION (100k)</option>
                  <option value="STRESS">STRESS (1M)</option>
                </select>
                <button
                  type="button"
                  disabled={
                    syntheticGenMutation.isPending ||
                    jobStatusQuery.data?.status === "RUNNING"
                  }
                  onClick={() => syntheticGenMutation.mutate()}
                  className="border border-[#111111] bg-[#111111] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#111111]/90 disabled:opacity-50"
                >
                  {jobStatusQuery.data?.status === "RUNNING"
                    ? `Generating (${jobStatusQuery.data.inserted.toLocaleString()} / ${jobStatusQuery.data.total_target.toLocaleString()})`
                    : "Generate Synthetic"}
                </button>
                <button
                  type="button"
                  disabled={resetMutation.isPending}
                  onClick={() => resetMutation.mutate()}
                  className="border border-[#D8D8D8] bg-white px-3 py-1.5 text-xs font-medium text-[#111111] hover:border-[#111111] disabled:opacity-50"
                >
                  Reset
                </button>
              </div>
            </div>
          </section>
        ) : null}
      </div>
    </AppShell>
  );
}
