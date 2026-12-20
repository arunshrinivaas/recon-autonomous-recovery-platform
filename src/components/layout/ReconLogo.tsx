import { cn } from "@/lib/utils";

export function ReconLogo({ className }: { className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-2.5 select-none", className)}>
      <svg
        width="18"
        height="18"
        viewBox="0 0 18 18"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        aria-hidden="true"
      >
        <rect x="1" y="1" width="16" height="16" stroke="#111111" strokeWidth="1.5" />
        <line x1="1" y1="9" x2="17" y2="9" stroke="#111111" strokeWidth="1.2" />
        <rect x="5" y="5" width="8" height="8" fill="#111111" />
      </svg>
      <span className="text-sm font-semibold tracking-[0.18em] text-[#111111]">
        RECON
      </span>
    </span>
  );
}
