import { Check } from "lucide-react";
import type { ExecutionReport as ExecutionReportType } from "@/types/recon";

export function ExecutionReport({ report }: { report: ExecutionReportType }) {
  return (
    <section
      aria-labelledby="execution-report-heading"
      className="border border-[#111111] bg-white"
    >
      <div className="flex flex-col gap-2 border-b border-[#D8D8D8] bg-[#F7F7F7] px-5 py-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-2.5">
          <div className="flex h-6 w-6 items-center justify-center bg-[#111111] text-white">
            <Check className="h-3.5 w-3.5" strokeWidth={2} />
          </div>
          <h2
            id="execution-report-heading"
            className="text-sm font-medium text-[#111111]"
          >
            Recovery completed.
          </h2>
        </div>
        <span className="font-mono text-xs text-[#777777]">
          Ref: <strong className="text-[#111111]">{report.recovery_reference}</strong>
        </span>
      </div>

      <div className="divide-y divide-[#D8D8D8]">
        <div className="grid grid-cols-1 divide-y divide-[#D8D8D8] md:grid-cols-2 md:divide-x md:divide-y-0">
          <div className="px-5 py-4">
            <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
              Original transaction
            </p>
            <p className="mt-1 font-mono text-xs text-[#111111]">
              {report.original_transaction}
            </p>
          </div>
          <div className="px-5 py-4">
            <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
              Recovery operation executed
            </p>
            <p className="mt-1 text-xs font-medium text-[#111111]">
              {report.recovery_operation_executed}
            </p>
          </div>
        </div>

        <div className="px-5 py-4">
          <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
            Records created or updated
          </p>
          <ul className="mt-2 space-y-1">
            {report.records_affected.map((rec) => (
              <li
                key={rec}
                className="font-mono text-xs text-[#111111] before:mr-2 before:text-[#777777] before:content-['—']"
              >
                {rec}
              </li>
            ))}
          </ul>
        </div>

        {report.event_publication_result ? (
          <div className="px-5 py-4">
            <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
              Event publication result
            </p>
            <p className="mt-1 font-mono text-xs text-[#111111]">
              {report.event_publication_result}
            </p>
          </div>
        ) : null}

        <div className="px-5 py-4">
          <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
            Independent verification results
          </p>
          <ul className="mt-2 space-y-1.5">
            {report.independent_verification_results.map((item) => (
              <li key={item} className="flex items-start gap-2 text-xs text-[#111111]">
                <Check className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#111111]" />
                <span>{item}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  );
}
