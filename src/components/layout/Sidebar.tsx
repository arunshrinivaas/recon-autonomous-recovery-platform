import {
  Activity,
  AlertTriangle,
  ArrowLeftRight,
  LayoutGrid,
  LogOut,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  User,
} from "lucide-react";
import { Link, useLocation } from "react-router-dom";
import { ReconLogo } from "@/components/layout/ReconLogo";
import { useRecon } from "@/context/ReconContext";
import { cn } from "@/lib/utils";

const NAV_ITEMS = [
  { to: "/app", label: "Overview", icon: LayoutGrid, exact: true },
  { to: "/app/transactions?status=awaiting_approval", label: "Incidents", icon: AlertTriangle, matchQuery: "status=awaiting_approval" },
  { to: "/app/transactions", label: "Transactions", icon: ArrowLeftRight },
  { to: "/app/activity", label: "Recovery activity", icon: Activity },
  { to: "/app/settings", label: "Settings", icon: Settings },
];

interface SidebarProps {
  collapsed: boolean;
  onToggleCollapse: () => void;
}

export function Sidebar({ collapsed, onToggleCollapse }: SidebarProps) {
  const location = useLocation();
  const { session, signOut } = useRecon();

  const isActive = (to: string, exact?: boolean, matchQuery?: string) => {
    const base = to.split("?")[0];
    if (exact) return location.pathname === base;
    if (matchQuery) {
      return location.pathname === base && location.search.includes(matchQuery);
    }
    if (base === "/app/transactions" && location.search.includes("status=awaiting_approval")) {
      return false;
    }
    return location.pathname.startsWith(base);
  };

  return (
    <>
      {/* Desktop & Tablet Sidebar */}
      <aside
        className={cn(
          "hidden md:flex md:flex-col md:shrink-0 border-r border-[#D8D8D8] bg-white transition-[width] duration-150",
          collapsed ? "md:w-16" : "md:w-60"
        )}
      >
        <div className="flex h-14 items-center justify-between border-b border-[#D8D8D8] px-4">
          {!collapsed ? (
            <Link to="/" className="focus:outline-none">
              <ReconLogo />
            </Link>
          ) : (
            <Link
              to="/"
              aria-label="RECON Home"
              className="mx-auto focus:outline-none"
            >
              <span className="text-xs font-semibold tracking-widest text-[#111111]">
                R
              </span>
            </Link>
          )}
          <button
            type="button"
            onClick={onToggleCollapse}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            className="hidden md:inline-flex lg:hidden p-1 text-[#777777] hover:text-[#111111]"
          >
            {collapsed ? (
              <PanelLeftOpen className="h-4 w-4" />
            ) : (
              <PanelLeftClose className="h-4 w-4" />
            )}
          </button>
        </div>

        <nav className="flex-1 space-y-0.5 p-2" aria-label="Main navigation">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = isActive(item.to, item.exact, item.matchQuery);
            return (
              <Link
                key={item.to}
                to={item.to}
                title={collapsed ? item.label : undefined}
                className={cn(
                  "flex items-center gap-3 px-3 py-2 text-[13px] font-medium transition-colors border",
                  active
                    ? "border-[#111111] bg-[#111111] text-white"
                    : "border-transparent text-[#111111] hover:bg-[#F7F7F7]",
                  collapsed && "justify-center px-0"
                )}
              >
                <Icon className="h-4 w-4 shrink-0" strokeWidth={1.75} />
                {!collapsed ? <span>{item.label}</span> : null}
              </Link>
            );
          })}
        </nav>

        <div className="border-t border-[#D8D8D8] p-3">
          {!collapsed ? (
            <div className="flex items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-2.5">
                <div className="flex h-7 w-7 shrink-0 items-center justify-center border border-[#D8D8D8] bg-[#F7F7F7]">
                  <User className="h-3.5 w-3.5 text-[#111111]" />
                </div>
                <div className="min-w-0">
                  <p className="truncate text-xs font-medium text-[#111111]">
                    {session?.user.name || "Not signed in"}
                  </p>
                  <p className="truncate text-[11px] text-[#777777]">
                    {session?.user.role || "Sign in required"}
                  </p>
                </div>
              </div>
              {session ? (
                <button
                  type="button"
                  onClick={signOut}
                  title="Sign out"
                  aria-label="Sign out"
                  className="p-1.5 text-[#777777] hover:text-[#111111]"
                >
                  <LogOut className="h-3.5 w-3.5" />
                </button>
              ) : null}
            </div>
          ) : (
            <div className="flex justify-center">
              <Link
                to="/app/settings"
                aria-label="User profile"
                className="flex h-7 w-7 items-center justify-center border border-[#D8D8D8] bg-[#F7F7F7]"
              >
                <User className="h-3.5 w-3.5 text-[#111111]" />
              </Link>
            </div>
          )}
        </div>
      </aside>

      {/* Mobile Bottom Navigation */}
      <nav
        aria-label="Mobile navigation"
        className="fixed bottom-0 left-0 right-0 z-40 grid grid-cols-5 border-t border-[#D8D8D8] bg-white md:hidden"
      >
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const active = isActive(item.to, item.exact, item.matchQuery);
          return (
            <Link
              key={item.to}
              to={item.to}
              className={cn(
                "flex flex-col items-center justify-center gap-1 py-2.5 text-[10px] font-medium",
                active ? "bg-[#111111] text-white" : "text-[#777777]"
              )}
            >
              <Icon className="h-4 w-4" strokeWidth={1.75} />
              <span className="truncate">{item.label.split(" ")[0]}</span>
            </Link>
          );
        })}
      </nav>
    </>
  );
}
