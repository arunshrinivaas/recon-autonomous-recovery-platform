import type { RecoveryRecommendation } from "@/types/recon";

export function RecoveryPlan({
  recommendation,
}: {
  recommendation: RecoveryRecommendation;
}) {
  return (
    <section
      aria-labelledby="recovery-recommendation-heading"
      className="border border-[#D8D8D8] bg-white"
    >
      <div className="border-b border-[#D8D8D8] bg-[#F7F7F7] px-5 py-3.5">
        <h2
          id="recovery-recommendation-heading"
          className="text-xs font-medium uppercase tracking-[0.12em] text-[#111111]"
        >
          Recovery recommendation
        </h2>
      </div>

      <div className="divide-y divide-[#D8D8D8]">
        <div className="px-5 py-4">
          <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
            Proposed operation
          </p>
          <p className="mt-1 text-sm font-medium text-[#111111]">
            {recommendation.proposed_operation}
          </p>
        </div>

        <div className="grid grid-cols-1 divide-y divide-[#D8D8D8] md:grid-cols-2 md:divide-x md:divide-y-0">
          <div className="px-5 py-4">
            <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
              Reason
            </p>
            <p className="mt-1.5 text-xs leading-relaxed text-[#111111]">
              {recommendation.reason}
            </p>
          </div>
          <div className="px-5 py-4">
            <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
              Expected result
            </p>
            <p className="mt-1.5 text-xs leading-relaxed text-[#111111]">
              {recommendation.expected_result}
            </p>
          </div>
        </div>

        <div className="grid grid-cols-1 divide-y divide-[#D8D8D8] md:grid-cols-2 md:divide-x md:divide-y-0">
          <div className="px-5 py-4">
            <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
              Risk
            </p>
            <p className="mt-1.5 text-xs leading-relaxed text-[#111111]">
              {recommendation.risk}
            </p>
          </div>
          <div className="px-5 py-4">
            <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
              Idempotency reference
            </p>
            <p className="mt-1.5 font-mono text-xs text-[#111111]">
              {recommendation.idempotency_reference}
            </p>
          </div>
        </div>

        <div className="px-5 py-4">
          <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
            Preconditions
          </p>
          <ul className="mt-2 space-y-1">
            {recommendation.preconditions.map((pre) => (
              <li
                key={pre}
                className="text-xs text-[#111111] before:mr-2 before:text-[#777777] before:content-['—']"
              >
                {pre}
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  );
}
