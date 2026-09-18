/**
 * Mock investigation store — the ONLY place mock mode remembers what a user
 * submitted. Backed by sessionStorage in the browser (survives a refresh) with
 * an in-memory fallback for SSR and non-browser test environments.
 *
 * Only lib/api.ts and the mock builders touch this. React components never do:
 * when FastAPI lands, this file simply stops being imported.
 */

import type { InvestigationStatus } from "@/lib/types";

export interface MockInvestigationRecord {
  id: string;
  /** EXACT submitted text. Stored verbatim; never normalized. */
  claimText: string;
  createdAt: string;
  /** Epoch ms; mock progress is derived from elapsed time (deterministic, refresh-safe). */
  startedAt: number;
  /** Which demo fixture this claim matched, or null for an arbitrary claim. */
  demoSlug: string | null;
  /** Kept for contract parity; mock status is derived from time in getInvestigation(). */
  status: InvestigationStatus;
}

const PREFIX = "sourceroot:investigation:";

const memory = new Map<string, MockInvestigationRecord>();

function storage(): Storage | null {
  try {
    if (typeof window === "undefined" || !window.sessionStorage) return null;
    return window.sessionStorage;
  } catch {
    return null; // storage disabled (privacy mode, sandboxed iframe)
  }
}

export const mockStore = {
  save(record: MockInvestigationRecord): void {
    memory.set(record.id, record);
    try {
      storage()?.setItem(PREFIX + record.id, JSON.stringify(record));
    } catch {
      /* quota / disabled — memory copy still serves this session */
    }
  },

  get(id: string): MockInvestigationRecord | null {
    const cached = memory.get(id);
    if (cached) return cached;
    try {
      const raw = storage()?.getItem(PREFIX + id);
      if (!raw) return null;
      const parsed = JSON.parse(raw) as MockInvestigationRecord;
      if (typeof parsed?.id !== "string" || typeof parsed?.claimText !== "string") return null;
      memory.set(id, parsed);
      return parsed;
    } catch {
      return null;
    }
  },

  /** Test helper: forget everything (both layers). */
  clear(): void {
    memory.clear();
    const s = storage();
    if (!s) return;
    for (let i = s.length - 1; i >= 0; i--) {
      const key = s.key(i);
      if (key?.startsWith(PREFIX)) s.removeItem(key);
    }
  },

  /** Test helper: drop only the memory layer, to prove recovery from sessionStorage. */
  forgetMemory(): void {
    memory.clear();
  },

  storageKey(id: string): string {
    return PREFIX + id;
  },
};

export function newMockInvestigationId(now: number = Date.now()): string {
  const rand = Math.random().toString(36).slice(2, 6);
  return `inv_${now.toString(36)}${rand}`;
}
