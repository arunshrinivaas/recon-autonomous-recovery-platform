export type IncidentStatus =
  | "requires_attention"
  | "awaiting_approval"
  | "approved"
  | "executing"
  | "pending_confirmation"
  | "awaiting_verification"
  | "recovered"
  | "rejected"
  | "failed"
  | "manual_intervention";

export type VerificationCheckStatus =
  | "verified"
  | "mismatch"
  | "pending"
  | "failed";

export interface VerificationCheck {
  status: VerificationCheckStatus;
  detail: string;
}

export interface VerificationSummary {
  payment_provider_verification: VerificationCheck;
  order_database_verification: VerificationCheck;
  duplicate_transaction_check: VerificationCheck;
  amount_currency_matching: VerificationCheck;
  settlement_status: VerificationCheck;
}

export interface InvestigationFindings {
  discovered: string;
  evidence_sources: string[];
  root_cause_hypothesis: string;
  confidence_strength: string;
  business_impact: string;
}

export interface ExplainableRCA {
  primary_hypothesis: string;
  supporting_evidence: string[];
  contradicting_evidence: string[];
  alternative_hypotheses: string[];
  confidence_evidence_strength: string;
  affected_services: string[];
  business_impact: string;
  affected_transaction_count: number;
  missing_evidence: string[];
  recommended_recovery: string;
  verification_criteria: string[];
  facts_vs_hypotheses: {
    verified_facts?: string[];
    verified_historical_resolutions?: string[];
    runbook_guidance?: string[];
    hypotheses?: string[];
  };
  analysis_mode?: string;
  retrieval_mode?: string;
  retrieved_knowledge?: Array<{
    chunk_id: string;
    document_id: string;
    title: string;
    source_type: string;
    section_heading?: string | null;
    excerpt: string;
    source_version: string;
    citation_reference: string;
    retrieval_method?: string;
  }>;
  knowledge_gaps?: string[];
  recommendation_confidence?: string;
}

export interface AgentTraceEntry {
  agent: string;
  status: string;
  summary: string;
}

export interface RecoveryRecommendation {
  proposed_operation: string;
  reason: string;
  expected_result: string;
  risk: string;
  preconditions: string[];
  idempotency_reference: string;
}

export interface ManualVerificationState {
  payment_provider_confirmed: boolean;
  commerce_system_confirmed: boolean;
  closed_at: string | null;
  confirmed_by: string | null;
}

export interface ExecutionReport {
  original_transaction: string;
  recovery_operation_executed: string;
  records_affected: string[];
  event_publication_result: string | null;
  independent_verification_results: string[];
  recovery_reference: string;
  manual_verification: ManualVerificationState;
}

export interface BackendRecoveryRecord {
  id: string;
  incident_id: string;
  transaction_id?: string | null;
  merchant_reference?: string | null;
  idempotency_key: string;
  proposed_action: string;
  operation_type: string;
  target: string;
  reason: string;
  expected_result: string;
  risk: string;
  compensation_strategy: string;
  required_permission: string;
  approver_identity: string | null;
  approved_at: string | null;
  approval_expires_at: string | null;
  approval_status: string;
  execution_status: string;
  verification_status: string;
  execution_result: string | null;
  before_state_json: string | null;
  after_state_json: string | null;
}

export interface TransactionRecord {
  id: string;
  transaction_reference: string;
  amount: number;
  currency: string;
  payment_status: string;
  order_status: string;
  issue_type: string;
  detection_time: string;
  incident_status: IncidentStatus;
  verification_summary: VerificationSummary;
  investigation_findings: InvestigationFindings;
  recovery_recommendation: RecoveryRecommendation;
  execution_report: ExecutionReport | null;
  rca?: ExplainableRCA | null;
  agent_trace?: AgentTraceEntry[];
  recovery_id?: string | null;
  backend_recovery?: BackendRecoveryRecord | null;
}

export type RecoveryActivityStatus =
  | "pending"
  | "approved"
  | "executing"
  | "pending_confirmation"
  | "recovered"
  | "failed"
  | "rejected"
  | "manual_intervention"
  | "awaiting_verification";

export type UserConfirmationStatus = "pending" | "confirmed" | "not_required";

export interface RecoveryActivityRecord {
  id: string;
  transaction_id: string;
  transaction_reference: string;
  recovery_reference: string;
  operation_performed: string;
  status: RecoveryActivityStatus;
  execution_timestamp: string | null;
  verification_result: string;
  user_confirmation_status: UserConfirmationStatus;
}

export interface OverviewMetricsData {
  transactions_monitored: number;
  transactions_requiring_attention: number;
  recoveries_awaiting_approval: number;
  successfully_recovered_transactions: number;
  healthy_transactions?: number;
  detected_anomalies?: number;
  open_incidents?: number;
  investigations_completed?: number;
  executed_recoveries?: number;
  verified_recoveries?: number;
  severity_distribution?: Record<string, number>;
  synthetic_profile?: {
    profile?: string | null;
    seed?: number | null;
    scenarios_injected?: number | null;
  };
}

export interface OverviewResponse {
  metrics: OverviewMetricsData;
  requires_attention: TransactionRecord[];
  recent_activity: RecoveryActivityRecord[];
  environment: "production" | "demo";
}

export interface SystemHealthResponse {
  environment: string;
  overall_health?: string;
  database_health: string;
  database_mode?: string;
  event_bus_mode?: string;
  mcp_mode?: string;
  kafka_connected?: boolean;
  publisher_status?: string;
  kafka_health: string;
  kafka_mode?: string;
  consumers?: Array<{
    consumer_group: string;
    healthy: boolean;
    status: string;
    lag: number | null;
    processed_count: number;
    dlq_count: number;
  }>;
  ai_mode?: string;
  ai_health?: {
    active_provider: string;
    active_model: string;
    routing_enabled?: boolean;
    provider_available: boolean;
    circuit_state: string;
    cooldown_active: boolean;
    cooldown_remaining_seconds?: number;
    last_failure_category?: string | null;
    last_investigation_mode?: string | null;
    ai_mode: string;
  };
  worker_status?: string;
  last_cycle_at?: string | null;
  kafka_lag_total: number;
  kafka_failed_events: number;
  outbox_pending: number;
  outbox_processed: number;
  model_gateway_circuit: string;
  recent_errors?: Array<{
    component: string;
    count: number;
    category: string;
  }>;
  recent_deployments: Array<{
    id: string;
    service_name: string;
    version: string;
    commit_sha: string;
    status: string;
    notes: string | null;
    deployed_at: string;
  }>;
}

export interface OperationalAnalyticsResponse {
  consumer_counters: Record<string, number>;
  transactions_total: number;
  incidents_by_type: Record<string, number>;
  incidents_by_severity: Record<string, number>;
  incidents_by_status: Record<string, number>;
  recoveries_total: number;
  recoveries_approved: number;
  recoveries_rejected: number;
  recoveries_verified: number;
  recoveries_verification_failed: number;
  dlq_events_total: number;
}

export interface NotificationsResponse {
  delivery_mode: string;
  external_delivery_enabled: boolean;
  items: Array<{
    id: string;
    event_id: string;
    notification_type: string;
    target_entity_id: string;
    message: string;
    status: string;
    created_at: string;
  }>;
}

export interface AuthSession {
  token?: string | null;
  csrf_token?: string | null;
  user: {
    id?: string;
    name: string;
    email: string;
    role: string;
    permissions?: string[];
  };
}

export interface ApprovalRequest {
  note?: string;
}

export interface RejectionRequest {
  reason: string;
}

export interface ManualVerificationRequest {
  payment_provider_confirmed: boolean;
  commerce_system_confirmed: boolean;
}

