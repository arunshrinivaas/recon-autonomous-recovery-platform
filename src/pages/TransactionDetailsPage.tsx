import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ChevronDown, ChevronUp } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { reconApi } from "@/api/client";
import { AppShell } from "@/components/layout/AppShell";
import { ApprovalPanel } from "@/components/recovery/ApprovalPanel";
import { ExecutionReport } from "@/components/recovery/ExecutionReport";
import { RecoveryPlan } from "@/components/recovery/RecoveryPlan";
import { RecoveryProgression } from "@/components/recovery/RecoveryProgression";
import { VerificationPanel } from "@/components/recovery/VerificationPanel";
import { EvidencePanel } from "@/components/transactions/EvidencePanel";
import { IncidentAuditTimeline } from "@/components/transactions/IncidentAuditTimeline";
import { IncidentBriefing } from "@/components/transactions/IncidentBriefing";
import { TransactionDetails } from "@/components/transactions/TransactionDetails";
import { VerificationSummary } from "@/components/transactions/VerificationSummary";
import { ErrorState, LoadingState } from "@/components/ui/StatePanels";
import { useRecon } from "@/context/ReconContext";
import { formatTimestamp } from "@/lib/utils";

export function TransactionDetailsPage() {
  const { id } = useParams<{ id: string }>();
  const queryClient = useQueryClient();
  const { session, demoMode, setDemoMode } = useRecon();
  const [actionError, setActionError] = useState<string | null>(null);
  const [verifyError, setVerifyError] = useState<string | null>(null);
  const [techExpanded, setTechExpanded] = useState(false);

  const opts = { token: session?.token ?? null, demoMode };

  const { data, isLoading, isError, error, refetch, isFetching, dataUpdatedAt } =
    useQuery({
      queryKey: ["transaction", id, demoMode, session?.token],
      queryFn: () => reconApi.getTransaction(id!, opts),
      enabled: Boolean(id),
      refetchInterval: 10_000,
      refetchIntervalInBackground: false,
      retry: 1,
    });

  const auditQuery = useQuery({
    queryKey: ["incident-audit", data?.incident_id, demoMode, session?.token],
    queryFn: () => reconApi.getIncidentAudit(data!.incident_id!, opts),
    enabled: Boolean(data?.incident_id),
    refetchInterval: 10_000,
    refetchIntervalInBackground: false,
    retry: 1,
  });

  const invalidateAll = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["transaction", id] }),
      queryClient.invalidateQueries({ queryKey: ["incident-audit", data?.incident_id] }),
      queryClient.invalidateQueries({ queryKey: ["overview"] }),
      queryClient.invalidateQueries({ queryKey: ["transactions"] }),
      queryClient.invalidateQueries({ queryKey: ["recoveries"] }),
      queryClient.invalidateQueries({ queryKey: ["system-health"] }),
    ]);
  };

  const approveMutation = useMutation({
    mutationFn: (note?: string) =>
      reconApi.approveRecovery(id!, { note }, opts, data?.recovery_id),
    onSuccess: async () => {
      setActionError(null);
      await invalidateAll();
    },
    onError: (err) => {
      setActionError(
        err instanceof Error ? err.message : "Failed to approve recovery."
      );
    },
  });

  const rejectMutation = useMutation({
    mutationFn: (reason: string) =>
      reconApi.rejectRecovery(id!, { reason }, opts, data?.recovery_id),
    onSuccess: async () => {
      setActionError(null);
      await invalidateAll();
    },
    onError: (err) => {
      setActionError(
        err instanceof Error ? err.message : "Failed to reject recovery."
      );
    },
  });

  const verifyMutation = useMutation({
    mutationFn: (payload: {
      payment_provider_confirmed: boolean;
      commerce_system_confirmed: boolean;
    }) =>
      reconApi.submitManualVerification(id!, payload, opts, data?.recovery_id),
    onSuccess: async () => {
      setVerifyError(null);
      await invalidateAll();
    },
    onError: (err) => {
      setVerifyError(
        err instanceof Error ? err.message : "Failed to record verification."
      );
    },
  });

  const executeMutation = useMutation({
    mutationFn: () =>
      reconApi.executeRecovery(id!, opts, data?.recovery_id),
    onSuccess: async () => {
      setActionError(null);
      await invalidateAll();
    },
    onError: (err) => {
      setActionError(
        err instanceof Error ? err.message : "Failed to execute recovery."
      );
    },
  });

  return (
    <AppShell
      title="Transaction Investigation"
      onRefresh={() => void refetch()}
      isRefreshing={isFetching}
    >
      <div className="mb-6 flex flex-wrap items-center justify-between gap-2">
        <Link
          to="/app"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-[#777777] hover:text-[#111111]"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          <span>Back to overview</span>
        </Link>
        {dataUpdatedAt ? (
          <span className="font-mono text-[11px] text-[#777777]">
            Last updated: {formatTimestamp(new Date(dataUpdatedAt).toISOString())}
          </span>
        ) : null}
      </div>

      {isLoading ? (
        <LoadingState label="Loading transaction investigation..." />
      ) : isError ? (
        <ErrorState
          message={
            error instanceof Error
              ? error.message
              : "Unable to load transaction."
          }
          onRetry={() => void refetch()}
          showDemoOption={!demoMode}
          onEnableDemo={() => setDemoMode(true)}
        />
      ) : data ? (
        <div className="space-y-6">
          <TransactionDetails transaction={data} />

          <IncidentBriefing transaction={data} />

          <RecoveryProgression
            incidentStatus={data.incident_status}
            backendRecovery={data.backend_recovery}
            recommendation={data.recovery_recommendation}
            isAuthenticated={Boolean(session?.user || session?.token) || demoMode}
            isExecuting={executeMutation.isPending}
            executeError={actionError}
            onExecute={() => executeMutation.mutate()}
          />

          <ApprovalPanel
            status={data.incident_status}
            idempotencyReference={
              data.recovery_recommendation.idempotency_reference
            }
            prechecks={data.backend_recovery?.prechecks}
            isAuthenticated={Boolean(session?.user || session?.token) || demoMode}
            isApproving={approveMutation.isPending}
            isRejecting={rejectMutation.isPending}
            actionError={actionError}
            onApprove={(note) => approveMutation.mutate(note)}
            onReject={(reason) => rejectMutation.mutate(reason)}
          />

          {data.execution_report &&
          data.incident_status !== "recovered" &&
          data.backend_recovery?.verification_status !== "VERIFIED" ? (
            <VerificationPanel
              incidentStatus={data.incident_status}
              verification={data.execution_report.manual_verification}
              isSubmitting={verifyMutation.isPending}
              error={verifyError}
              onConfirmClose={(payload) => verifyMutation.mutate(payload)}
            />
          ) : null}

          {data.incident_id ? (
            <IncidentAuditTimeline
              items={auditQuery.data?.items ?? []}
              isLoading={auditQuery.isLoading}
            />
          ) : null}

          {/* Collapsed Technical Evidence & Diagnostics Section */}
          <section
            aria-labelledby="technical-diagnostics-heading"
            className="border border-[#D8D8D8] bg-white"
          >
            <button
              type="button"
              onClick={() => setTechExpanded((prev) => !prev)}
              aria-expanded={techExpanded}
              className="flex w-full items-center justify-between px-5 py-4 text-left hover:bg-[#F7F7F7]/60"
            >
              <div>
                <h2
                  id="technical-diagnostics-heading"
                  className="text-xs font-medium uppercase tracking-[0.12em] text-[#111111]"
                >
                  Technical evidence & agent diagnostics
                </h2>
                <p className="mt-0.5 text-xs text-[#777777]">
                  Detailed verification checks, specialist agent trace, retrieved
                  knowledge, and recovery payload metadata.
                </p>
              </div>
              {techExpanded ? (
                <ChevronUp className="h-4 w-4 text-[#777777]" />
              ) : (
                <ChevronDown className="h-4 w-4 text-[#777777]" />
              )}
            </button>

            {techExpanded ? (
              <div className="space-y-6 border-t border-[#D8D8D8] p-5 bg-[#F7F7F7]/40">
                <VerificationSummary summary={data.verification_summary} />

                <EvidencePanel findings={data.investigation_findings} />

                {data.agent_trace && data.agent_trace.length > 0 ? (
                  <section className="border border-[#D8D8D8] bg-white">
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#D8D8D8] bg-[#F7F7F7] px-5 py-3">
                      <h3 className="text-xs font-medium uppercase tracking-[0.12em] text-[#111111]">
                        Specialist agent activity
                      </h3>
                      <span className="font-mono text-[11px] text-[#777777]">
                        Mode: {data.rca?.analysis_mode || "DETERMINISTIC_FALLBACK"}
                      </span>
                    </div>
                    <div className="divide-y divide-[#D8D8D8]">
                      {data.agent_trace.map((step) => (
                        <div
                          key={step.agent}
                          className="flex flex-col gap-1 px-5 py-3 sm:flex-row sm:items-center sm:justify-between"
                        >
                          <span className="font-mono text-xs font-medium text-[#111111]">
                            {step.agent}
                          </span>
                          <span className="text-xs text-[#777777]">
                            {step.summary}
                          </span>
                        </div>
                      ))}
                    </div>
                  </section>
                ) : null}

                {data.rca?.retrieval_mode ? (
                  <section className="border border-[#D8D8D8] bg-white">
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#D8D8D8] bg-[#F7F7F7] px-5 py-3">
                      <h3 className="text-xs font-medium uppercase tracking-[0.12em] text-[#111111]">
                        Retrieved operational knowledge
                      </h3>
                      <span className="font-mono text-[11px] text-[#777777]">
                        Retrieval: {data.rca.retrieval_mode}
                      </span>
                    </div>
                    {data.rca.retrieved_knowledge && data.rca.retrieved_knowledge.length > 0 ? (
                      <div className="divide-y divide-[#D8D8D8]">
                        {data.rca.retrieved_knowledge.map((item) => (
                          <div key={item.chunk_id} className="px-5 py-3 space-y-1">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <span className="text-xs font-medium text-[#111111]">
                                {item.title}
                                {item.section_heading ? ` — ${item.section_heading}` : ""}
                              </span>
                              <span className="font-mono text-[11px] text-[#777777]">
                                {item.source_type} · {item.source_version}
                              </span>
                            </div>
                            <p className="text-xs text-[#444444]">{item.excerpt}</p>
                            <p className="font-mono text-[11px] text-[#777777]">
                              Citation: {item.citation_reference}
                            </p>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <div className="px-5 py-3 text-xs text-[#777777]">
                        {data.rca.knowledge_gaps?.[0] ||
                          "No matching historical incidents or active runbooks retrieved."}
                      </div>
                    )}
                  </section>
                ) : null}

                {data.execution_report ? (
                  <ExecutionReport report={data.execution_report} />
                ) : null}

                <RecoveryPlan recommendation={data.recovery_recommendation} />
              </div>
            ) : null}
          </section>
        </div>
      ) : null}
    </AppShell>
  );
}

