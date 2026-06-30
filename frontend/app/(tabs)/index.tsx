import React, { useEffect, useState, useCallback } from "react";
import { View, Text, ScrollView, Pressable, StyleSheet, RefreshControl, ActivityIndicator } from "react-native";
import { Image } from "expo-image";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";
import { useRouter } from "expo-router";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import * as Haptics from "expo-haptics";

import { api, type EventItem, type Country, ml } from "@/src/lib/api";
import { useLang } from "@/src/lib/lang";
import { useAuth } from "@/src/lib/auth";
import { colors, spacing, radius, type } from "@/src/lib/theme";

const CATEGORIES = [
  { key: "all", icon: "infinite" as const },
  { key: "history", icon: "library" as const },
  { key: "figure", icon: "person" as const },
  { key: "religion", icon: "book" as const },
  { key: "sports", icon: "trophy" as const },
];

export default function HomeScreen() {
  const insets = useSafeAreaInsets();
  const { t, lang } = useLang();
  const { user, isPremium } = useAuth();
  const router = useRouter();
  const [today, setToday] = useState<EventItem[]>([]);
  const [countries, setCountries] = useState<Country[]>([]);
  const [events, setEvents] = useState<EventItem[]>([]);
  const [category, setCategory] = useState<string>("all");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(async () => {
    try {
      const [td, cs, ev] = await Promise.all([
        api<EventItem[]>("/events/on-this-day"),
        api<Country[]>("/countries"),
        api<EventItem[]>(`/events?limit=20${category !== "all" ? `&category=${category}` : ""}`),
      ]);
      setToday(td);
      setCountries(cs);
      setEvents(ev);
    } catch (e) {
      console.warn("home load", e);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [category]);

  useEffect(() => { load(); }, [load]);

  const heroImg = today[0]?.image_url || "https://images.unsplash.com/photo-1552832230-c0197dd311b5?w=1200";
  const heroEv = today[0];

  return (
    <ScrollView
      style={{ flex: 1, backgroundColor: colors.surface }}
      contentContainerStyle={{ paddingBottom: spacing.xxxl }}
      refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => { setRefreshing(true); load(); }} tintColor={colors.brand} />}
      testID="home-scroll"
    >
      {/* Header */}
      <View style={[styles.header, { paddingTop: insets.top + spacing.md }]}>
        <View style={{ flexDirection: "row", alignItems: "center", gap: spacing.sm }}>
          <Image source={require("../../assets/images/logo.png")} style={styles.logo} contentFit="contain" />
          <View>
            <Text style={styles.brand} testID="home-brand">EVENTO</Text>
            <Text style={styles.tagline}>{t("tagline")}</Text>
          </View>
        </View>
        {!isPremium && (
          <Pressable
            testID="home-upgrade-btn"
            style={styles.upgradePill}
            onPress={() => router.push("/paywall")}
          >
            <Ionicons name="sparkles" size={14} color={colors.onBrand} />
            <Text style={styles.upgradeText}>{t("premium")}</Text>
          </Pressable>
        )}
      </View>

      {/* Hero - On This Day */}
      <Pressable
        testID="home-hero"
        onPress={() => heroEv && router.push(`/event/${heroEv.id}`)}
        style={styles.hero}
      >
        <Image source={{ uri: heroImg }} style={styles.heroImg} contentFit="cover" />
        <LinearGradient
          colors={["transparent", "rgba(28,26,23,0.85)", "rgba(28,26,23,0.98)"]}
          style={styles.heroScrim}
        />
        <View style={styles.heroOverlay}>
          <View style={styles.heroBadge}>
            <Ionicons name="calendar" size={11} color={colors.warning} />
            <Text style={styles.heroLabel}>{t("onThisDay")}</Text>
          </View>
          <Text style={styles.heroTitle} numberOfLines={3}>
            {heroEv ? ml(heroEv.title, lang) : t("appName")}
          </Text>
          {heroEv && <Text style={styles.heroSummary} numberOfLines={2}>{ml(heroEv.summary, lang)}</Text>}
          {heroEv && <Text style={styles.heroDate}>{heroEv.date_label}</Text>}
        </View>
      </Pressable>

      {/* On-This-Day carousel (free previews) */}
      {today.length > 1 && (
        <View style={{ marginTop: spacing.lg }}>
          <View style={styles.otdHeader}>
            <Text style={styles.sectionTitle}>{t("onThisDay")}</Text>
            {!isPremium && <Text style={styles.otdHint}>{t("onThisDayFree")}</Text>}
          </View>
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            contentContainerStyle={{ paddingHorizontal: spacing.xl, gap: spacing.md }}
            testID="otd-carousel"
          >
            {today.slice(1, 10).map((ev) => (
              <Pressable
                key={ev.id}
                testID={`otd-card-${ev.id}`}
                style={styles.otdCard}
                onPress={() => router.push(`/event/${ev.id}`)}
              >
                <Text style={styles.otdDate}>{ev.date_label}</Text>
                <Text style={styles.otdTitle} numberOfLines={2}>{ml(ev.title, lang)}</Text>
                <Text style={styles.otdSummary} numberOfLines={3}>{ml(ev.summary, lang)}</Text>
                <View style={styles.otdFoot}>
                  <Ionicons name="lock-closed" size={11} color={colors.warning} />
                  <Text style={styles.otdLock}>{t("locked")}</Text>
                </View>
              </Pressable>
            ))}
          </ScrollView>
        </View>
      )}

      {/* Category chips */}
      <View style={styles.chipRowWrap}>
        <ScrollView
          horizontal
          showsHorizontalScrollIndicator={false}
          contentContainerStyle={styles.chipRow}
          testID="home-chip-row"
        >
          {CATEGORIES.map((c) => {
            const selected = category === c.key;
            return (
              <Pressable
                key={c.key}
                testID={`chip-${c.key}`}
                style={[styles.chip, selected && styles.chipSelected]}
                onPress={() => { Haptics.selectionAsync(); setCategory(c.key); }}
              >
                <Ionicons name={c.icon} size={14} color={selected ? colors.onBrand : colors.onSurfaceSecondary} />
                <Text style={[styles.chipText, selected && styles.chipTextSelected]}>
                  {t(c.key === "all" ? "all" : c.key)}
                </Text>
              </Pressable>
            );
          })}
        </ScrollView>
      </View>

      {/* Events list */}
      <View style={styles.section}>
        <Text style={styles.sectionTitle}>{t("explore")}</Text>
        {loading ? (
          <ActivityIndicator color={colors.brand} style={{ marginVertical: spacing.xl }} />
        ) : events.length === 0 ? (
          <Text style={styles.empty}>{t("noEvents")}</Text>
        ) : (
          events.slice(0, 8).map((ev) => <EventRow key={ev.id} ev={ev} lang={lang} onPress={() => router.push(`/event/${ev.id}`)} />)
        )}
      </View>

      {/* Countries grid */}
      <View style={styles.section}>
        <Text style={styles.sectionTitle}>{t("countries")}</Text>
        <View style={styles.grid}>
          {countries.map((c) => (
            <Pressable
              key={c.code}
              testID={`country-card-${c.code}`}
              style={styles.countryCard}
              onPress={() => router.push(`/country/${c.code}`)}
            >
              <Image source={{ uri: c.flag_url }} style={styles.flag} contentFit="cover" />
              <Text style={styles.countryName} numberOfLines={1}>{ml(c.name, lang)}</Text>
            </Pressable>
          ))}
        </View>
      </View>
    </ScrollView>
  );
}

export function EventRow({ ev, lang, onPress }: { ev: EventItem; lang: any; onPress: () => void }) {
  // Friendly year display, especially for prehistoric/primeval
  let yr: string;
  if (ev.era === "prehistoric" || ev.era === "primeval") {
    const abs = Math.abs(ev.year_start);
    if (abs >= 1_000_000) yr = `${(abs / 1_000_000).toFixed(0)}M`;
    else if (abs >= 1_000) yr = `${(abs / 1_000).toFixed(0)}K`;
    else yr = String(abs);
  } else {
    yr = ev.year_start < 0 ? `${Math.abs(ev.year_start)} BC` : String(ev.year_start);
  }
  return (
    <Pressable testID={`event-row-${ev.id}`} style={styles.eventRow} onPress={onPress}>
      <View style={styles.eventDateBlock}>
        <Text style={styles.eventYear} numberOfLines={1}>{yr}</Text>
        <Text style={styles.eventEra}>{ev.era.toUpperCase()}</Text>
      </View>
      <View style={{ flex: 1 }}>
        <View style={{ flexDirection: "row", alignItems: "center", gap: spacing.sm }}>
          <Text style={styles.eventTitle} numberOfLines={2}>{ml(ev.title, lang)}</Text>
          {ev.locked && <Ionicons name="lock-closed" size={14} color={colors.warning} />}
        </View>
        <Text style={styles.eventSummary} numberOfLines={2}>{ml(ev.summary, lang)}</Text>
      </View>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  header: {
    paddingHorizontal: spacing.xl,
    paddingBottom: spacing.md,
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "flex-end",
  },
  brand: { ...type.h1, letterSpacing: 4, fontSize: 22 },
  tagline: { ...type.small, marginTop: 2 },
  logo: { width: 44, height: 44, borderRadius: radius.sm },
  upgradePill: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    backgroundColor: colors.brand,
    paddingHorizontal: spacing.md,
    paddingVertical: 6,
    borderRadius: radius.pill,
  },
  upgradeText: { color: colors.onBrand, fontWeight: "700", fontSize: 12 },
  hero: {
    marginHorizontal: spacing.xl,
    marginTop: spacing.md,
    height: 260,
    borderRadius: radius.lg,
    overflow: "hidden",
    backgroundColor: colors.surfaceInverse,
  },
  heroImg: { ...StyleSheet.absoluteFillObject },
  heroScrim: { ...StyleSheet.absoluteFillObject },
  heroOverlay: { position: "absolute", left: spacing.lg, right: spacing.lg, bottom: spacing.lg },
  heroLabel: {
    color: colors.warning, fontWeight: "700", fontSize: 11, letterSpacing: 2,
    textTransform: "uppercase",
  },
  heroBadge: {
    flexDirection: "row", alignItems: "center", gap: 6,
    alignSelf: "flex-start", marginBottom: spacing.sm,
    backgroundColor: "rgba(181,135,53,0.18)",
    paddingHorizontal: spacing.sm, paddingVertical: 4, borderRadius: radius.sm,
  },
  heroTitle: { ...type.h1, color: colors.onSurfaceInverse, fontSize: 24, lineHeight: 30 },
  heroSummary: { color: colors.onSurfaceInverse, opacity: 0.85, fontSize: 13, lineHeight: 19, marginTop: spacing.xs },
  heroDate: { color: colors.onSurfaceInverse, opacity: 0.7, fontSize: 12, marginTop: spacing.xs },
  otdHeader: { paddingHorizontal: spacing.xl, marginBottom: spacing.sm, gap: 2 },
  otdHint: { ...type.small, fontSize: 11, fontStyle: "italic", color: colors.warning },
  otdCard: {
    width: 220,
    backgroundColor: colors.surfaceSecondary,
    borderRadius: radius.md,
    padding: spacing.md,
    borderWidth: 1, borderColor: colors.border,
    gap: 6,
  },
  otdDate: { ...type.label, fontSize: 10, color: colors.brand },
  otdTitle: { ...type.bodyLg, fontWeight: "700", fontSize: 15, lineHeight: 20 },
  otdSummary: { ...type.small, lineHeight: 18 },
  otdFoot: { flexDirection: "row", alignItems: "center", gap: 4, marginTop: spacing.xs },
  otdLock: { ...type.small, fontSize: 10, color: colors.warning, fontWeight: "700" },
  chipRowWrap: { marginTop: spacing.xl, height: 56, justifyContent: "center" },
  chipRow: { paddingHorizontal: spacing.xl, gap: spacing.sm, alignItems: "center" },
  chip: {
    flexDirection: "row", alignItems: "center", gap: 6,
    height: 36, paddingHorizontal: spacing.md,
    borderRadius: radius.pill,
    backgroundColor: colors.surfaceSecondary,
    borderWidth: 1, borderColor: colors.border,
    flexShrink: 0,
  },
  chipSelected: { backgroundColor: colors.brand, borderColor: colors.brand },
  chipText: { ...type.body, fontSize: 13, fontWeight: "600", color: colors.onSurfaceSecondary },
  chipTextSelected: { color: colors.onBrand },
  section: { marginTop: spacing.xl, paddingHorizontal: spacing.xl },
  sectionTitle: { ...type.label, marginBottom: spacing.md },
  empty: { ...type.small, fontStyle: "italic", paddingVertical: spacing.lg },
  eventRow: {
    flexDirection: "row", gap: spacing.lg,
    paddingVertical: spacing.md,
    borderBottomWidth: 1, borderBottomColor: colors.border,
  },
  eventDateBlock: { width: 64 },
  eventYear: { ...type.h2, fontSize: 18, color: colors.brand },
  eventEra: { ...type.small, fontSize: 9, letterSpacing: 1, color: colors.onSurfaceTertiary },
  eventTitle: { ...type.bodyLg, fontWeight: "600", flexShrink: 1 },
  eventSummary: { ...type.small, marginTop: 2 },
  grid: { flexDirection: "row", flexWrap: "wrap", gap: spacing.md },
  countryCard: {
    width: "31%",
    backgroundColor: colors.surfaceSecondary,
    borderRadius: radius.md,
    padding: spacing.sm,
    alignItems: "center",
    borderWidth: 1, borderColor: colors.border,
  },
  flag: { width: 56, height: 38, borderRadius: 4, marginBottom: spacing.xs },
  countryName: { ...type.small, fontSize: 11, color: colors.onSurface, textAlign: "center" },
});
