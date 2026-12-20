import { formatCurrency, formatTimestamp } from "@/lib/utils";
import type { TransactionRecord } from "@/types/recon";

export function IncidentBriefing({
  transaction,
}: {
  transaction: TransactionRecord;
}) {
  const { investigation_findings: findings, rca, verification_summary: summary } =
    transaction;

  const isHealthy = transaction.incident_status === "recovered";

  const confirmedFacts: { label: string; value: string }[] = [
    {
      label: "Payment state",
      value: `${transaction.payment_status} (${formatCurrency(transaction.amount, transaction.currency)} ${transaction.currency})`,
    },
    {
      label: "Order state",
      value: transaction.order_status,
    },
    {
      label: "Provider verification",
      value: `${summary.payment_provider_verification.status.toUpperCase()} — ${summary.payment_provider_verification.detail}`,
    },
    {
      label: "Order database check",
      value: `${summary.order_database_verification.status.toUpperCase()} — ${summary.order_database_verification.detail}`,
    },
  ];

  const uncertainties = [
    ...(rca?.missing_evidence || []),
    ...(rca?.knowledge_gaps || []),
  ];

  return (
    <section
      aria-labelledby="incident-briefing-heading"
      className="border border-[#D8D8D8] bg-white"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#D8D8D8] bg-[#F7F7F7] px-5 py-3">
        <div>
          <h2
            id="incident-briefing-heading"
            className="text-xs font-medium uppercase tracking-[0.12em] text-[#111111]"
          >
            Incident briefing
          </h2>
          <p className="mt-0.5 text-xs text-[#777777]">
            Plain-English summary separating confirmed system facts from AI
            diagnostic hypotheses.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {transaction.data_origin === "DEMO_SHOWCASE" ? (
            <span className="border border-[#111111] bg-[#111111] px-2 py-0.5 font-mono text-[10px] font-medium text-white">
              DEMO SHOWCASE
            </span>
          ) : null}
          <span className="font-mono text-[11px] text-[#777777]">
            Confidence: {rca?.confidence_evidence_strength || findings.confidence_strength}
          </span>
        </div>
      </div>

      {/* 1. What happened & business process affected */}
      <div className="grid grid-cols-1 divide-y divide-[#D8D8D8] border-b border-[#D8D8D8] md:grid-cols-2 md:divide-x md:divide-y-0">
        <div className="px-5 py-4">
          <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
            What happened
          </p>
          <p className="mt-1.5 text-xs leading-relaxed text-[#111111]">
            {findings.discovered}
          </p>
        </div>
        <div className="px-5 py-4">
          <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
            Affected business process
          </p>
          <p className="mt-1.5 text-xs leading-relaxed text-[#111111]">
            {findings.business_impact}
          </p>
        </div>
      </div>

      {/* 2. Confirmed Facts vs AI Hypotheses */}
      <div className="grid grid-cols-1 divide-y divide-[#D8D8D8] border-b border-[#D8D8D8] md:grid-cols-2 md:divide-x md:divide-y-0">
        <div className="px-5 py-4">
          <div className="flex items-center justify-between gap-2">
            <p className="text-[11px] font-medium uppercase tracking-wider text-[#111111]">
              Confirmed facts (observed state)
            </p>
            <span className="border border-[#D8D8D8] bg-[#F7F7F7] px-1.5 py-0.5 font-mono text-[10px] text-[#111111]">
              VERIFIED DATA
            </span>
          </div>
          <dl className="mt-3 space-y-2">
            {confirmedFacts.map((fact) => (
              <div
                key={fact.label}
                className="flex items-baseline justify-between gap-4 text-xs"
              >
                <dt className="text-[#777777]">{fact.label}</dt>
                <dd className="text-right font-mono text-[#111111]">
                  {fact.value}
                </dd>
              </div>
            ))}
          </dl>
        </div>

        <div className="px-5 py-4">
          <div className="flex items-center justify-between gap-2">
            <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
              Diagnostic hypothesis (why it happened)
            </p>
            <div className="flex items-center gap-1.5">
              {transaction.diagnosis_stale ? (
                <span className="border border-[#111111] bg-[#111111] px-1.5 py-0.5 font-mono text-[10px] text-white">
                  STALE DIAGNOSIS
                </span>
              ) : null}
              <span className="border border-[#D8D8D8] bg-white px-1.5 py-0.5 font-mono text-[10px] text-[#777777]">
                {rca?.analysis_mode || "HYPOTHESIS"}
              </span>
            </div>
          </div>
          {transaction.diagnosis_stale ? (
            <p className="mt-2 border border-[#111111] bg-[#F7F7F7] px-2.5 py-1.5 text-[11px] text-[#111111]">
              Evidence changed after this diagnosis was generated. Re-evaluation is required before approval or execution.
              {transaction.stale_reason ? ` (${transaction.stale_reason})` : ""}
            </p>
          ) : null}
          <p className="mt-3 text-xs leading-relaxed text-[#111111]">
            {rca?.primary_hypothesis || findings.root_cause_hypothesis}
          </p>
          {uncertainties.length > 0 && !isHealthy ? (
            <div className="mt-3 border-t border-[#D8D8D8] pt-2.5">
              <p className="text-[10px] font-medium uppercase tracking-wider text-[#777777]">
                Unresolved uncertainties
              </p>
              <ul className="mt-1 space-y-1">
                {uncertainties.map((u) => (
                  <li key={u} className="text-[11px] text-[#777777]">
                    — {u}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      </div>

      {/* 3. Operator Decision Recommendation */}
      {rca?.decision_recommendation ? (
        <div className="border-b border-[#D8D8D8] bg-[#F7F7F7]/50 px-5 py-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-[11px] font-medium uppercase tracking-wider text-[#111111]">
              Operator decision recommendation
            </p>
            <span className="border border-[#111111] bg-[#111111] px-2 py-0.5 font-mono text-[11px] font-medium text-white">
              RECOMMENDED: {rca.decision_recommendation.recommended_decision}
            </span>
          </div>
          <p className="mt-2 text-xs leading-relaxed text-[#111111]">
            {rca.decision_recommendation.explanation}
          </p>
          <div className="mt-3 grid grid-cols-1 gap-4 md:grid-cols-2">
            {rca.decision_recommendation.preconditions.length > 0 ? (
              <div>
                <p className="text-[10px] font-medium uppercase tracking-wider text-[#777777]">
                  Preconditions & safety checks
                </p>
                <ul className="mt-1 space-y-1">
                  {rca.decision_recommendation.preconditions.map((item) => (
                    <li key={item} className="text-[11px] text-[#111111]">
                      • {item}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
            {rca.decision_recommendation.risks_of_proceeding.length > 0 ? (
              <div>
                <p className="text-[10px] font-medium uppercase tracking-wider text-[#777777]">
                  Risks of proceeding
                </p>
                <ul className="mt-1 space-y-1">
                  {rca.decision_recommendation.risks_of_proceeding.map((item) => (
                    <li key={item} className="text-[11px] text-[#777777]">
                      — {item}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </div>
        </div>
      ) : null}

      {/* 4. Compact Event Timeline */}
      <div className="px-5 py-3.5">
        <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
          Lifecycle timeline
        </p>
        <div className="mt-2 flex flex-wrap items-center gap-x-6 gap-y-2 text-xs">
          <div>
            <span className="text-[#777777]">Detected: </span>
            <span className="font-mono text-[#111111]">
              {formatTimestamp(transaction.detection_time)}
            </span>
          </div>
          {transaction.agent_trace && transaction.agent_trace.length > 0 ? (
            <div>
              <span className="text-[#777777]">Investigated by: </span>
              <span className="font-mono text-[#111111]">
                {transaction.agent_trace.length} specialist(s)
              </span>
            </div>
          ) : null}
          {transaction.backend_recovery ? (
            <div>
              <span className="text-[#777777]">Recovery state: </span>
              <span className="font-mono text-[#111111]">
                {transaction.backend_recovery.approval_status} →{" "}
                {transaction.backend_recovery.execution_status} →{" "}
                {transaction.backend_recovery.verification_status}
              </span>
            </div>
          ) : null}
        </div>
      </div>
    </section>
  );
}
