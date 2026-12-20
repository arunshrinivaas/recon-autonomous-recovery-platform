import type { OverviewMetricsData } from "@/types/recon";

export function OverviewMetrics({ data }: { data: OverviewMetricsData }) {
  const items = [
    {
      label: "Transactions monitored",
      value: data.transactions_monitored.toLocaleString("en-IN"),
    },
    {
      label: "Transactions requiring attention",
      value: data.transactions_requiring_attention.toLocaleString("en-IN"),
    },
    {
      label: "Recoveries awaiting approval",
      value: data.recoveries_awaiting_approval.toLocaleString("en-IN"),
    },
    {
      label: "Successfully recovered transactions",
      value: data.successfully_recovered_transactions.toLocaleString("en-IN"),
    },
  ];

  return (
    <section aria-label="Key metrics">
      <div className="grid grid-cols-1 gap-px border border-[#D8D8D8] bg-[#D8D8D8] sm:grid-cols-2 lg:grid-cols-4">
        {items.map((item) => (
          <div key={item.label} className="bg-white p-5">
            <p className="text-[11px] font-medium text-[#777777]">
              {item.label}
            </p>
            <p className="mt-2 font-mono text-2xl font-medium tracking-tight text-[#111111] tabular-nums">
              {item.value}
            </p>
          </div>
        ))}
      </div>
    </section>
  );
}
