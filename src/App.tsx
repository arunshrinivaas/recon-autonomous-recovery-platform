import React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { ReconProvider, useRecon } from "@/context/ReconContext";
import { LandingPage } from "@/pages/LandingPage";
import { OverviewPage } from "@/pages/OverviewPage";
import { RecoveryActivityPage } from "@/pages/RecoveryActivityPage";
import { SettingsPage } from "@/pages/SettingsPage";
import { SignInPage } from "@/pages/SignInPage";
import { TransactionDetailsPage } from "@/pages/TransactionDetailsPage";
import { TransactionsPage } from "@/pages/TransactionsPage";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

function ProtectedRoute({ children }: { children: React.ReactElement }) {
  const { session, demoMode, isAuthLoading } = useRecon();
  if (isAuthLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-white text-xs text-[#777777]">
        Verifying operator session...
      </div>
    );
  }
  if (!session && !demoMode) {
    return <Navigate to="/signin" replace />;
  }
  return children;
}

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <ReconProvider>
        <BrowserRouter>
          <Routes>
            <Route path="/" element={<LandingPage />} />
            <Route path="/signin" element={<SignInPage />} />
            <Route
              path="/app"
              element={
                <ProtectedRoute>
                  <OverviewPage />
                </ProtectedRoute>
              }
            />
            <Route
              path="/app/transactions"
              element={
                <ProtectedRoute>
                  <TransactionsPage />
                </ProtectedRoute>
              }
            />
            <Route
              path="/app/transactions/:id"
              element={
                <ProtectedRoute>
                  <TransactionDetailsPage />
                </ProtectedRoute>
              }
            />
            <Route
              path="/app/activity"
              element={
                <ProtectedRoute>
                  <RecoveryActivityPage />
                </ProtectedRoute>
              }
            />
            <Route
              path="/app/settings"
              element={
                <ProtectedRoute>
                  <SettingsPage />
                </ProtectedRoute>
              }
            />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </BrowserRouter>
      </ReconProvider>
    </QueryClientProvider>
  );
}

export default App;
