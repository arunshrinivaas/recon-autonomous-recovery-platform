import {
  AlertCircle,
  Check,
  Clock,
  Loader2,
  Minus,
  ShieldCheck,
  X,
} from "lucide-react";
import { cn } from "@/lib/utils";

type StatusVariant =
  | "requires_attention"
  | "awaiting_approval"
  | "approved"
  | "executing"
  | "pending_confirmation"
  | "awaiting_verification"
  | "recovered"
  | "rejected"
  | "failed"
  | "manual_intervention"
  | "pending"
  | "verified"
  | "mismatch"
  | "confirmed"
  | "not_required";

const STATUS_CONFIG: Record<
  StatusVariant,
  { label: string; filled?: boolean; dashed?: boolean }
> = {
  requires_attention: { label: "Requires attention" },
  awaiting_approval: { label: "Awaiting approval" },
  approved: { label: "Approved" },
  executing: { label: "Executing", dashed: true },
  pending_confirmation: { label: "Pending confirmation", dashed: true },
  awaiting_verification: { label: "Awaiting verification", dashed: true },
  recovered: { label: "Recovered", filled: true },
  rejected: { label: "Rejected" },
  failed: { label: "Failed" },
  manual_intervention: { label: "Manual intervention" },
  pending: { label: "Pending", dashed: true },
  verified: { label: "Verified", filled: true },
  mismatch: { label: "Mismatch" },
  confirmed: { label: "Confirmed", filled: true },
  not_required: { label: "Not required" },
};

function renderStatusIcon(variant: StatusVariant) {
  switch (variant) {
    case "recovered":
    case "verified":
    case "confirmed":
      return <Check className="h-3 w-3 shrink-0" strokeWidth={2} />;
    case "requires_attention":
    case "mismatch":
    case "failed":
    case "manual_intervention":
      return <AlertCircle className="h-3 w-3 shrink-0" strokeWidth={1.75} />;
    case "awaiting_approval":
    case "pending_confirmation":
    case "awaiting_verification":
    case "pending":
      return <Clock className="h-3 w-3 shrink-0" strokeWidth={1.75} />;
    case "executing":
      return <Loader2 className="h-3 w-3 shrink-0 animate-spin" strokeWidth={1.75} />;
    case "rejected":
      return <X className="h-3 w-3 shrink-0" strokeWidth={1.75} />;
    case "approved":
      return <ShieldCheck className="h-3 w-3 shrink-0" strokeWidth={1.75} />;
    default:
      return <Minus className="h-3 w-3 shrink-0" strokeWidth={1.75} />;
  }
}

export function StatusLabel({
  status,
  className,
}: {
  status: string;
  className?: string;
}) {
  const key = (status in STATUS_CONFIG ? status : "pending") as StatusVariant;
  const cfg = STATUS_CONFIG[key];

  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 px-2 py-0.5 text-[11px] font-medium tracking-tight whitespace-nowrap border",
        cfg.filled
          ? "bg-[#111111] text-white border-[#111111]"
          : cfg.dashed
          ? "bg-[#F7F7F7] text-[#111111] border-dashed border-[#777777]"
          : "bg-white text-[#111111] border-[#D8D8D8]",
        className
      )}
    >
      {renderStatusIcon(key)}
      <span>{cfg.label}</span>
    </span>
  );
}
