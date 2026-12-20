import { Link } from "react-router-dom";
import { EmptyState } from "@/components/ui/StatePanels";
import { StatusLabel } from "@/components/ui/StatusLabel";
import { formatTimestamp } from "@/lib/utils";
import type { RecoveryActivityRecord } from "@/types/recon";

export function RecentActivity({
  activities,
}: {
  activities: RecoveryActivityRecord[];
}) {
  return (
    <section aria-labelledby="recent-activity-heading" className="mt-10">
      <div className="flex items-center justify-between border-b border-[#D8D8D8] pb-3">
        <h2
          id="recent-activity-heading"
          className="text-sm font-medium text-[#111111]"
        >
          Recent activity
        </h2>
        <Link
          to="/app/activity"
          className="text-xs font-medium text-[#777777] hover:text-[#111111]"
        >
          View all
        </Link>
      </div>

      {activities.length === 0 ? (
        <div className="mt-4">
          <EmptyState
            title="No recent recovery operations"
            description="Completed and pending recovery operations will appear here once initiated."
          />
        </div>
      ) : (
        <div className="mt-4 border border-[#D8D8D8] bg-white divide-y divide-[#D8D8D8]">
          {activities.map((act) => (
            <div
              key={act.id}
              className="flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
            >
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <Link
                    to={`/app/transactions/${act.transaction_id}`}
                    className="font-mono text-xs font-medium text-[#111111] hover:underline"
                  >
                    {act.transaction_reference}
                  </Link>
                  <span className="text-xs text-[#777777]">·</span>
                  <span className="font-mono text-[11px] text-[#777777]">
                    {act.recovery_reference}
                  </span>
                </div>
                <p className="mt-0.5 text-xs text-[#777777] truncate">
                  {act.operation_performed}
                </p>
              </div>

              <div className="flex items-center justify-between gap-4 sm:justify-end shrink-0">
                <span className="font-mono text-[11px] text-[#777777] tabular-nums">
                  {formatTimestamp(act.execution_timestamp)}
                </span>
                <StatusLabel status={act.status} />
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
