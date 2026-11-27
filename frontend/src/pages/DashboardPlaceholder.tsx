import { useEffect, useState } from "react";
import { fetchBackendHealth } from "../services/health";
import type { HealthStatus } from "../types/health";

export function DashboardPlaceholder() {
  const appName =
    import.meta.env.VITE_APP_NAME ?? "Nirikshan Voice Agent";
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(true);

  useEffect(() => {
    let active = true;

    fetchBackendHealth()
      .then((data) => {
        if (active) {
          setHealth(data);
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (active) {
          setError(
            err instanceof Error ? err.message : "Backend API unreachable"
          );
        }
      })
      .finally(() => {
        if (active) {
          setLoading(false);
        }
      });

    return () => {
      active = false;
    };
  }, []);

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="border-b border-slate-800 bg-slate-900/70">
        <div className="mx-auto flex max-w-5xl items-center justify-between px-6 py-4">
          <div className="flex items-center gap-3">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-600 text-sm font-semibold text-white">
              N
            </span>
            <div>
              <h1 className="text-base font-semibold tracking-tight text-white">
                {appName}
              </h1>
              <p className="text-xs text-slate-400">
                Phase 0 — Foundation Shell
              </p>
            </div>
          </div>
          <span className="rounded-full border border-slate-700 bg-slate-800 px-3 py-1 text-xs font-medium text-slate-300">
            Foundation Only
          </span>
        </div>
      </header>

      <main className="mx-auto max-w-5xl px-6 py-10">
        <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-6">
          <h2 className="text-lg font-semibold text-white">
            Dashboard Placeholder
          </h2>
          <p className="mt-2 text-sm text-slate-300">
            This minimal shell confirms the React + Vite + TypeScript +
            Tailwind CSS frontend foundation is operational. Operational call
            workflows, acoustic emotion detection, ASR/TTS, and handoff panels
            are reserved for upcoming phases.
          </p>

          <div className="mt-6 rounded-lg border border-slate-800 bg-slate-950/60 p-4">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
                Backend API Health (/api/v1/health)
              </span>
              {loading ? (
                <span className="text-xs text-slate-400">Checking...</span>
              ) : health ? (
                <span className="rounded-full bg-emerald-500/15 px-2.5 py-0.5 text-xs font-medium text-emerald-400">
                  {health.status}
                </span>
              ) : (
                <span className="rounded-full bg-amber-500/15 px-2.5 py-0.5 text-xs font-medium text-amber-300">
                  Unavailable
                </span>
              )}
            </div>

            {health && (
              <dl className="mt-3 grid grid-cols-1 gap-2 text-xs text-slate-300 sm:grid-cols-3">
                <div>
                  <dt className="text-slate-500">Service</dt>
                  <dd className="font-mono">{health.service}</dd>
                </div>
                <div>
                  <dt className="text-slate-500">Environment</dt>
                  <dd className="font-mono">{health.environment}</dd>
                </div>
                <div>
                  <dt className="text-slate-500">Version</dt>
                  <dd className="font-mono">{health.version}</dd>
                </div>
              </dl>
            )}

            {error && (
              <p className="mt-2 text-xs text-slate-400">
                Status: {error} (start the FastAPI backend to verify live
                connectivity).
              </p>
            )}
          </div>
        </section>
      </main>
    </div>
  );
}
