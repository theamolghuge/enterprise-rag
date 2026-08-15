"use client";

import { CLEARANCES, TENANTS, type SessionState } from "@/lib/session";

export function SessionPanel({ state }: { state: SessionState }) {
  const { choice, session, error, loading, select } = state;

  return (
    <section className="rounded-xl border border-edge bg-panel p-4">
      <header className="mb-3 flex items-center justify-between">
        <h2 className="text-sm font-semibold tracking-wide">Session</h2>
        <span
          className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[10px] font-medium text-amber-300"
          title="Tokens are minted by POST /v1/dev/token, which is disabled unless explicitly enabled."
        >
          dev tokens
        </span>
      </header>

      <label className="mb-1 block text-xs text-muted" htmlFor="tenant">
        Tenant
      </label>
      <select
        id="tenant"
        className="mb-4 w-full rounded-lg border border-edge bg-surface px-3 py-2 text-sm outline-none focus:border-accent"
        value={choice.tenantId}
        onChange={(e) => select({ tenantId: e.target.value })}
      >
        {TENANTS.map((tenant) => (
          <option key={tenant.id} value={tenant.id}>
            {tenant.name}
          </option>
        ))}
      </select>

      <span className="mb-2 block text-xs text-muted">Clearance</span>
      <div className="grid grid-cols-2 gap-2">
        {CLEARANCES.map((clearance) => {
          const active = clearance.level === choice.roleLevel;
          return (
            <button
              key={clearance.level}
              type="button"
              onClick={() => select({ roleLevel: clearance.level })}
              className={`rounded-lg border px-2 py-2 text-xs transition ${
                active
                  ? "border-accent bg-accent/15 text-ink"
                  : "border-edge text-muted hover:border-muted/50 hover:text-ink"
              }`}
            >
              <span className="block font-medium">{clearance.label}</span>
              <span className="block text-[10px] opacity-60">
                level {clearance.level}
              </span>
            </button>
          );
        })}
      </div>

      <p className="mt-4 text-xs leading-relaxed text-muted">
        Retrieval returns only this tenant&apos;s chunks at or below this
        clearance. The database enforces it, not the app.
      </p>

      {loading && <p className="mt-3 text-xs text-muted">Minting token…</p>}
      {error && (
        <p className="mt-3 rounded-lg border border-red-500/30 bg-red-500/10 p-2 text-xs text-red-300">
          {error}
        </p>
      )}
      {session && !error && (
        <p className="mt-3 truncate text-[10px] text-muted" title={session.token}>
          token {session.token.slice(0, 18)}…
        </p>
      )}
    </section>
  );
}
