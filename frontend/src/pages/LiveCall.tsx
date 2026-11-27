import { useEffect, useState } from "react";
import { CallPanel } from "../components/call/CallPanel";
import { fetchBackendHealth } from "../services/health";
import type { HealthStatus } from "../types/health";

export function LiveCall() {
  const appName = import.meta.env.VITE_APP_NAME ?? "Nirikshan Voice Agent";
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    fetchBackendHealth()
      .then((data) => {
        if (active) {
          setHealth(data);
          setHealthError(null);
        }
      })
      .catch((err: unknown) => {
        if (active) {
          setHealthError(
            err instanceof Error ? err.message : "Backend unavailable"
          );
        }
      });
    return () => {
      active = false;
    };
  }, []);

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="border-b border-slate-800 bg-slate-900/70">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center justify-between gap-4 px-6 py-4">
          <div className="flex items-center gap-3">
            <span className="inline-flex h-9 w-9 items-center justify-center rounded-lg bg-indigo-600 text-sm font-bold text-white">
              N
            </span>
            <div>
              <h1 className="text-base font-semibold tracking-tight text-white">
                {appName}
              </h1>
              <p className="text-xs text-slate-400">
                Phase 1 — Browser Call & LiveKit Audio Console
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2 text-xs">
            <span className="text-slate-400">API:</span>
            {health ? (
              <span className="rounded-full bg-emerald-500/15 px-2.5 py-0.5 font-medium text-emerald-400">
                {health.status} ({health.version})
              </span>
            ) : (
              <span className="rounded-full bg-amber-500/15 px-2.5 py-0.5 font-medium text-amber-300">
                {healthError ? "unavailable" : "checking"}
              </span>
            )}
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-5xl px-6 py-8">
        <CallPanel />
      </main>
    </div>
  );
}
