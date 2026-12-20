import React, { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, reconApi } from "@/api/client";
import { ReconLogo } from "@/components/layout/ReconLogo";
import { useRecon } from "@/context/ReconContext";

export function SignInPage() {
  const navigate = useNavigate();
  const { demoMode, setDemoMode, setSession } = useRecon();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setIsSubmitting(true);
    try {
      const session = await reconApi.login(email, password, demoMode);
      setSession(session);
      navigate("/app");
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.message);
      } else {
        setError("Authentication failed.");
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleDemoEntry = () => {
    setDemoMode(true);
    navigate("/app");
  };

  return (
    <div className="flex min-h-screen flex-col bg-white text-[#111111]">
      <header className="border-b border-[#D8D8D8]">
        <div className="mx-auto flex h-16 max-w-6xl items-center justify-between px-4 sm:px-6 lg:px-8">
          <Link to="/">
            <ReconLogo />
          </Link>
          <Link to="/" className="text-xs font-medium text-[#777777] hover:text-[#111111]">
            Back to overview
          </Link>
        </div>
      </header>

      <main className="flex flex-1 items-center justify-center px-4 py-12">
        <div className="w-full max-w-sm border border-[#D8D8D8] bg-white p-8">
          <h1 className="font-serif text-3xl text-[#111111]">Sign in to RECON</h1>
          <p className="mt-2 text-xs leading-relaxed text-[#777777]">
            Sign in with your RECON operator account to review and approve
            recovery operations.
          </p>

          {error ? (
            <div className="mt-4 border border-[#111111] bg-[#F7F7F7] p-3 text-xs text-[#111111]">
              {error}
            </div>
          ) : null}

          <form onSubmit={handleSubmit} className="mt-6 space-y-4">
            <div>
              <label
                htmlFor="email"
                className="block text-[11px] font-medium uppercase tracking-wider text-[#777777]"
              >
                Work email
              </label>
              <input
                id="email"
                type="email"
                required={!demoMode}
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="controller@company.com"
                className="mt-1.5 w-full border border-[#D8D8D8] bg-white px-3 py-2 text-sm text-[#111111] placeholder:text-[#777777]/60 focus:border-[#111111] focus:outline-none"
              />
            </div>

            <div>
              <label
                htmlFor="password"
                className="block text-[11px] font-medium uppercase tracking-wider text-[#777777]"
              >
                Password
              </label>
              <input
                id="password"
                type="password"
                required={!demoMode}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="••••••••••••"
                className="mt-1.5 w-full border border-[#D8D8D8] bg-white px-3 py-2 text-sm text-[#111111] placeholder:text-[#777777]/60 focus:border-[#111111] focus:outline-none"
              />
            </div>

            <button
              type="submit"
              disabled={isSubmitting}
              className="w-full border border-[#111111] bg-[#111111] px-4 py-2.5 text-xs font-medium text-white hover:bg-[#111111]/90 disabled:opacity-50"
            >
              {isSubmitting ? "Signing in..." : "Sign in"}
            </button>
          </form>

          <div className="mt-6 border-t border-[#D8D8D8] pt-5">
            <p className="text-[11px] text-[#777777]">
              No live backend running locally?
            </p>
            <button
              type="button"
              onClick={handleDemoEntry}
              className="mt-2 w-full border border-[#D8D8D8] bg-[#F7F7F7] px-4 py-2 text-xs font-medium text-[#111111] hover:border-[#111111]"
            >
              Enter Demonstration Mode
            </button>
          </div>
        </div>
      </main>
    </div>
  );
}
