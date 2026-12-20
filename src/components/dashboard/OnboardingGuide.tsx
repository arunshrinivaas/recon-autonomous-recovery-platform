import { ChevronDown, ChevronUp } from "lucide-react";
import { useEffect, useState } from "react";

const STORAGE_PREFIX = "recon_onboarding_collapsed:";

const STEPS = [
  {
    num: "01",
    title: "Monitor",
    detail: "Continuously ingests payment, order, and inventory events from AUREN & Kafka.",
  },
  {
    num: "02",
    title: "Detect",
    detail: "Flags missing orders, payment contradictions, and fulfilment/inventory conflicts.",
  },
  {
    num: "03",
    title: "Investigate",
    detail: "Specialist agents & RAG runbooks separate confirmed facts from hypotheses.",
  },
  {
    num: "04",
    title: "Approve",
    detail: "Requires authenticated operator authorization before any state-changing recovery.",
  },
  {
    num: "05",
    title: "Verify",
    detail: "Independently confirms the target system state before closing an incident.",
  },
];

export function OnboardingGuide({
  operatorKey = "anonymous",
}: {
  operatorKey?: string;
}) {
  const storageKey = `${STORAGE_PREFIX}${operatorKey.toLowerCase()}`;
  const [collapsed, setCollapsed] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem(storageKey) === "1";
    } catch {
      return false;
    }
  });

  useEffect(() => {
    try {
      setCollapsed(window.localStorage.getItem(storageKey) === "1");
    } catch {
      setCollapsed(false);
    }
  }, [storageKey]);

  const toggle = () => {
    const next = !collapsed;
    setCollapsed(next);
    try {
      window.localStorage.setItem(storageKey, next ? "1" : "0");
    } catch {
      // ignore storage errors
    }
  };

  return (
    <section
      aria-labelledby="onboarding-guide-heading"
      className="mb-6 border border-[#D8D8D8] bg-white"
    >
      <button
        type="button"
        onClick={toggle}
        aria-expanded={!collapsed}
        className="flex w-full items-center justify-between px-4 py-3 text-left hover:bg-[#F7F7F7]/60"
      >
        <div>
          <h2
            id="onboarding-guide-heading"
            className="text-xs font-medium uppercase tracking-[0.12em] text-[#111111]"
          >
            How RECON works
          </h2>
          <p className="mt-0.5 text-xs text-[#777777]">
            Autonomous e-commerce operations: monitor, diagnose, authorize, and
            independently verify.
          </p>
        </div>
        {collapsed ? (
          <ChevronDown className="h-4 w-4 text-[#777777]" />
        ) : (
          <ChevronUp className="h-4 w-4 text-[#777777]" />
        )}
      </button>

      {!collapsed ? (
        <div className="grid grid-cols-1 gap-px border-t border-[#D8D8D8] bg-[#D8D8D8] sm:grid-cols-2 lg:grid-cols-5">
          {STEPS.map((s, idx) => (
            <div
              key={s.num}
              className={`bg-white px-4 py-3 ${
                idx === STEPS.length - 1 ? "sm:col-span-2 lg:col-span-1" : ""
              }`}
            >
              <span className="font-mono text-[10px] text-[#777777]">
                {s.num}
              </span>
              <p className="mt-0.5 text-xs font-medium text-[#111111]">
                {s.title}
              </p>
              <p className="mt-1 text-[11px] leading-relaxed text-[#777777]">
                {s.detail}
              </p>
            </div>
          ))}
        </div>
      ) : null}
    </section>
  );
}
