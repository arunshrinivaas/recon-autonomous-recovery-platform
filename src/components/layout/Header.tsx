import { RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";
import { ReconLogo } from "@/components/layout/ReconLogo";
import { useRecon } from "@/context/ReconContext";

interface HeaderProps {
  title: string;
  onRefresh?: () => void;
  isRefreshing?: boolean;
}

export function Header({ title, onRefresh, isRefreshing }: HeaderProps) {
  const { demoMode, session } = useRecon();

  return (
    <header className="sticky top-0 z-30 border-b border-[#D8D8D8] bg-white">
      {demoMode ? (
        <div className="border-b border-[#111111] bg-[#111111] px-4 py-1.5 text-center text-[11px] font-medium tracking-wide text-white">
          DEMONSTRATION MODE — SIMULATED TRANSACTION DATA (NOT LIVE PRODUCTION)
        </div>
      ) : null}
      <div className="flex h-14 items-center justify-between gap-4 px-4 sm:px-6 lg:px-8">
        <div className="flex items-center gap-3 min-w-0">
          <Link to="/" className="md:hidden shrink-0">
            <ReconLogo />
          </Link>
          <span className="hidden md:inline-block text-xs font-medium uppercase tracking-[0.08em] text-[#777777] truncate">
            {title}
          </span>
        </div>

        <div className="flex items-center gap-3 shrink-0">
          {!session ? (
            <Link
              to="/signin"
              className="border border-[#111111] bg-[#111111] px-3 py-1.5 text-xs font-medium text-white"
            >
              Sign in
            </Link>
          ) : null}
          {onRefresh ? (
            <button
              type="button"
              onClick={onRefresh}
              disabled={isRefreshing}
              className="inline-flex items-center gap-1.5 border border-[#D8D8D8] bg-white px-3 py-1.5 text-xs font-medium text-[#111111] hover:border-[#111111] disabled:opacity-50"
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${isRefreshing ? "animate-spin" : ""}`}
              />
              <span className="hidden sm:inline">Refresh</span>
            </button>
          ) : null}
        </div>
      </div>
    </header>
  );
}
