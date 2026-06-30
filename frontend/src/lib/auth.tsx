import React, { createContext, useContext, useEffect, useState, useCallback } from "react";
import { api, getToken, setToken, type ApiUser, type Lang } from "@/src/lib/api";

interface AuthCtx {
  user: ApiUser | null;
  loading: boolean;
  signIn: (email: string, password: string) => Promise<void>;
  signUp: (email: string, password: string, name: string) => Promise<void>;
  signOut: () => Promise<void>;
  refresh: () => Promise<void>;
  isPremium: boolean;
}

const Ctx = createContext<AuthCtx | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<ApiUser | null>(null);
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    const t = await getToken();
    if (!t) {
      setUser(null);
      setLoading(false);
      return;
    }
    try {
      const me = await api<ApiUser>("/auth/me");
      setUser(me);
    } catch {
      await setToken(null);
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { refresh(); }, [refresh]);

  const signIn = useCallback(async (email: string, password: string) => {
    const res = await api<{ token: string; user: ApiUser }>("/auth/login", {
      method: "POST", body: { email, password }, auth: false,
    });
    await setToken(res.token);
    setUser(res.user);
  }, []);

  const signUp = useCallback(async (email: string, password: string, name: string) => {
    const res = await api<{ token: string; user: ApiUser }>("/auth/register", {
      method: "POST", body: { email, password, name }, auth: false,
    });
    await setToken(res.token);
    setUser(res.user);
  }, []);

  const signOut = useCallback(async () => {
    await setToken(null);
    setUser(null);
  }, []);

  const isPremium = (() => {
    if (!user) return false;
    if (user.subscription_status === "active") return true;
    if (user.subscription_status === "trialing" && user.trial_ends_at) {
      return new Date(user.trial_ends_at).getTime() > Date.now();
    }
    return false;
  })();

  return (
    <Ctx.Provider value={{ user, loading, signIn, signUp, signOut, refresh, isPremium }}>
      {children}
    </Ctx.Provider>
  );
}

export function useAuth() {
  const v = useContext(Ctx);
  if (!v) throw new Error("useAuth must be used within AuthProvider");
  return v;
}
