import { ChevronDown, ChevronUp } from "lucide-react";
import { useState } from "react";
import type { InvestigationFindings } from "@/types/recon";

export function EvidencePanel({
  findings,
}: {
  findings: InvestigationFindings;
}) {
  const [expanded, setExpanded] = useState(true);

  return (
    <section
      aria-labelledby="investigation-findings-heading"
      className="border border-[#D8D8D8] bg-white"
    >
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        aria-expanded={expanded}
        className="flex w-full items-center justify-between px-5 py-4 text-left hover:bg-[#F7F7F7]/60"
      >
        <div>
          <h2
            id="investigation-findings-heading"
            className="text-xs font-medium uppercase tracking-[0.12em] text-[#111111]"
          >
            Investigation findings
          </h2>
          <p className="mt-0.5 text-xs text-[#777777]">
            Confidence: {findings.confidence_strength}
          </p>
        </div>
        {expanded ? (
          <ChevronUp className="h-4 w-4 text-[#777777]" />
        ) : (
          <ChevronDown className="h-4 w-4 text-[#777777]" />
        )}
      </button>

      {expanded ? (
        <div className="border-t border-[#D8D8D8] divide-y divide-[#D8D8D8]">
          <div className="px-5 py-4">
            <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
              What was discovered
            </p>
            <p className="mt-1.5 text-sm leading-relaxed text-[#111111]">
              {findings.discovered}
            </p>
          </div>

          <div className="px-5 py-4">
            <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
              Evidence sources
            </p>
            <ul className="mt-2 space-y-1.5">
              {findings.evidence_sources.map((source) => (
                <li
                  key={source}
                  className="font-mono text-xs text-[#111111] before:mr-2 before:content-['—']"
                >
                  {source}
                </li>
              ))}
            </ul>
          </div>

          <div className="grid grid-cols-1 divide-y divide-[#D8D8D8] md:grid-cols-2 md:divide-x md:divide-y-0">
            <div className="px-5 py-4">
              <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
                Root-cause hypothesis
              </p>
              <p className="mt-1.5 text-xs leading-relaxed text-[#111111]">
                {findings.root_cause_hypothesis}
              </p>
            </div>
            <div className="px-5 py-4">
              <p className="text-[11px] font-medium uppercase tracking-wider text-[#777777]">
                Business impact
              </p>
              <p className="mt-1.5 text-xs leading-relaxed text-[#111111]">
                {findings.business_impact}
              </p>
            </div>
          </div>
        </div>
      ) : null}
    </section>
  );
}
