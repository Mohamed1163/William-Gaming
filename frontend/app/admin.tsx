import React, { useEffect, useState, useCallback } from "react";
import { View, Text, ScrollView, Pressable, StyleSheet, TextInput, ActivityIndicator, KeyboardAvoidingView, Platform } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useRouter } from "expo-router";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { api, ml, type EventItem } from "@/src/lib/api";
import { useAuth } from "@/src/lib/auth";
import { useLang } from "@/src/lib/lang";
import { colors, spacing, radius, type } from "@/src/lib/theme";

const EMPTY: any = {
  title: { en: "", ar: "", fr: "", es: "", pt: "" },
  summary: { en: "", ar: "", fr: "", es: "", pt: "" },
  story: { en: "", ar: "", fr: "", es: "", pt: "" },
  category: "history",
  era: "modern",
  country_codes: [],
  year_start: 2000,
  year_end: null,
  month: null,
  day: null,
  date_label: "",
  image_url: "",
  is_premium: true,
};

export default function Admin() {
  const insets = useSafeAreaInsets();
  const { user } = useAuth();
  const { t, lang } = useLang();
  const router = useRouter();
  const [events, setEvents] = useState<EventItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState<any | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try { setEvents(await api<EventItem[]>("/events?limit=100")); }
    catch (e) { console.warn(e); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { load(); }, [load]);

  if (user?.role !== "admin") {
    return <View style={styles.guard}><Text style={type.body}>Admin only</Text></View>;
  }

  const save = async () => {
    if (!editing) return;
    setBusy(true);
    try {
      const payload = { ...editing, year_start: parseInt(String(editing.year_start)) || 0,
        year_end: editing.year_end ? parseInt(String(editing.year_end)) : null,
        month: editing.month ? parseInt(String(editing.month)) : null,
        day: editing.day ? parseInt(String(editing.day)) : null,
        country_codes: typeof editing.country_codes === "string"
          ? editing.country_codes.split(",").map((s: string) => s.trim().toUpperCase()).filter(Boolean)
          : editing.country_codes,
      };
      if (editing.id) {
        await api(`/events/${editing.id}`, { method: "PUT", body: payload });
      } else {
        await api(`/events`, { method: "POST", body: payload });
      }
      setEditing(null);
      await load();
    } catch (e: any) { console.warn(e); }
    finally { setBusy(false); }
  };

  const del = async (id: string) => {
    setBusy(true);
    try { await api(`/events/${id}`, { method: "DELETE" }); await load(); }
    catch (e) { console.warn(e); }
    finally { setBusy(false); }
  };

  if (editing) {
    return (
      <KeyboardAvoidingView behavior={Platform.OS === "ios" ? "padding" : "height"} style={{ flex: 1, backgroundColor: colors.surface }}>
        <ScrollView contentContainerStyle={{ padding: spacing.xl, paddingTop: insets.top + spacing.lg, paddingBottom: 120, gap: spacing.sm }}>
          <Text style={styles.title}>{editing.id ? t("editEvent") : t("addEvent")}</Text>

          <Label text={`${t("title")} (EN)`} />
          <TextInput testID="admin-title-en" value={editing.title.en} onChangeText={(v) => setEditing({ ...editing, title: { ...editing.title, en: v } })} style={styles.input} />
          <Label text={`${t("title")} (AR)`} />
          <TextInput value={editing.title.ar} onChangeText={(v) => setEditing({ ...editing, title: { ...editing.title, ar: v } })} style={styles.input} />

          <Label text={`${t("summary")} (EN)`} />
          <TextInput testID="admin-summary-en" value={editing.summary.en} onChangeText={(v) => setEditing({ ...editing, summary: { ...editing.summary, en: v } })} style={[styles.input, { minHeight: 60 }]} multiline />

          <Label text={`${t("story")} (EN)`} />
          <TextInput testID="admin-story-en" value={editing.story.en} onChangeText={(v) => setEditing({ ...editing, story: { ...editing.story, en: v } })} style={[styles.input, { minHeight: 120 }]} multiline />

          <Label text="Category (history/figure/religion/sports)" />
          <TextInput value={editing.category} onChangeText={(v) => setEditing({ ...editing, category: v })} style={styles.input} />

          <Label text="Era (ancient/medieval/modern/contemporary)" />
          <TextInput value={editing.era} onChangeText={(v) => setEditing({ ...editing, era: v })} style={styles.input} />

          <Label text="Country codes (comma-separated, e.g., US,FR)" />
          <TextInput value={Array.isArray(editing.country_codes) ? editing.country_codes.join(",") : editing.country_codes} onChangeText={(v) => setEditing({ ...editing, country_codes: v })} style={styles.input} autoCapitalize="characters" />

          <View style={{ flexDirection: "row", gap: spacing.sm }}>
            <View style={{ flex: 1 }}><Label text="Year start" />
              <TextInput value={String(editing.year_start ?? "")} onChangeText={(v) => setEditing({ ...editing, year_start: v })} style={styles.input} keyboardType="numbers-and-punctuation" />
            </View>
            <View style={{ flex: 1 }}><Label text="Year end" />
              <TextInput value={String(editing.year_end ?? "")} onChangeText={(v) => setEditing({ ...editing, year_end: v })} style={styles.input} keyboardType="numbers-and-punctuation" />
            </View>
          </View>
          <View style={{ flexDirection: "row", gap: spacing.sm }}>
            <View style={{ flex: 1 }}><Label text="Month (1-12)" />
              <TextInput value={String(editing.month ?? "")} onChangeText={(v) => setEditing({ ...editing, month: v })} style={styles.input} keyboardType="number-pad" />
            </View>
            <View style={{ flex: 1 }}><Label text="Day (1-31)" />
              <TextInput value={String(editing.day ?? "")} onChangeText={(v) => setEditing({ ...editing, day: v })} style={styles.input} keyboardType="number-pad" />
            </View>
          </View>

          <Label text="Date label (e.g., 14 July 1789)" />
          <TextInput value={editing.date_label} onChangeText={(v) => setEditing({ ...editing, date_label: v })} style={styles.input} />

          <Label text="Image URL" />
          <TextInput value={editing.image_url} onChangeText={(v) => setEditing({ ...editing, image_url: v })} style={styles.input} autoCapitalize="none" />

          <Pressable testID="admin-toggle-premium" style={[styles.toggle, editing.is_premium && styles.toggleOn]} onPress={() => setEditing({ ...editing, is_premium: !editing.is_premium })}>
            <Ionicons name={editing.is_premium ? "lock-closed" : "lock-open"} size={16} color={editing.is_premium ? colors.onBrand : colors.onSurface} />
            <Text style={[styles.toggleText, editing.is_premium && { color: colors.onBrand }]}>{editing.is_premium ? t("premium") : t("free")}</Text>
          </Pressable>

          <View style={{ flexDirection: "row", gap: spacing.md, marginTop: spacing.lg }}>
            <Pressable style={[styles.btnGhost, { flex: 1 }]} onPress={() => setEditing(null)}><Text>{t("cancel")}</Text></Pressable>
            <Pressable testID="admin-save-btn" style={[styles.btnPrimary, { flex: 1 }]} disabled={busy} onPress={save}>
              {busy ? <ActivityIndicator color={colors.onBrand} /> : <Text style={{ color: colors.onBrand, fontWeight: "700" }}>{t("save")}</Text>}
            </Pressable>
          </View>
        </ScrollView>
      </KeyboardAvoidingView>
    );
  }

  return (
    <View style={{ flex: 1, backgroundColor: colors.surface, paddingTop: insets.top }}>
      <View style={styles.headerRow}>
        <Pressable onPress={() => router.back()} style={styles.back}><Ionicons name="arrow-back" size={22} color={colors.onSurface} /></Pressable>
        <Text style={styles.title}>{t("admin")}</Text>
        <Pressable testID="admin-add-btn" style={styles.addBtn} onPress={() => setEditing({ ...EMPTY })}>
          <Ionicons name="add" size={18} color={colors.onBrand} />
          <Text style={{ color: colors.onBrand, fontWeight: "700" }}>{t("addEvent")}</Text>
        </Pressable>
      </View>
      <BulkAI onDone={load} t={t} />
      {loading ? <ActivityIndicator color={colors.brand} style={{ marginTop: spacing.xl }} /> : (
        <ScrollView contentContainerStyle={{ padding: spacing.xl, paddingBottom: 120 }}>
          {events.map((e) => (
            <View key={e.id} style={styles.adminRow}>
              <View style={{ flex: 1 }}>
                <Text style={styles.adminTitle} numberOfLines={2}>{ml(e.title, lang)}</Text>
                <Text style={styles.adminMeta}>{e.date_label} · {e.category}</Text>
              </View>
              <Pressable onPress={() => setEditing({ ...e })} style={styles.iconBtn}><Ionicons name="create-outline" size={18} color={colors.onSurface} /></Pressable>
              <Pressable testID={`admin-delete-${e.id}`} onPress={() => del(e.id)} style={styles.iconBtn}><Ionicons name="trash-outline" size={18} color={colors.error} /></Pressable>
            </View>
          ))}
        </ScrollView>
      )}
    </View>
  );
}

function Label({ text }: { text: string }) {
  return <Text style={{ ...type.label, marginTop: spacing.sm }}>{text}</Text>;
}

function BulkAI({ onDone, t }: { onDone: () => void; t: (k: string) => string }) {
  const [country, setCountry] = useState<string>("");
  const [era, setEra] = useState<string>("modern");
  const [category, setCategory] = useState<string>("history");
  const [count, setCount] = useState<string>("20");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string>("");

  const run = async () => {
    setBusy(true); setMsg(t("generating"));
    try {
      const res = await api<{ inserted: number }>(`/admin/generate-events`, {
        method: "POST",
        body: {
          country_code: country.trim() || null,
          era, category,
          count: Math.min(50, Math.max(1, parseInt(count) || 20)),
        },
      });
      setMsg(t("generationDone").replace("{n}", String(res.inserted)));
      onDone();
    } catch (e: any) {
      setMsg(e.message || "Error");
    } finally { setBusy(false); }
  };

  return (
    <View style={styles.bulkBox}>
      <Text style={[type.label, { color: colors.brand }]}>{t("bulkGenerate")}</Text>
      <View style={{ flexDirection: "row", gap: spacing.sm, marginTop: spacing.sm }}>
        <TextInput placeholder="Country (US, FR…)" placeholderTextColor={colors.onSurfaceTertiary} value={country} onChangeText={setCountry} style={[styles.input, { flex: 1 }]} autoCapitalize="characters" testID="bulk-country" />
        <TextInput placeholder="era" placeholderTextColor={colors.onSurfaceTertiary} value={era} onChangeText={setEra} style={[styles.input, { flex: 1 }]} autoCapitalize="none" testID="bulk-era" />
      </View>
      <View style={{ flexDirection: "row", gap: spacing.sm, marginTop: spacing.sm }}>
        <TextInput placeholder="category" placeholderTextColor={colors.onSurfaceTertiary} value={category} onChangeText={setCategory} style={[styles.input, { flex: 1 }]} autoCapitalize="none" testID="bulk-category" />
        <TextInput placeholder="count" placeholderTextColor={colors.onSurfaceTertiary} value={count} onChangeText={setCount} style={[styles.input, { flex: 1 }]} keyboardType="number-pad" testID="bulk-count" />
      </View>
      <Pressable testID="bulk-run" style={[styles.btnPrimary, { marginTop: spacing.sm }]} disabled={busy} onPress={run}>
        {busy ? <ActivityIndicator color={colors.onBrand} /> : <Text style={{ color: colors.onBrand, fontWeight: "700" }}>{t("bulkGenerate")}</Text>}
      </Pressable>
      {msg ? <Text style={{ ...type.small, marginTop: spacing.xs }}>{msg}</Text> : null}
    </View>
  );
}

const styles = StyleSheet.create({
  guard: { flex: 1, alignItems: "center", justifyContent: "center" },
  headerRow: { flexDirection: "row", alignItems: "center", gap: spacing.md, paddingHorizontal: spacing.lg, paddingVertical: spacing.md, borderBottomWidth: 1, borderBottomColor: colors.border },
  back: { width: 36, height: 36, borderRadius: 18, alignItems: "center", justifyContent: "center", backgroundColor: colors.surfaceSecondary },
  title: { ...type.h2, flex: 1 },
  addBtn: { flexDirection: "row", alignItems: "center", gap: 4, backgroundColor: colors.brand, paddingHorizontal: spacing.md, paddingVertical: 8, borderRadius: radius.pill },
  adminRow: { flexDirection: "row", alignItems: "center", gap: spacing.sm, paddingVertical: spacing.md, borderBottomWidth: 1, borderBottomColor: colors.border },
  adminTitle: { ...type.bodyLg, fontWeight: "600" },
  adminMeta: { ...type.small, marginTop: 2 },
  iconBtn: { width: 36, height: 36, borderRadius: 18, alignItems: "center", justifyContent: "center", backgroundColor: colors.surfaceSecondary },
  bulkBox: { marginHorizontal: spacing.lg, marginTop: spacing.md, padding: spacing.md, backgroundColor: colors.surfaceSecondary, borderRadius: radius.md, borderWidth: 1, borderColor: colors.brandTertiary },
  input: { backgroundColor: colors.surface, borderWidth: 1, borderColor: colors.border, borderRadius: radius.md, paddingHorizontal: spacing.md, paddingVertical: spacing.sm, ...type.body, color: colors.onSurface },
  toggle: { flexDirection: "row", alignItems: "center", gap: 6, alignSelf: "flex-start", paddingHorizontal: spacing.md, paddingVertical: 8, borderRadius: radius.pill, backgroundColor: colors.surfaceSecondary, borderWidth: 1, borderColor: colors.border, marginTop: spacing.sm },
  toggleOn: { backgroundColor: colors.brand, borderColor: colors.brand },
  toggleText: { fontWeight: "700", color: colors.onSurface, fontSize: 13 },
  btnPrimary: { backgroundColor: colors.brand, paddingVertical: spacing.md, borderRadius: radius.md, alignItems: "center", justifyContent: "center" },
  btnGhost: { backgroundColor: colors.surfaceSecondary, paddingVertical: spacing.md, borderRadius: radius.md, alignItems: "center", justifyContent: "center", borderWidth: 1, borderColor: colors.border },
});
