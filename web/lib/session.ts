"use client";

import { useCallback, useEffect, useState } from "react";
import { API_BASE, ApiError, mintDevToken } from "./api";
import type { Session } from "./types";

/**
 * Two fixed tenants and a clearance ladder, so the isolation model is something you can
 * demonstrate rather than describe: upload a document as an Executive at Acme, then drop to
 * Employee or switch to Globex and watch it vanish from retrieval.
 *
 * The UUIDs are hard-coded on purpose — a reproducible demo needs stable tenant identity
 * across page reloads.
 */
export const TENANTS = [
  { id: "11111111-1111-1111-1111-111111111111", name: "Acme Corp" },
  { id: "22222222-2222-2222-2222-222222222222", name: "Globex" },
] as const;

export const CLEARANCES = [
  { level: 1, label: "Everyone" },
  { level: 3, label: "Employee" },
  { level: 5, label: "Manager" },
  { level: 9, label: "Executive" },
] as const;

const USERS: Record<string, string> = {
  "11111111-1111-1111-1111-111111111111":
    "aaaaaaaa-0000-0000-0000-000000000001",
  "22222222-2222-2222-2222-222222222222":
    "bbbbbbbb-0000-0000-0000-000000000002",
};

const STORAGE_KEY = "enterprise-rag.session-choice";

type Choice = { tenantId: string; roleLevel: number };

const DEFAULT_CHOICE: Choice = { tenantId: TENANTS[0].id, roleLevel: 9 };

export type SessionState = {
  session: Session | null;
  choice: Choice;
  error: string | null;
  loading: boolean;
  select: (next: Partial<Choice>) => void;
};

export function useSession(): SessionState {
  const [choice, setChoice] = useState<Choice>(DEFAULT_CHOICE);
  const [session, setSession] = useState<Session | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  // localStorage is read after mount so the server and client render the same first pass.
  useEffect(() => {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    if (!stored) return;
    try {
      const parsed = JSON.parse(stored) as Choice;
      if (TENANTS.some((t) => t.id === parsed.tenantId)) setChoice(parsed);
    } catch {
      window.localStorage.removeItem(STORAGE_KEY);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;

    async function mint() {
      setLoading(true);
      setError(null);
      try {
        const userId = USERS[choice.tenantId] ?? USERS[TENANTS[0].id];
        const { token } = await mintDevToken({
          tenantId: choice.tenantId,
          userId,
          roleLevel: choice.roleLevel,
        });
        if (cancelled) return;

        const tenant = TENANTS.find((t) => t.id === choice.tenantId);
        const clearance = CLEARANCES.find((c) => c.level === choice.roleLevel);
        setSession({
          token,
          tenantId: choice.tenantId,
          userId,
          roleLevel: choice.roleLevel,
          label: `${tenant?.name ?? "Unknown"} · ${clearance?.label ?? choice.roleLevel}`,
        });
      } catch (cause) {
        if (cancelled) return;
        setSession(null);
        setError(
          cause instanceof ApiError && cause.status === 404
            ? "The dev token endpoint is disabled. Start the API with `make api-dev`."
            : `Could not reach the API at ${API_BASE}. Is it running?`,
        );
      } finally {
        if (!cancelled) setLoading(false);
      }
    }

    void mint();
    return () => {
      cancelled = true;
    };
  }, [choice]);

  const select = useCallback((next: Partial<Choice>) => {
    setChoice((current) => {
      const updated = { ...current, ...next };
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(updated));
      return updated;
    });
  }, []);

  return { session, choice, error, loading, select };
}
