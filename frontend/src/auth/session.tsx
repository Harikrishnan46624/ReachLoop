// The signed-in workspace. The API authenticates with a workspace API key; the app keeps it in
// session storage (cleared when the tab closes) unless the person asks to stay signed in.

import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { setApiKey, setUnauthorizedHandler } from "../api/client";
import { api } from "../api/endpoints";
import type { Workspace } from "../api/types";

const STORAGE_KEY = "reachloop.api_key";
const KEY_PATTERN = /^rl_\S{8,}$/;

interface Session {
  apiKey: string | null;
  notice: string | null;
  signIn: (key: string, remember: boolean) => Promise<Workspace>;
  signOut: (notice?: string) => void;
}

const SessionContext = createContext<Session | null>(null);

function storedKey(): string | null {
  return sessionStorage.getItem(STORAGE_KEY) ?? localStorage.getItem(STORAGE_KEY);
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [apiKey, setKey] = useState<string | null>(() => {
    const key = storedKey();
    setApiKey(key);
    return key;
  });
  const [notice, setNotice] = useState<string | null>(null);

  const signOut = useCallback(
    (message?: string) => {
      sessionStorage.removeItem(STORAGE_KEY);
      localStorage.removeItem(STORAGE_KEY);
      setApiKey(null);
      setKey(null);
      setNotice(message ?? null);
      queryClient.clear();
    },
    [queryClient],
  );

  const signIn = useCallback(async (raw: string, remember: boolean) => {
    const key = raw.trim().replace(/^Bearer\s+/i, "");
    if (!KEY_PATTERN.test(key)) {
      throw new Error("A ReachLoop API key starts with rl_. Copy the whole key the CLI printed.");
    }
    setApiKey(key);
    try {
      const workspace = await api.workspace();
      (remember ? localStorage : sessionStorage).setItem(STORAGE_KEY, key);
      setNotice(null);
      setKey(key);
      return workspace;
    } catch (error) {
      setApiKey(null);
      throw error;
    }
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(() => signOut("Your API key was not accepted. It may have been revoked."));
    return () => setUnauthorizedHandler(null);
  }, [signOut]);

  const value = useMemo(() => ({ apiKey, notice, signIn, signOut }), [apiKey, notice, signIn, signOut]);
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error("useSession must be used inside SessionProvider");
  return session;
}
