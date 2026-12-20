import { formatTimestamp } from "@/lib/utils";
import type { IncidentAuditItem } from "@/types/recon";

export function IncidentAuditTimeline({
  items,
  isLoading,
}: {
  items: IncidentAuditItem[];
  isLoading?: boolean;
}) {
  return (
    <section
      aria-labelledby="incident-audit-heading"
      className="border border-[#D8D8D8] bg-white"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#D8D8D8] bg-[#F7F7F7] px-5 py-3">
        <div>
          <h2
            id="incident-audit-heading"
            className="text-xs font-medium uppercase tracking-[0.12em] text-[#111111]"
          >
            Incident audit timeline
          </h2>
          <p className="mt-0.5 text-xs text-[#777777]">
            Immutable chronological record of autonomous system steps and human
            authorizations.
          </p>
        </div>
        <span className="font-mono text-[11px] text-[#777777]">
          {items.length} event(s)
        </span>
      </div>

      {isLoading ? (
        <div className="px-5 py-4 text-xs text-[#777777]">
          Loading audit trail...
        </div>
      ) : items.length === 0 ? (
        <div className="px-5 py-4 text-xs text-[#777777]">
          No audit events recorded for this incident yet.
        </div>
      ) : (
        <ol className="divide-y divide-[#D8D8D8]">
          {items.map((item) => (
            <li
              key={item.id}
              className="flex flex-col gap-2 px-5 py-3 sm:flex-row sm:items-center sm:justify-between"
            >
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    className={`border px-1.5 py-0.5 font-mono text-[10px] ${
                      item.actor_type === "HUMAN"
                        ? "border-[#111111] bg-[#111111] text-white"
                        : "border-[#D8D8D8] bg-[#F7F7F7] text-[#111111]"
                    }`}
                  >
                    {item.actor_type}
                  </span>
                  <span className="text-xs font-medium text-[#111111]">
                    {item.description}
                  </span>
                </div>
                <p className="mt-1 font-mono text-[11px] text-[#777777]">
                  {item.action} · Actor: {item.actor}
                </p>
              </div>
              <span className="shrink-0 font-mono text-[11px] text-[#777777] tabular-nums">
                {formatTimestamp(item.created_at)}
              </span>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
