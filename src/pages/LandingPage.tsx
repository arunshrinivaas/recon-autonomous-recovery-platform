import { ArrowRight, Check, Lock, ShieldCheck } from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { ReconLogo } from "@/components/layout/ReconLogo";
import { useRecon } from "@/context/ReconContext";

export function LandingPage() {
  const navigate = useNavigate();
  const { setDemoMode } = useRecon();

  const handleExploreDemo = () => {
    setDemoMode(true);
    navigate("/app");
  };

  return (
    <div className="min-h-screen bg-white text-[#111111]">
      {/* Navigation */}
      <header className="sticky top-0 z-30 border-b border-[#D8D8D8] bg-white">
        <div className="mx-auto flex h-16 max-w-6xl items-center justify-between px-4 sm:px-6 lg:px-8">
          <Link to="/" className="focus:outline-none">
            <ReconLogo />
          </Link>

          <nav
            aria-label="Primary"
            className="hidden items-center gap-8 text-xs font-medium text-[#777777] md:flex"
          >
            <a href="#product" className="hover:text-[#111111] transition-colors">
              Product
            </a>
            <a
              href="#how-it-works"
              className="hover:text-[#111111] transition-colors"
            >
              How it works
            </a>
            <a
              href="#security"
              className="hover:text-[#111111] transition-colors"
            >
              Security
            </a>
          </nav>

          <div className="flex items-center gap-3">
            <Link
              to="/signin"
              className="px-3 py-2 text-xs font-medium text-[#111111] hover:text-[#777777]"
            >
              Sign in
            </Link>
            <Link
              to="/app"
              className="border border-[#111111] bg-[#111111] px-4 py-2 text-xs font-medium text-white hover:bg-[#111111]/90"
            >
              Get started
            </Link>
          </div>
        </div>
      </header>

      {/* Hero */}
      <section className="border-b border-[#D8D8D8]">
        <div className="mx-auto max-w-6xl px-4 py-16 sm:px-6 sm:py-24 lg:px-8 lg:py-28">
          <p className="text-[11px] font-medium uppercase tracking-[0.16em] text-[#777777]">
            Transaction Investigation & Automated Recovery
          </p>
          <h1 className="mt-6 font-serif text-6xl leading-[0.95] tracking-tight text-[#111111] sm:text-7xl lg:text-8xl">
            TRANSACTIONS.
            <br />
            MADE RIGHT.
          </h1>
          <p className="mt-8 max-w-xl text-base leading-relaxed text-[#777777] sm:text-lg">
            Intelligent transaction monitoring, verification and recovery. One
            approval. Everything else handled.
          </p>

          <div className="mt-10 flex flex-wrap items-center gap-3">
            <Link
              to="/app"
              className="inline-flex items-center gap-2 border border-[#111111] bg-[#111111] px-6 py-3 text-xs font-medium text-white hover:bg-[#111111]/90"
            >
              <span>Get started</span>
              <ArrowRight className="h-3.5 w-3.5" />
            </Link>
            <button
              type="button"
              onClick={handleExploreDemo}
              className="inline-flex items-center border border-[#D8D8D8] bg-white px-6 py-3 text-xs font-medium text-[#111111] hover:border-[#111111]"
            >
              Explore demonstration
            </button>
          </div>
        </div>
      </section>

      {/* Product — Geometric Grid */}
      <section id="product" className="border-b border-[#D8D8D8]">
        <div className="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8">
          <div className="grid grid-cols-1 divide-y divide-[#D8D8D8] md:grid-cols-3 md:divide-x md:divide-y-0 border-x border-[#D8D8D8]">
            <div className="p-8">
              <p className="text-[11px] font-medium uppercase tracking-[0.14em] text-[#777777]">
                01 / Detection
              </p>
              <h2 className="mt-4 font-serif text-3xl text-[#111111]">
                Continuous ledger parity
              </h2>
              <p className="mt-3 text-sm leading-relaxed text-[#777777]">
                Cross-references payment provider captures against commerce
                order records in real time to surface orphaned payments,
                duplicate charges, and missed webhooks.
              </p>
            </div>

            <div className="p-8">
              <p className="text-[11px] font-medium uppercase tracking-[0.14em] text-[#777777]">
                02 / Investigation
              </p>
              <h2 className="mt-4 font-serif text-3xl text-[#111111]">
                Evidence before action
              </h2>
              <p className="mt-3 text-sm leading-relaxed text-[#777777]">
                Every discrepancy is paired with verifiable provider logs,
                duplicate checks, settlement status, and a scoped recovery plan
                with an idempotency key.
              </p>
            </div>

            <div className="p-8">
              <p className="text-[11px] font-medium uppercase tracking-[0.14em] text-[#777777]">
                03 / Recovery
              </p>
              <h2 className="mt-4 font-serif text-3xl text-[#111111]">
                Closed-loop verification
              </h2>
              <p className="mt-3 text-sm leading-relaxed text-[#777777]">
                Approved recoveries execute atomically, run independent
                post-execution checks, and remain open until final human
                confirmation is recorded.
              </p>
            </div>
          </div>
        </div>
      </section>

      {/* How it works — Recovery Workflow */}
      <section id="how-it-works" className="border-b border-[#D8D8D8] bg-[#F7F7F7]">
        <div className="mx-auto max-w-6xl px-4 py-16 sm:px-6 sm:py-20 lg:px-8">
          <div className="max-w-2xl">
            <p className="text-[11px] font-medium uppercase tracking-[0.14em] text-[#777777]">
              Workflow
            </p>
            <h2 className="mt-3 font-serif text-4xl text-[#111111] sm:text-5xl">
              Four deterministic stages from discrepancy to closure.
            </h2>
          </div>

          <div className="mt-12 grid grid-cols-1 border border-[#D8D8D8] bg-white sm:grid-cols-2 lg:grid-cols-4 divide-y sm:divide-y-0 sm:divide-x divide-[#D8D8D8]">
            {[
              {
                step: "01",
                title: "Detect",
                body: "Identify payment-to-order mismatches and isolate affected references.",
              },
              {
                step: "02",
                title: "Verify",
                body: "Corroborate provider settlement, order database, and duplicate risk.",
              },
              {
                step: "03",
                title: "Approve",
                body: "Authorize the exact idempotent operation with backend enforcement.",
              },
              {
                step: "04",
                title: "Confirm",
                body: "Review independent checks and record final operator sign-off.",
              },
            ].map((item) => (
              <div key={item.step} className="p-6">
                <span className="font-mono text-xs text-[#777777]">
                  {item.step}
                </span>
                <h3 className="mt-3 text-base font-medium text-[#111111]">
                  {item.title}
                </h3>
                <p className="mt-2 text-xs leading-relaxed text-[#777777]">
                  {item.body}
                </p>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* Security & Human Approval */}
      <section id="security" className="border-b border-[#D8D8D8]">
        <div className="mx-auto max-w-6xl px-4 py-16 sm:px-6 sm:py-20 lg:px-8">
          <div className="grid grid-cols-1 gap-10 lg:grid-cols-12 lg:items-start">
            <div className="lg:col-span-5">
              <p className="text-[11px] font-medium uppercase tracking-[0.14em] text-[#777777]">
                Security & Governance
              </p>
              <h2 className="mt-3 font-serif text-4xl text-[#111111] sm:text-5xl">
                Human authority at every state transition.
              </h2>
              <p className="mt-4 text-sm leading-relaxed text-[#777777]">
                RECON never mutates financial state without authenticated
                backend approval. Every recovery operation is idempotent,
                auditable, and verified against both systems before closure.
              </p>
            </div>

            <div className="lg:col-span-7 border border-[#D8D8D8] divide-y divide-[#D8D8D8]">
              {[
                {
                  icon: Lock,
                  title: "Backend-enforced authorization",
                  detail:
                    "Approvals and rejections are validated server-side against authenticated operator sessions.",
                },
                {
                  icon: ShieldCheck,
                  title: "Idempotent execution guarantees",
                  detail:
                    "Every recovery plan carries a deterministic idempotency reference to prevent duplicate mutations.",
                },
                {
                  icon: Check,
                  title: "Dual manual verification before closure",
                  detail:
                    "Incidents remain open until the operator confirms both payment provider and commerce system state.",
                },
              ].map((item) => {
                const Icon = item.icon;
                return (
                  <div key={item.title} className="flex items-start gap-4 p-6">
                    <div className="flex h-8 w-8 shrink-0 items-center justify-center border border-[#D8D8D8] bg-[#F7F7F7]">
                      <Icon className="h-4 w-4 text-[#111111]" strokeWidth={1.75} />
                    </div>
                    <div>
                      <h3 className="text-sm font-medium text-[#111111]">
                        {item.title}
                      </h3>
                      <p className="mt-1 text-xs leading-relaxed text-[#777777]">
                        {item.detail}
                      </p>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </section>

      {/* Final CTA */}
      <section>
        <div className="mx-auto flex max-w-6xl flex-col items-start justify-between gap-6 px-4 py-16 sm:flex-row sm:items-center sm:px-6 lg:px-8">
          <div>
            <h2 className="font-serif text-3xl text-[#111111] sm:text-4xl">
              Ready for controlled reconciliation.
            </h2>
            <p className="mt-1 text-sm text-[#777777]">
              Sign in to your workspace or inspect the demonstration environment.
            </p>
          </div>
          <div className="flex flex-wrap gap-3">
            <Link
              to="/signin"
              className="border border-[#D8D8D8] bg-white px-5 py-2.5 text-xs font-medium text-[#111111] hover:border-[#111111]"
            >
              Sign in
            </Link>
            <Link
              to="/app"
              className="border border-[#111111] bg-[#111111] px-5 py-2.5 text-xs font-medium text-white hover:bg-[#111111]/90"
            >
              Get started
            </Link>
          </div>
        </div>
      </section>

      <footer className="border-t border-[#D8D8D8] py-6">
        <div className="mx-auto flex max-w-6xl items-center justify-between px-4 text-xs text-[#777777] sm:px-6 lg:px-8">
          <span>RECON Financial Operations</span>
          <span>Monochromatic Operational Interface</span>
        </div>
      </footer>
    </div>
  );
}
