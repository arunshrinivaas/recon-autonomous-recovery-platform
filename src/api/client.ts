import {
  buildDemoOverview,
  DEMO_ACTIVITIES,
  DEMO_TRANSACTIONS,
} from "@/api/demoData";
import type {
  AgentTraceEntry,
  ApprovalRequest,
  AuthSession,
  BackendRecoveryRecord,
  DemoRunReport,
  DemoRunSnapshot,
  ExplainableRCA,
  IncidentAuditResponse,
  IncidentStatus,
  ManualVerificationRequest,
  OverviewResponse,
  RecoveryActivityRecord,
  RecoveryPrecheckSummary,
  RejectionRequest,
  SystemHealthResponse,
  SystemNotificationsResponse,
  TransactionRecord,
  VerificationCheckStatus,
} from "@/types/recon";

const API_ORIGIN = import.meta.env.VITE_API_BASE_URL?.replace(/\/$/, "") || "";

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

let demoTransactionsState: TransactionRecord[] = structuredClone(DEMO_TRANSACTIONS);
let demoActivitiesState: RecoveryActivityRecord[] = structuredClone(DEMO_ACTIVITIES);

export function resetDemoState(): void {
  demoTransactionsState = structuredClone(DEMO_TRANSACTIONS);
  demoActivitiesState = structuredClone(DEMO_ACTIVITIES);
}

function readCsrfCookie(): string | null {
  if (typeof document === "undefined") return null;
  const match = document.cookie.match(/(?:^|;\s*)recon_csrf=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : null;
}

async function request<T>(
  path: string,
  options: RequestInit = {},
  token?: string | null
): Promise<T> {
  const headers = new Headers(options.headers);
  if (!headers.has("Content-Type") && options.body) {
    headers.set("Content-Type", "application/json");
  }
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const method = (options.method || "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    const csrf = readCsrfCookie();
    if (csrf) {
      headers.set("X-CSRF-Token", csrf);
    }
  }

  let response: Response;
  try {
    response = await fetch(`${API_ORIGIN}${path}`, {
      ...options,
      credentials: "include",
      headers,
    });
  } catch {
    throw new ApiError(
      0,
      "Unable to reach the RECON FastAPI backend. Start uvicorn on port 8000 or enable Demonstration Mode."
    );
  }

  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const payload = await response.json();
      if (typeof payload?.detail === "string") {
        detail = payload.detail;
      }
    } catch {
      // keep default
    }
    throw new ApiError(response.status, detail);
  }

  return (await response.json()) as T;
}

interface BackendTransactionOut {
  id: string;
  provider_transaction_id: string;
  merchant_reference: string;
  idempotency_key: string | null;
  amount: string | number;
  currency: string;
  payment_status: string;
  order_status: string;
  issue_type: string;
  incident_status: string;
  data_origin?: string;
  created_at: string;
  updated_at: string;
}

interface BackendIncidentBrief {
  id: string;
  incident_type: string;
  severity: string;
  status: string;
  description: string;
  detected_at: string;
}

interface BackendTransactionDetailOut extends BackendTransactionOut {
  matched_orders: Array<{
    id: string;
    merchant_reference: string;
    amount: string | number;
    currency: string;
    order_status: string;
  }>;
  incidents: BackendIncidentBrief[];
  reconciliation_evidence: {
    matching?: {
      strategy?: string;
      matched_order_ids?: string[];
      duplicate_order_count?: number;
      duplicate_transaction_count?: number;
    };
    checks?: Record<string, VerificationCheckStatus>;
    anomalies?: Array<{
      incident_type: string;
      severity: string;
      description: string;
    }>;
  };
  rca?: ExplainableRCA | null;
  agent_trace?: AgentTraceEntry[];
  recoveries?: BackendRecoveryRecord[];
  diagnosis_stale?: boolean;
  stale_reason?: string | null;
}

interface BackendDashboardSummary {
  environment: string;
  metrics: {
    transactions_monitored: number;
    transactions_requiring_attention: number;
    recoveries_awaiting_approval: number;
    successfully_recovered_transactions: number;
  };
  requires_attention: BackendTransactionOut[];
  recent_activity: BackendRecoveryRecord[];
}

function mapIncidentStatus(
  backendStatus: string,
  recovery?: BackendRecoveryRecord | null
): IncidentStatus {
  if (recovery) {
    const ver = recovery.verification_status.toUpperCase();
    const exec = recovery.execution_status.toUpperCase();
    const appr = recovery.approval_status.toUpperCase();
    if (ver === "VERIFIED") return "recovered";
    if (appr === "REJECTED" || exec === "CANCELLED") return "rejected";
    if (exec === "AWAITING_MANUAL_INTERVENTION" || exec === "BLOCKED" || ver === "BLOCKED") {
      return "manual_intervention";
    }
    if (exec === "PENDING_CONFIRMATION") return "pending_confirmation";
    if (exec === "FAILED") return "failed";
    if (exec === "EXECUTING") return "executing";
    if (exec === "COMPLETED") return "awaiting_verification";
    if (appr === "APPROVED") return "approved";
  }
  const s = backendStatus.toUpperCase();
  if (s === "RECONCILED" || s === "RESOLVED") return "recovered";
  if (s === "AWAITING_APPROVAL") return "awaiting_approval";
  if (s === "INVESTIGATING" || s === "OPEN") return "requires_attention";
  if (s === "REJECTED") return "rejected";
  return "requires_attention";
}

function mapBackendTransaction(
  raw: BackendTransactionOut | BackendTransactionDetailOut
): TransactionRecord {
  const detail = "reconciliation_evidence" in raw ? raw : null;
  const checks = detail?.reconciliation_evidence?.checks ?? {};
  const anomalies = detail?.reconciliation_evidence?.anomalies ?? [];
  const primaryIncident = detail?.incidents?.[0];
  const matchedOrders = detail?.matched_orders ?? [];
  const primaryRecovery = detail?.recoveries?.[0] ?? null;

  const checkStatus = (
    key: string,
    fallback: VerificationCheckStatus
  ): VerificationCheckStatus => checks[key] ?? fallback;

  let executionReport: TransactionRecord["execution_report"] = null;
  if (primaryRecovery && primaryRecovery.execution_status === "COMPLETED") {
    executionReport = {
      original_transaction: `${raw.merchant_reference} (${Number(raw.amount).toFixed(2)} ${raw.currency})`,
      recovery_operation_executed: primaryRecovery.proposed_action,
      records_affected: [
        `before_state: ${primaryRecovery.before_state_json || "{}"}`,
        `after_state: ${primaryRecovery.after_state_json || "{}"}`,
      ],
      event_publication_result: primaryRecovery.execution_result,
      independent_verification_results: [
        `Verification outcome: ${primaryRecovery.verification_status}`,
      ],
      recovery_reference: primaryRecovery.idempotency_key,
      manual_verification: {
        payment_provider_confirmed:
          primaryRecovery.verification_status === "VERIFIED",
        commerce_system_confirmed:
          primaryRecovery.verification_status === "VERIFIED",
        closed_at:
          primaryRecovery.verification_status === "VERIFIED"
            ? new Date().toISOString()
            : null,
        confirmed_by: primaryRecovery.approver_identity,
      },
    };
  }

  return {
    id: raw.id,
    transaction_reference: raw.merchant_reference,
    amount: Number(raw.amount),
    currency: raw.currency,
    payment_status: raw.payment_status,
    order_status: raw.order_status,
    issue_type:
      raw.issue_type === "None" ? "Reconciled" : raw.issue_type.replace(/_/g, " "),
    detection_time: primaryIncident?.detected_at ?? raw.created_at,
    incident_status: mapIncidentStatus(raw.incident_status, primaryRecovery),
    data_origin: raw.data_origin ?? "SYNTHETIC",
    verification_summary: {
      payment_provider_verification: {
        status: checkStatus(
          "payment_provider_verification",
          raw.payment_status === "SUCCEEDED" ? "verified" : "pending"
        ),
        detail: `Provider ID ${raw.provider_transaction_id} (${raw.payment_status})`,
      },
      order_database_verification: {
        status: checkStatus(
          "order_database_verification",
          raw.order_status === "MISSING" ? "mismatch" : "verified"
        ),
        detail:
          matchedOrders.length > 0
            ? `Matched order(s): ${matchedOrders.map((o) => o.id).join(", ")}`
            : `Order status: ${raw.order_status}`,
      },
      duplicate_transaction_check: {
        status: checkStatus("duplicate_transaction_check", "verified"),
        detail:
          detail?.reconciliation_evidence?.matching?.duplicate_order_count &&
          detail.reconciliation_evidence.matching.duplicate_order_count > 1
            ? `${detail.reconciliation_evidence.matching.duplicate_order_count} orders share merchant reference ${raw.merchant_reference}`
            : "No duplicate reference conflicts detected",
      },
      amount_currency_matching: {
        status: checkStatus("amount_currency_matching", "pending"),
        detail:
          matchedOrders.length > 0
            ? `Payment ${Number(raw.amount).toFixed(2)} ${raw.currency} vs Order ${Number(matchedOrders[0].amount).toFixed(2)} ${matchedOrders[0].currency}`
            : "Awaiting matched order for amount comparison",
      },
      settlement_status: {
        status: raw.payment_status === "SUCCEEDED" ? "verified" : "pending",
        detail: `Payment status is ${raw.payment_status}`,
      },
    },
    investigation_findings: {
      discovered:
        detail?.rca?.primary_hypothesis ??
        primaryIncident?.description ??
        anomalies[0]?.description ??
        "Transaction reconciled with no anomalies detected.",
      evidence_sources:
        detail?.rca?.supporting_evidence ?? [
          `Payment Record (${raw.provider_transaction_id})`,
          `Order Ledger (${raw.merchant_reference})`,
        ],
      root_cause_hypothesis:
        detail?.rca?.primary_hypothesis ??
        "Deterministic reconciliation check.",
      confidence_strength:
        detail?.rca?.confidence_evidence_strength ?? "HIGH",
      business_impact:
        detail?.rca?.business_impact ??
        (primaryIncident?.severity
          ? `Severity: ${primaryIncident.severity}`
          : "None — transaction reconciled."),
    },
    recovery_recommendation: {
      proposed_operation:
        primaryRecovery?.proposed_action ??
        detail?.rca?.recommended_recovery ??
        (raw.issue_type === "None"
          ? "No recovery required"
          : `Investigate ${raw.issue_type.replace(/_/g, " ").toLowerCase()}`),
      reason:
        primaryRecovery?.reason ??
        primaryIncident?.description ??
        "No discrepancy established.",
      expected_result:
        primaryRecovery?.expected_result ??
        "Consistent payment and order ledger state.",
      risk: primaryRecovery?.risk ?? primaryIncident?.severity ?? "LOW",
      preconditions: detail?.rca?.verification_criteria ?? [
        "Backend operator approval required",
      ],
      idempotency_reference:
        primaryRecovery?.idempotency_key ?? raw.idempotency_key ?? `rec_${raw.id}`,
    },
    execution_report: executionReport,
    rca: detail?.rca ?? null,
    agent_trace: detail?.agent_trace ?? [],
    incident_id: primaryIncident?.id ?? null,
    recovery_id: primaryRecovery?.id ?? null,
    backend_recovery: primaryRecovery,
    diagnosis_stale: detail?.diagnosis_stale ?? false,
    stale_reason: detail?.stale_reason ?? null,
  };
}

function mapRecoveryActivity(raw: BackendRecoveryRecord): RecoveryActivityRecord {
  const exec = raw.execution_status.toUpperCase();
  const ver = raw.verification_status.toUpperCase();
  const appr = raw.approval_status.toUpperCase();
  const status: RecoveryActivityRecord["status"] =
    ver === "VERIFIED"
      ? "recovered"
      : appr === "REJECTED" || exec === "CANCELLED"
      ? "rejected"
      : exec === "AWAITING_MANUAL_INTERVENTION" || exec === "BLOCKED" || ver === "BLOCKED"
      ? "manual_intervention"
      : exec === "PENDING_CONFIRMATION"
      ? "pending_confirmation"
      : exec === "FAILED"
      ? "failed"
      : exec === "EXECUTING"
      ? "executing"
      : exec === "COMPLETED"
      ? "awaiting_verification"
      : appr === "APPROVED"
      ? "approved"
      : appr === "PENDING" && (exec === "NOT_STARTED" || exec === "PENDING")
      ? "pending"
      : "manual_intervention";

  return {
    id: raw.id,
    transaction_id: raw.transaction_id || raw.incident_id,
    transaction_reference: raw.merchant_reference || raw.incident_id,
    recovery_reference: raw.idempotency_key,
    operation_performed: raw.proposed_action,
    status,
    execution_timestamp: raw.approved_at ?? null,
    verification_result: raw.verification_status,
    user_confirmation_status:
      raw.verification_status === "VERIFIED" ? "confirmed" : "pending",
  };
}

export interface ClientOptions {
  token: string | null;
  demoMode: boolean;
}

export const reconApi = {
  async login(
    email: string,
    password: string,
    demoMode: boolean
  ): Promise<AuthSession> {
    if (demoMode) {
      return {
        token: "demo_session_token",
        user: {
          name: "Demo Operator",
          email: email || "operator@recon.demo",
          role: "Financial Controller (Demo)",
        },
      };
    }
    return request<AuthSession>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
  },

  async getCurrentSession(): Promise<AuthSession | null> {
    try {
      return await request<AuthSession>("/api/auth/me", { method: "GET" });
    } catch (err) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        return null;
      }
      return null;
    }
  },

  async logout(): Promise<void> {
    try {
      await request("/api/auth/logout", { method: "POST" });
    } catch {
      // ignore network errors on logout
    }
  },

  async getSystemHealth(opts: ClientOptions): Promise<SystemHealthResponse> {
    if (opts.demoMode) {
      return {
        environment: "DEMO",
        database_health: "HEALTHY",
        kafka_health: "DEGRADED",
        kafka_lag_total: 14,
        kafka_failed_events: 1,
        outbox_pending: 0,
        outbox_processed: 5,
        model_gateway_circuit: "CLOSED",
        recent_deployments: [],
      };
    }
    return request<SystemHealthResponse>("/api/system/health", {}, opts.token);
  },

  async getSystemAnalytics(opts: ClientOptions) {
    return request("/api/system/analytics", {}, opts.token);
  },

  async getSystemNotifications(
    opts: ClientOptions
  ): Promise<SystemNotificationsResponse> {
    if (opts.demoMode) {
      return {
        delivery_mode: "INTERNAL_RECORDED_ONLY",
        external_delivery_enabled: false,
        items: [],
      };
    }
    return request<SystemNotificationsResponse>(
      "/api/system/notifications?limit=15",
      {},
      opts.token
    );
  },

  async getIncidentAudit(
    incidentId: string,
    opts: ClientOptions
  ): Promise<IncidentAuditResponse> {
    if (opts.demoMode) {
      return {
        incident_id: incidentId,
        lifecycle_status: "AWAITING_APPROVAL",
        items: [],
      };
    }
    return request<IncidentAuditResponse>(
      `/api/incidents/${incidentId}/audit`,
      {},
      opts.token
    );
  },

  async getRecoveryPrechecks(
    recoveryId: string,
    opts: ClientOptions
  ): Promise<RecoveryPrecheckSummary> {
    return request<RecoveryPrecheckSummary>(
      `/api/recoveries/${recoveryId}/prechecks`,
      {},
      opts.token
    );
  },

  async runDemoScenario(opts: ClientOptions): Promise<void> {
    await request("/api/demo/scenario", { method: "POST" }, opts.token);
  },

  async resetDemoScenario(opts: ClientOptions): Promise<void> {
    await request("/api/demo/reset", { method: "POST" }, opts.token);
  },

  async generateSynthetic(
    profile: "DEVELOPMENT" | "DEMONSTRATION" | "STRESS",
    opts: ClientOptions
  ): Promise<{ job_id: string; profile: string; total_target: number; status: string }> {
    return request(
      "/api/synthetic/generate",
      { method: "POST", body: JSON.stringify({ profile }) },
      opts.token
    );
  },

  async getSyntheticStatus(
    jobId: string,
    opts: ClientOptions
  ): Promise<{
    job_id: string;
    profile: string;
    total_target: number;
    inserted: number;
    status: string;
    throughput_tps: number;
  }> {
    return request(`/api/synthetic/status/${encodeURIComponent(jobId)}`, {}, opts.token);
  },

  async resetSynthetic(opts: ClientOptions): Promise<void> {
    await request("/api/synthetic/reset", { method: "POST" }, opts.token);
  },

  async startDemoRun(
    payload: { duration_minutes: number; target_transactions: number; incident_scenarios_target: number },
    opts: ClientOptions
  ): Promise<DemoRunSnapshot> {
    return request<DemoRunSnapshot>(
      "/api/demo/runs/start",
      { method: "POST", body: JSON.stringify(payload) },
      opts.token
    );
  },

  async stopDemoRun(
    runId: string,
    opts: ClientOptions,
    emergency = false
  ): Promise<DemoRunSnapshot> {
    const path = emergency
      ? `/api/demo/runs/${encodeURIComponent(runId)}/emergency-stop`
      : `/api/demo/runs/${encodeURIComponent(runId)}/stop`;
    return request<DemoRunSnapshot>(path, { method: "POST" }, opts.token);
  },

  async getCurrentDemoRun(
    opts: ClientOptions
  ): Promise<{ active: boolean; run: DemoRunSnapshot | null }> {
    return request<{ active: boolean; run: DemoRunSnapshot | null }>(
      "/api/demo/runs/current",
      {},
      opts.token
    );
  },

  async getDemoRunReport(
    runId: string,
    opts: ClientOptions
  ): Promise<DemoRunReport> {
    return request<DemoRunReport>(
      `/api/demo/runs/${encodeURIComponent(runId)}/report`,
      {},
      opts.token
    );
  },

  async getShowcaseStatus(
    opts: ClientOptions
  ): Promise<{ count: number; transaction_ids: string[] }> {
    return request<{ count: number; transaction_ids: string[] }>(
      "/api/demo/showcase/status",
      {},
      opts.token
    );
  },

  async seedShowcasePack(
    opts: ClientOptions
  ): Promise<{ seeded: number; already_present: number; total_showcase_scenarios: number }> {
    return request(
      "/api/demo/showcase/seed",
      { method: "POST" },
      opts.token
    );
  },

  async resetShowcasePack(
    opts: ClientOptions
  ): Promise<{ removed_transactions: number; triggered_by: string }> {
    return request(
      "/api/demo/showcase/reset",
      { method: "POST" },
      opts.token
    );
  },

  async getOverview(opts: ClientOptions): Promise<OverviewResponse> {
    if (opts.demoMode) {
      return buildDemoOverview(demoTransactionsState, demoActivitiesState);
    }
    const summary = await request<BackendDashboardSummary>(
      "/api/dashboard/summary",
      {},
      opts.token
    );
    return {
      metrics: summary.metrics,
      requires_attention: summary.requires_attention.map(mapBackendTransaction),
      recent_activity: summary.recent_activity.map(mapRecoveryActivity),
      environment:
        summary.environment.toUpperCase() === "DEMO" ? "demo" : "production",
    };
  },

  async getTransactions(opts: ClientOptions): Promise<TransactionRecord[]> {
    if (opts.demoMode) {
      return structuredClone(demoTransactionsState);
    }
    const res = await request<{ items: BackendTransactionOut[] }>(
      "/api/transactions?limit=100&offset=0",
      {},
      opts.token
    );
    return res.items.map(mapBackendTransaction);
  },

  async getTransaction(
    id: string,
    opts: ClientOptions
  ): Promise<TransactionRecord> {
    if (opts.demoMode) {
      const found = demoTransactionsState.find((t) => t.id === id);
      if (!found) {
        throw new ApiError(404, "Transaction not found in demonstration dataset.");
      }
      return structuredClone(found);
    }
    const detail = await request<BackendTransactionDetailOut>(
      `/api/transactions/${encodeURIComponent(id)}`,
      {},
      opts.token
    );
    return mapBackendTransaction(detail);
  },

  async approveRecovery(
    id: string,
    _payload: ApprovalRequest,
    opts: ClientOptions,
    recoveryId?: string | null
  ): Promise<TransactionRecord> {
    if (opts.demoMode) {
      const idx = demoTransactionsState.findIndex((t) => t.id === id);
      if (idx === -1) throw new ApiError(404, "Transaction not found.");
      const txn = demoTransactionsState[idx];
      const updated: TransactionRecord = {
        ...txn,
        order_status: "Recovered",
        incident_status: "awaiting_verification",
      };
      demoTransactionsState[idx] = updated;
      return structuredClone(updated);
    }
    if (!recoveryId) {
      throw new ApiError(400, "No recovery plan ID associated with this incident.");
    }
    await request(
      `/api/recoveries/${encodeURIComponent(recoveryId)}/approve`,
      { method: "POST" },
      opts.token
    );
    return this.getTransaction(id, opts);
  },

  async executeRecovery(
    id: string,
    opts: ClientOptions,
    recoveryId?: string | null
  ): Promise<TransactionRecord> {
    if (opts.demoMode) {
      return this.getTransaction(id, opts);
    }
    if (!recoveryId) {
      throw new ApiError(400, "No recovery plan ID associated with this incident.");
    }
    await request(
      `/api/recoveries/${encodeURIComponent(recoveryId)}/execute`,
      { method: "POST" },
      opts.token
    );
    return this.getTransaction(id, opts);
  },

  async rejectRecovery(
    id: string,
    payload: RejectionRequest,
    opts: ClientOptions,
    recoveryId?: string | null
  ): Promise<TransactionRecord> {
    if (opts.demoMode) {
      const idx = demoTransactionsState.findIndex((t) => t.id === id);
      if (idx === -1) throw new ApiError(404, "Transaction not found.");
      const updated: TransactionRecord = {
        ...demoTransactionsState[idx],
        incident_status: "rejected",
      };
      demoTransactionsState[idx] = updated;
      return structuredClone(updated);
    }
    if (!recoveryId) {
      throw new ApiError(400, "No recovery plan ID associated with this incident.");
    }
    await request(
      `/api/recoveries/${encodeURIComponent(recoveryId)}/reject`,
      { method: "POST", body: JSON.stringify(payload) },
      opts.token
    );
    return this.getTransaction(id, opts);
  },

  async submitManualVerification(
    id: string,
    payload: ManualVerificationRequest,
    opts: ClientOptions,
    recoveryId?: string | null
  ): Promise<TransactionRecord> {
    if (opts.demoMode) {
      const idx = demoTransactionsState.findIndex((t) => t.id === id);
      if (idx === -1) throw new ApiError(404, "Transaction not found.");
      return structuredClone(demoTransactionsState[idx]);
    }
    if (!recoveryId) {
      throw new ApiError(400, "No recovery plan ID associated with this incident.");
    }
    await request(
      `/api/recoveries/${encodeURIComponent(recoveryId)}/verify`,
      {
        method: "POST",
        body: JSON.stringify({
          external_confirmed:
            payload.payment_provider_confirmed && payload.commerce_system_confirmed,
        }),
      },
      opts.token
    );
    return this.getTransaction(id, opts);
  },

  async getRecoveries(opts: ClientOptions): Promise<RecoveryActivityRecord[]> {
    if (opts.demoMode) {
      return structuredClone(demoActivitiesState);
    }
    const rows = await request<BackendRecoveryRecord[]>(
      "/api/recoveries",
      {},
      opts.token
    );
    return rows.map(mapRecoveryActivity);
  },
};

