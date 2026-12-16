// Who is signed in. A workspace API key (rl_) opens one workspace. A platform key (rlp_) opens the
// platform admin screens; from there an admin can open a workspace for a limited time with a
// support key, and return. Keys stay in session storage (cleared when the tab closes) unless the
// person asks to stay signed in. A support key is never kept beyond the tab.

import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { setApiKey, setPlatformKey, setUnauthorizedHandler, type KeyKind } from "../api/client";
import { api } from "../api/endpoints";
import { platformApi, type SupportAccess } from "../api/platform";

const STORAGE_KEY = "reachloop.api_key";
const PLATFORM_STORAGE_KEY = "reachloop.platform_key";
const SUPPORT_STORAGE_KEY = "reachloop.support";
const KEY_PATTERN = /^rl_\S{8,}$/;
const PLATFORM_KEY_PATTERN = /^rlp_\S{8,}$/;

/** The workspace a platform admin opened, and until when. */
export interface SupportVisit {
  keyId: string;
  workspaceId: string;
  workspaceName: string;
  expiresAt: string;
}

export type SignedInAs = "workspace" | "platform";

interface Session {
  /** The workspace key in use: the workspace's own, or a platform admin's support key. */
  apiKey: string | null;
  platformKey: string | null;
  support: SupportVisit | null;
  notice: string | null;
  signIn: (key: string, remember: boolean) => Promise<SignedInAs>;
  signOut: (notice?: string) => void;
  /** Platform admins: work inside a workspace with the support key just issued for it. */
  enterWorkspace: (access: SupportAccess) => void;
  /** Platform admins: end the support visit (its key is revoked) and return to the platform. */
  leaveWorkspace: (notice?: string) => Promise<void>;
}

const SessionContext = createContext<Session | null>(null);

function stored(name: string): string | null {
  return sessionStorage.getItem(name) ?? localStorage.getItem(name);
}

function storedSupport(): SupportVisit | null {
  const raw = sessionStorage.getItem(SUPPORT_STORAGE_KEY);
  if (!raw) return null;
  try {
    const visit = JSON.parse(raw) as SupportVisit;
    return new Date(visit.expiresAt).getTime() > Date.now() ? visit : null;
  } catch {
    return null;
  }
}

function forget(...names: string[]) {
  for (const name of names) {
    sessionStorage.removeItem(name);
    localStorage.removeItem(name);
  }
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [platformKey, setPlatform] = useState<string | null>(() => {
    const key = stored(PLATFORM_STORAGE_KEY);
    setPlatformKey(key);
    return key;
  });
  const [support, setSupport] = useState<SupportVisit | null>(() => (platformKey ? storedSupport() : null));
  const [apiKey, setKey] = useState<string | null>(() => {
    // A platform admin's workspace key is the support key, and only while the visit lasts.
    const key = platformKey ? (support ? sessionStorage.getItem(STORAGE_KEY) : null) : stored(STORAGE_KEY);
    setApiKey(key);
    return key;
  });
  const [notice, setNotice] = useState<string | null>(null);

  const dropWorkspace = useCallback(() => {
    forget(STORAGE_KEY, SUPPORT_STORAGE_KEY);
    setApiKey(null);
    setKey(null);
    setSupport(null);
    // Only the workspace's data: the platform screens keep theirs.
    queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== "platform" });
  }, [queryClient]);

  const signOut = useCallback(
    (message?: string) => {
      forget(STORAGE_KEY, PLATFORM_STORAGE_KEY, SUPPORT_STORAGE_KEY);
      setApiKey(null);
      setPlatformKey(null);
      setKey(null);
      setPlatform(null);
      setSupport(null);
      setNotice(message ?? null);
      queryClient.clear();
    },
    [queryClient],
  );

  const signIn = useCallback(async (raw: string, remember: boolean): Promise<SignedInAs> => {
    const key = raw.trim().replace(/^Bearer\s+/i, "");
    const storage = remember ? localStorage : sessionStorage;
    if (PLATFORM_KEY_PATTERN.test(key)) {
      setPlatformKey(key);
      try {
        await platformApi.me();
      } catch (error) {
        setPlatformKey(null);
        throw error;
      }
      storage.setItem(PLATFORM_STORAGE_KEY, key);
      setNotice(null);
      setPlatform(key);
      return "platform";
    }
    if (!KEY_PATTERN.test(key)) {
      throw new Error("A ReachLoop key starts with rl_ (a workspace) or rlp_ (the platform). Copy the whole key.");
    }
    setApiKey(key);
    try {
      await api.workspace();
    } catch (error) {
      setApiKey(null);
      throw error;
    }
    storage.setItem(STORAGE_KEY, key);
    setNotice(null);
    setKey(key);
    return "workspace";
  }, []);

  const enterWorkspace = useCallback(
    (access: SupportAccess) => {
      queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== "platform" });
      const visit: SupportVisit = {
        keyId: access.key_id,
        workspaceId: access.workspace_id,
        workspaceName: access.workspace_name,
        expiresAt: access.expires_at,
      };
      sessionStorage.setItem(STORAGE_KEY, access.key);
      sessionStorage.setItem(SUPPORT_STORAGE_KEY, JSON.stringify(visit));
      setApiKey(access.key);
      setKey(access.key);
      setSupport(visit);
      setNotice(null);
    },
    [queryClient],
  );

  const leaveWorkspace = useCallback(
    async (message?: string) => {
      const visit = support;
      dropWorkspace();
      setNotice(message ?? null);
      if (visit) {
        // Revoke at once rather than let it run out; if this fails, it still expires on its own.
        await platformApi.revokeKey(visit.workspaceId, visit.keyId, "Support visit ended").catch(() => undefined);
      }
    },
    [support, dropWorkspace],
  );

  // A support visit ends by itself when its key expires.
  useEffect(() => {
    if (!support) return;
    const left = new Date(support.expiresAt).getTime() - Date.now();
    const timer = window.setTimeout(
      () => void leaveWorkspace("Your support access to that workspace has ended."),
      Math.max(left, 0),
    );
    return () => window.clearTimeout(timer);
  }, [support, leaveWorkspace]);

  useEffect(() => {
    setUnauthorizedHandler((kind: KeyKind) => {
      if (kind === "workspace" && support) {
        void leaveWorkspace("Your support access to that workspace has ended.");
      } else if (kind === "platform") {
        signOut("Your platform key was not accepted. It may have been revoked.");
      } else {
        signOut("Your API key was not accepted. It may have been revoked.");
      }
    });
    return () => setUnauthorizedHandler(null);
  }, [signOut, leaveWorkspace, support]);

  const value = useMemo(
    () => ({ apiKey, platformKey, support, notice, signIn, signOut, enterWorkspace, leaveWorkspace }),
    [apiKey, platformKey, support, notice, signIn, signOut, enterWorkspace, leaveWorkspace],
  );
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error("useSession must be used inside SessionProvider");
  return session;
}
