import React, { createContext, useContext, useEffect, useState } from "react";
import { reconApi, resetDemoState } from "@/api/client";
import type { AuthSession } from "@/types/recon";

interface ReconContextValue {
  session: AuthSession | null;
  demoMode: boolean;
  isAuthLoading: boolean;
  setSession: (session: AuthSession | null) => void;
  setDemoMode: (enabled: boolean) => void;
  signOut: () => void;
}

const ReconContext = createContext<ReconContextValue | undefined>(undefined);

const DEMO_STORAGE_KEY = "recon_demo_mode";

export function ReconProvider({ children }: { children: React.ReactNode }) {
  const [session, setSessionState] = useState<AuthSession | null>(null);
  const [demoMode, setDemoModeState] = useState<boolean>(() => {
    const envDemo = import.meta.env.VITE_DEMO_MODE === "true";
    try {
      const stored = localStorage.getItem(DEMO_STORAGE_KEY);
      return stored !== null ? stored === "true" : envDemo;
    } catch {
      return envDemo;
    }
  });
  const [isAuthLoading, setIsAuthLoading] = useState<boolean>(() => !demoMode);

  useEffect(() => {
    // Clean up any legacy localStorage token if present
    try {
      localStorage.removeItem("recon_auth_session");
    } catch {
      // ignore
    }

    if (demoMode) {
      setIsAuthLoading(false);
      return;
    }

    let cancelled = false;
    setIsAuthLoading(true);
    void reconApi.getCurrentSession().then((restored) => {
      if (!cancelled) {
        setSessionState(restored);
        setIsAuthLoading(false);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [demoMode]);

  const setSession = (next: AuthSession | null) => {
    setSessionState(next);
  };

  const setDemoMode = (enabled: boolean) => {
    try {
      localStorage.setItem(DEMO_STORAGE_KEY, String(enabled));
    } catch {
      // ignore
    }
    if (enabled) {
      resetDemoState();
      if (!session) {
        setSessionState({
          token: "demo_session_token",
          user: {
            name: "Demo Operator",
            email: "operator@recon.demo",
            role: "Financial Controller (Demo)",
          },
        });
      }
    } else if (session?.token === "demo_session_token") {
      setSessionState(null);
    }
    setDemoModeState(enabled);
  };

  const signOut = () => {
    if (!demoMode) {
      void reconApi.logout();
    }
    setSessionState(null);
    if (demoMode) {
      setDemoModeState(false);
      try {
        localStorage.setItem(DEMO_STORAGE_KEY, "false");
      } catch {
        // ignore
      }
    }
  };

  return (
    <ReconContext.Provider
      value={{ session, demoMode, isAuthLoading, setSession, setDemoMode, signOut }}
    >
      {children}
    </ReconContext.Provider>
  );
}

export function useRecon(): ReconContextValue {
  const ctx = useContext(ReconContext);
  if (!ctx) {
    throw new Error("useRecon must be used within ReconProvider");
  }
  return ctx;
}
