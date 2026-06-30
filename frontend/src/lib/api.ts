import { storage } from "@/src/utils/storage";

const BASE = process.env.EXPO_PUBLIC_BACKEND_URL || "";
const TOKEN_KEY = "chronicle.token";

export async function getToken(): Promise<string | null> {
  return (await storage.secureGet<string>(TOKEN_KEY, "")) || null;
}

export async function setToken(token: string | null) {
  if (!token) {
    await storage.secureRemove(TOKEN_KEY);
  } else {
    await storage.secureSet(TOKEN_KEY, token);
  }
}

export async function api<T = any>(
  path: string,
  options: { method?: string; body?: any; auth?: boolean } = {}
): Promise<T> {
  const { method = "GET", body, auth = true } = options;
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (auth) {
    const t = await getToken();
    if (t) headers.Authorization = `Bearer ${t}`;
  }
  const res = await fetch(`${BASE}/api${path}`, {
    method,
    headers,
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let data: any = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!res.ok) {
    const msg = (data && (data.detail || data.message)) || `Request failed (${res.status})`;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return data as T;
}

export type Lang = "en" | "ar" | "fr" | "es" | "pt";
export interface MultiLangVal { en: string; ar?: string; fr?: string; es?: string; pt?: string }
export function ml(v: MultiLangVal | undefined, lang: Lang): string {
  if (!v) return "";
  return (v[lang] && v[lang]!.trim()) || v.en || "";
}

export interface ApiUser {
  id: string;
  email: string;
  name: string;
  role: string;
  language: Lang;
  subscription_status: "free" | "trialing" | "active" | "cancelled";
  subscription_plan?: string | null;
  trial_ends_at?: string | null;
}

export interface EventItem {
  id: string;
  title: MultiLangVal;
  summary: MultiLangVal;
  story: MultiLangVal;
  category: "history" | "figure" | "religion" | "sports";
  era: "prehistoric" | "primeval" | "ancient" | "medieval" | "modern" | "contemporary";
  country_codes: string[];
  year_start: number;
  year_end?: number | null;
  month?: number | null;
  day?: number | null;
  date_label: string;
  image_url: string;
  is_premium: boolean;
  likes: number;
  comments_count?: number;
  locked?: boolean;
}

export interface Country {
  id: string;
  code: string;
  name: MultiLangVal;
  flag_url: string;
  region: string;
}
