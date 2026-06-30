import React, { useEffect, useState, useCallback } from "react";
import { View, Text, ScrollView, Pressable, StyleSheet, ActivityIndicator } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useRouter } from "expo-router";
import * as Haptics from "expo-haptics";
import { api, type EventItem } from "@/src/lib/api";
import { useLang } from "@/src/lib/lang";
import { colors, spacing, radius, type } from "@/src/lib/theme";
import { EventRow } from "./index";

const ERAS = ["all", "prehistoric", "primeval", "ancient", "medieval", "modern", "contemporary"] as const;

export default function TimelineScreen() {
  const insets = useSafeAreaInsets();
  const { t, lang } = useLang();
  const router = useRouter();
  const [era, setEra] = useState<string>("all");
  const [events, setEvents] = useState<EventItem[]>([]);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const ev = await api<EventItem[]>(`/events?limit=100${era !== "all" ? `&era=${era}` : ""}`);
      setEvents(ev);
    } catch (e) { console.warn("timeline", e); }
    finally { setLoading(false); }
  }, [era]);

  useEffect(() => { load(); }, [load]);

  return (
    <View style={{ flex: 1, backgroundColor: colors.surface, paddingTop: insets.top }}>
      <View style={styles.stickyHeader}>
        <Text style={styles.title}>{t("timeline")}</Text>
        <View style={styles.chipRowWrap}>
          <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.chipRow}>
            {ERAS.map((e) => {
              const sel = era === e;
              return (
                <Pressable
                  key={e}
                  testID={`era-chip-${e}`}
                  style={[styles.chip, sel && styles.chipSel]}
                  onPress={() => { Haptics.selectionAsync(); setEra(e); }}
                >
                  <Text style={[styles.chipText, sel && styles.chipTextSel]}>{t(e)}</Text>
                </Pressable>
              );
            })}
          </ScrollView>
        </View>
      </View>
      <ScrollView contentContainerStyle={{ padding: spacing.xl, paddingBottom: 120 }}>
        {loading ? (
          <ActivityIndicator color={colors.brand} style={{ marginTop: spacing.xl }} />
        ) : events.length === 0 ? (
          <Text style={styles.empty}>{t("noEvents")}</Text>
        ) : (
          events.map((ev) => <EventRow key={ev.id} ev={ev} lang={lang} onPress={() => router.push(`/event/${ev.id}`)} />)
        )}
      </ScrollView>
    </View>
  );
}

const styles = StyleSheet.create({
  stickyHeader: { backgroundColor: colors.surface, borderBottomWidth: 1, borderBottomColor: colors.border, paddingTop: spacing.md, paddingBottom: spacing.sm },
  title: { ...type.h1, paddingHorizontal: spacing.xl, marginBottom: spacing.md },
  chipRowWrap: { height: 56, justifyContent: "center" },
  chipRow: { paddingHorizontal: spacing.xl, gap: spacing.sm, alignItems: "center" },
  chip: {
    height: 36, paddingHorizontal: spacing.md, justifyContent: "center",
    borderRadius: radius.pill, backgroundColor: colors.surfaceSecondary,
    borderWidth: 1, borderColor: colors.border, flexShrink: 0,
  },
  chipSel: { backgroundColor: colors.brand, borderColor: colors.brand },
  chipText: { ...type.body, fontSize: 13, fontWeight: "600", color: colors.onSurfaceSecondary },
  chipTextSel: { color: colors.onBrand },
  empty: { ...type.small, fontStyle: "italic", textAlign: "center", marginTop: spacing.xl },
});
