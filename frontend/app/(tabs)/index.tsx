import React, { useEffect, useState, useCallback, useRef, useMemo } from "react";
import {
  View,
  Text,
  Pressable,
  StyleSheet,
  RefreshControl,
  ActivityIndicator,
  Modal,
  FlatList,
  ScrollView,
  TextInput,
} from "react-native";
import { Image } from "expo-image";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";
import { useRouter } from "expo-router";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import * as Haptics from "expo-haptics";

import { api, type EventItem, type Country, ml } from "@/src/lib/api";
import { useLang } from "@/src/lib/lang";
import { useAuth } from "@/src/lib/auth";
import { colors, spacing, radius, type, serif } from "@/src/lib/theme";

const CATEGORIES = [
  { key: "all", icon: "infinite" as const },
  { key: "history", icon: "library" as const },
  { key: "figure", icon: "person" as const },
  { key: "religion", icon: "book" as const },
  { key: "sports", icon: "trophy" as const },
];

const ERAS = [
  { key: "all", labelKey: "allEras" },
  { key: "prehistoric", labelKey: "prehistoric" },
  { key: "primeval", labelKey: "primeval" },
  { key: "ancient", labelKey: "ancient" },
  { key: "medieval", labelKey: "medieval" },
  { key: "modern", labelKey: "modern" },
  { key: "contemporary", labelKey: "contemporary" },
];

const ERA_HEX: Record<string, string> = {
  prehistoric: "#6B4226",
  primeval: "#876A45",
  ancient: "#B58735",
  medieval: "#7C4D3A",
  modern: "#425A6B",
  contemporary: "#A73C27",
};

const PAGE_SIZE = 12;

function formatYear(ev: EventItem): string {
  if (ev.era === "prehistoric" || ev.era === "primeval") {
    const abs = Math.abs(ev.year_start);
    if (abs >= 1_000_000) return `${(abs / 1_000_000).toFixed(0)}M BC`;
    if (abs >= 1_000) return `${(abs / 1_000).toFixed(0)}K BC`;
    return `${abs} BC`;
  }
  return ev.year_start < 0 ? `${Math.abs(ev.year_start)} BC` : `${ev.year_start}`;
}

function fallbackImage(ev: EventItem): string {
  if (ev.image_url) return ev.image_url;
  // Era-themed Unsplash fallbacks
  const fallbacks: Record<string, string> = {
    prehistoric: "https://images.unsplash.com/photo-1462332420958-a05d1e002413?w=1200",
    primeval: "https://images.unsplash.com/photo-1551122089-4e3e72477432?w=1200",
    ancient: "https://images.unsplash.com/photo-1552832230-c0197dd311b5?w=1200",
    medieval: "https://images.unsplash.com/photo-1518709268805-4e9042af9f23?w=1200",
    modern: "https://images.unsplash.com/photo-1564769662533-4f00a87b4056?w=1200",
    contemporary: "https://images.unsplash.com/photo-1518709594023-6eab9bab7b23?w=1200",
  };
  return fallbacks[ev.era] || fallbacks.contemporary;
}

export default function HomeScreen() {
  const insets = useSafeAreaInsets();
  const { t, lang, isRTL } = useLang();
  const { user, isPremium } = useAuth();
  const router = useRouter();

  const [today, setToday] = useState<EventItem[]>([]);
  const [countries, setCountries] = useState<Country[]>([]);
  const [feed, setFeed] = useState<EventItem[]>([]);

  const [category, setCategory] = useState<string>("all");
  const [era, setEra] = useState<string>("all");
  const [country, setCountry] = useState<string>("all");
  const [showCountryModal, setShowCountryModal] = useState(false);
  const [countryQuery, setCountryQuery] = useState("");

  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [endReached, setEndReached] = useState(false);

  const skipRef = useRef(0);

  const buildQuery = useCallback(
    (skip: number) => {
      const params = new URLSearchParams();
      params.set("limit", String(PAGE_SIZE));
      params.set("skip", String(skip));
      params.set("sort", "desc");
      if (category !== "all") params.set("category", category);
      if (era !== "all") params.set("era", era);
      if (country !== "all") params.set("country", country);
      return params.toString();
    },
    [category, era, country]
  );

  const loadInitial = useCallback(async () => {
    setLoading(true);
    skipRef.current = 0;
    setEndReached(false);
    try {
      const [td, cs, ev] = await Promise.all([
        api<EventItem[]>("/events/on-this-day"),
        countries.length ? Promise.resolve(countries) : api<Country[]>("/countries"),
        api<EventItem[]>(`/events?${buildQuery(0)}`),
      ]);
      setToday(td);
      if (!countries.length) setCountries(cs as Country[]);
      setFeed(ev);
      skipRef.current = ev.length;
      if (ev.length < PAGE_SIZE) setEndReached(true);
    } catch (e) {
      console.warn("home load", e);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [buildQuery, countries.length]);

  const loadMore = useCallback(async () => {
    if (loadingMore || endReached || loading) return;
    setLoadingMore(true);
    try {
      const more = await api<EventItem[]>(`/events?${buildQuery(skipRef.current)}`);
      setFeed((prev) => {
        const seen = new Set(prev.map((p) => p.id));
        const fresh = more.filter((m) => !seen.has(m.id));
        return [...prev, ...fresh];
      });
      skipRef.current += more.length;
      if (more.length < PAGE_SIZE) setEndReached(true);
    } catch (e) {
      console.warn("load more", e);
    } finally {
      setLoadingMore(false);
    }
  }, [buildQuery, loading, loadingMore, endReached]);

  useEffect(() => {
    loadInitial();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [category, era, country]);

  const filteredCountries = useMemo(() => {
    const q = countryQuery.trim().toLowerCase();
    if (!q) return countries;
    return countries.filter(
      (c) =>
        c.code.toLowerCase().includes(q) ||
        Object.values(c.name).some((v) => (v as string)?.toLowerCase().includes(q))
    );
  }, [countries, countryQuery]);

  const selectedCountry = useMemo(() => countries.find((c) => c.code === country), [country, countries]);

  return (
    <View style={{ flex: 1, backgroundColor: colors.surface }}>
      <FlatList
        testID="home-feed"
        data={feed}
        keyExtractor={(item) => item.id}
        contentContainerStyle={{ paddingBottom: spacing.xxxl }}
        ListHeaderComponent={
          <HomeHeader
            insets={insets}
            t={t}
            isPremium={isPremium}
            router={router}
            today={today}
            lang={lang}
            category={category}
            setCategory={setCategory}
            era={era}
            setEra={setEra}
            country={country}
            selectedCountryName={selectedCountry ? ml(selectedCountry.name, lang) : t("allCountries")}
            onOpenCountry={() => setShowCountryModal(true)}
            onClearCountry={() => setCountry("all")}
          />
        }
        renderItem={({ item }) => (
          <FeedCard
            ev={item}
            lang={lang}
            isPremium={isPremium}
            t={t}
            isRTL={isRTL}
            onOpen={() => router.push(`/event/${item.id}`)}
            onCommentPress={() => router.push(`/event/${item.id}`)}
            onLikePress={async () => {
              if (!user) {
                router.push("/auth/login");
                return;
              }
              Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light);
              try {
                const r = await api<{ liked: boolean }>(`/events/${item.id}/like`, { method: "POST" });
                setFeed((prev) =>
                  prev.map((p) =>
                    p.id === item.id ? { ...p, likes: p.likes + (r.liked ? 1 : -1) } : p
                  )
                );
              } catch (e) {
                console.warn(e);
              }
            }}
          />
        )}
        ListFooterComponent={
          loading ? null : loadingMore ? (
            <ActivityIndicator color={colors.brand} style={{ marginVertical: spacing.xl }} />
          ) : endReached && feed.length > 0 ? (
            <Text style={styles.endText}>{t("endOfFeed")}</Text>
          ) : null
        }
        ListEmptyComponent={
          loading ? (
            <ActivityIndicator color={colors.brand} style={{ marginVertical: spacing.xxl }} />
          ) : (
            <Text style={styles.empty}>{t("noEvents")}</Text>
          )
        }
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={() => {
              setRefreshing(true);
              loadInitial();
            }}
            tintColor={colors.brand}
          />
        }
        onEndReached={loadMore}
        onEndReachedThreshold={0.4}
        showsVerticalScrollIndicator={false}
      />

      {/* Country picker modal */}
      <Modal
        visible={showCountryModal}
        animationType="slide"
        presentationStyle="pageSheet"
        onRequestClose={() => setShowCountryModal(false)}
      >
        <View style={[styles.modalRoot, { paddingTop: insets.top }]}>
          <View style={styles.modalHeader}>
            <Pressable onPress={() => setShowCountryModal(false)} testID="country-modal-close">
              <Ionicons name="close" size={26} color={colors.onSurface} />
            </Pressable>
            <Text style={styles.modalTitle}>{t("selectCountry")}</Text>
            <View style={{ width: 26 }} />
          </View>
          <View style={styles.searchBar}>
            <Ionicons name="search" size={18} color={colors.onSurfaceTertiary} />
            <TextInput
              value={countryQuery}
              onChangeText={setCountryQuery}
              placeholder={t("searchPlaceholder")}
              placeholderTextColor={colors.onSurfaceTertiary}
              style={styles.searchInput}
              testID="country-modal-search"
            />
          </View>
          <ScrollView contentContainerStyle={{ padding: spacing.lg }}>
            <Pressable
              testID="country-option-all"
              style={[styles.countryRow, country === "all" && styles.countryRowSelected]}
              onPress={() => {
                setCountry("all");
                setShowCountryModal(false);
              }}
            >
              <View style={[styles.flag, { backgroundColor: colors.surfaceTertiary, alignItems: "center", justifyContent: "center" }]}>
                <Ionicons name="globe-outline" size={20} color={colors.brand} />
              </View>
              <Text style={styles.countryRowName}>{t("allCountries")}</Text>
              {country === "all" && <Ionicons name="checkmark" size={20} color={colors.brand} />}
            </Pressable>
            {filteredCountries.map((c) => (
              <Pressable
                key={c.code}
                testID={`country-option-${c.code}`}
                style={[styles.countryRow, country === c.code && styles.countryRowSelected]}
                onPress={() => {
                  setCountry(c.code);
                  setShowCountryModal(false);
                }}
              >
                <Image source={{ uri: c.flag_url }} style={styles.flag} contentFit="cover" />
                <Text style={styles.countryRowName}>{ml(c.name, lang)}</Text>
                {country === c.code && <Ionicons name="checkmark" size={20} color={colors.brand} />}
              </Pressable>
            ))}
          </ScrollView>
        </View>
      </Modal>
    </View>
  );
}

// ---------- Header (logo + on-this-day + filters) ----------
function HomeHeader(props: {
  insets: any;
  t: (k: string) => string;
  isPremium: boolean;
  router: any;
  today: EventItem[];
  lang: any;
  category: string;
  setCategory: (s: string) => void;
  era: string;
  setEra: (s: string) => void;
  country: string;
  selectedCountryName: string;
  onOpenCountry: () => void;
  onClearCountry: () => void;
}) {
  const {
    insets,
    t,
    isPremium,
    router,
    today,
    lang,
    category,
    setCategory,
    era,
    setEra,
    country,
    selectedCountryName,
    onOpenCountry,
    onClearCountry,
  } = props;

  const heroEv = today[0];

  return (
    <View>
      {/* Header bar */}
      <View style={[styles.header, { paddingTop: insets.top + spacing.md }]}>
        <View style={{ flexDirection: "row", alignItems: "center", gap: spacing.sm }}>
          <Image
            source={require("../../assets/images/logo.png")}
            style={styles.logo}
            contentFit="contain"
          />
          <View>
            <Text style={styles.brand} testID="home-brand">
              EVENTO
            </Text>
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

      {/* On-This-Day Hero */}
      {heroEv && (
        <Pressable
          testID="home-hero"
          onPress={() => router.push(`/event/${heroEv.id}`)}
          style={styles.hero}
        >
          <Image source={{ uri: fallbackImage(heroEv) }} style={styles.heroImg} contentFit="cover" />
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
              {ml(heroEv.title, lang)}
            </Text>
            <Text style={styles.heroSummary} numberOfLines={2}>
              {ml(heroEv.summary, lang)}
            </Text>
            <Text style={styles.heroDate}>{heroEv.date_label}</Text>
          </View>
        </Pressable>
      )}

      {/* On-This-Day chips (free preview) */}
      {today.length > 1 && (
        <View style={{ marginTop: spacing.lg }}>
          <View style={styles.otdHeader}>
            <Text style={styles.sectionTitle}>{t("today")}</Text>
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
                <Text style={styles.otdTitle} numberOfLines={2}>
                  {ml(ev.title, lang)}
                </Text>
                <Text style={styles.otdSummary} numberOfLines={3}>
                  {ml(ev.summary, lang)}
                </Text>
              </Pressable>
            ))}
          </ScrollView>
        </View>
      )}

      {/* Filters block */}
      <View style={styles.filtersWrap}>
        {/* Category chips */}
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
                onPress={() => {
                  Haptics.selectionAsync();
                  setCategory(c.key);
                }}
              >
                <Ionicons
                  name={c.icon}
                  size={14}
                  color={selected ? colors.onBrand : colors.onSurfaceSecondary}
                />
                <Text style={[styles.chipText, selected && styles.chipTextSelected]}>
                  {t(c.key === "all" ? "all" : c.key)}
                </Text>
              </Pressable>
            );
          })}
        </ScrollView>

        {/* Era chips */}
        <ScrollView
          horizontal
          showsHorizontalScrollIndicator={false}
          contentContainerStyle={styles.chipRow}
          testID="home-era-row"
        >
          {ERAS.map((e) => {
            const selected = era === e.key;
            return (
              <Pressable
                key={e.key}
                testID={`era-chip-${e.key}`}
                style={[
                  styles.eraChip,
                  selected && {
                    backgroundColor: e.key === "all" ? colors.brand : ERA_HEX[e.key] || colors.brand,
                    borderColor: e.key === "all" ? colors.brand : ERA_HEX[e.key] || colors.brand,
                  },
                ]}
                onPress={() => {
                  Haptics.selectionAsync();
                  setEra(e.key);
                }}
              >
                <Text style={[styles.chipText, selected && styles.chipTextSelected]}>
                  {t(e.labelKey)}
                </Text>
              </Pressable>
            );
          })}
        </ScrollView>

        {/* Country selector pill */}
        <View style={{ paddingHorizontal: spacing.xl, marginTop: spacing.sm }}>
          <Pressable
            testID="country-selector"
            onPress={onOpenCountry}
            style={styles.countryPill}
          >
            <Ionicons name="earth" size={16} color={colors.brand} />
            <Text style={styles.countryPillText} numberOfLines={1}>
              {selectedCountryName}
            </Text>
            {country !== "all" ? (
              <Pressable hitSlop={10} onPress={onClearCountry}>
                <Ionicons name="close-circle" size={18} color={colors.onSurfaceTertiary} />
              </Pressable>
            ) : (
              <Ionicons name="chevron-down" size={16} color={colors.onSurfaceTertiary} />
            )}
          </Pressable>
        </View>
      </View>

      {/* Feed section title */}
      <View style={[styles.section, { paddingBottom: 0, marginTop: spacing.lg }]}>
        <Text style={styles.sectionTitle}>{t("feed")}</Text>
      </View>
    </View>
  );
}

// ---------- Feed Card ----------
function FeedCard({
  ev,
  lang,
  isPremium,
  t,
  isRTL,
  onOpen,
  onLikePress,
  onCommentPress,
}: {
  ev: EventItem;
  lang: any;
  isPremium: boolean;
  t: (k: string) => string;
  isRTL: boolean;
  onOpen: () => void;
  onLikePress: () => void;
  onCommentPress: () => void;
}) {
  const [liked, setLiked] = useState(false);
  const eraColor = ERA_HEX[ev.era] || colors.brand;
  const yearText = formatYear(ev);

  return (
    <View style={styles.card} testID={`feed-card-${ev.id}`}>
      {/* Card head: avatar with era color + meta */}
      <View style={styles.cardHead}>
        <View style={[styles.cardAvatar, { backgroundColor: eraColor }]}>
          <Ionicons
            name={
              ev.category === "figure"
                ? "person"
                : ev.category === "religion"
                ? "book"
                : ev.category === "sports"
                ? "trophy"
                : "library"
            }
            size={18}
            color={colors.onBrand}
          />
        </View>
        <View style={{ flex: 1 }}>
          <Text style={styles.cardEra}>
            {t(ev.era)} · {t(ev.category)}
          </Text>
          <Text style={styles.cardMeta}>
            {t("posted")} · {ev.date_label || yearText}
          </Text>
        </View>
        {ev.locked && <Ionicons name="lock-closed" size={16} color={colors.warning} />}
      </View>

      {/* Title */}
      <Pressable onPress={onOpen}>
        <Text style={styles.cardTitle} numberOfLines={3}>
          {ml(ev.title, lang)}
        </Text>
      </Pressable>

      {/* Summary */}
      <Pressable onPress={onOpen}>
        <Text style={styles.cardSummary} numberOfLines={4}>
          {ml(ev.summary, lang)}
        </Text>
      </Pressable>

      {/* Image */}
      <Pressable onPress={onOpen}>
        <Image source={{ uri: fallbackImage(ev) }} style={styles.cardImage} contentFit="cover" />
      </Pressable>

      {/* Stats */}
      <View style={styles.cardStats}>
        <View style={{ flexDirection: "row", alignItems: "center", gap: 4 }}>
          <View style={styles.heartIcon}>
            <Ionicons name="heart" size={11} color={colors.onBrand} />
          </View>
          <Text style={styles.statText}>{ev.likes}</Text>
        </View>
        <Pressable onPress={onCommentPress}>
          <Text style={styles.statText}>
            {ev.comments_count || 0} {t("comments")}
          </Text>
        </Pressable>
      </View>

      {/* Action row */}
      <View style={styles.cardActions}>
        <Pressable
          testID={`feed-like-${ev.id}`}
          onPress={() => {
            setLiked((v) => !v);
            onLikePress();
          }}
          style={styles.actionBtn}
        >
          <Ionicons
            name={liked ? "heart" : "heart-outline"}
            size={20}
            color={liked ? colors.brand : colors.onSurfaceSecondary}
          />
          <Text style={[styles.actionText, liked && { color: colors.brand, fontWeight: "700" }]}>
            {t("likeAction")}
          </Text>
        </Pressable>
        <Pressable
          testID={`feed-comment-${ev.id}`}
          onPress={onCommentPress}
          style={styles.actionBtn}
        >
          <Ionicons name="chatbubble-outline" size={19} color={colors.onSurfaceSecondary} />
          <Text style={styles.actionText}>{t("commentAction")}</Text>
        </Pressable>
        <Pressable
          testID={`feed-open-${ev.id}`}
          onPress={onOpen}
          style={styles.actionBtn}
        >
          <Ionicons name="open-outline" size={19} color={colors.onSurfaceSecondary} />
          <Text style={styles.actionText}>{t("explore")}</Text>
        </Pressable>
      </View>
    </View>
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
    height: 240,
    borderRadius: radius.lg,
    overflow: "hidden",
    backgroundColor: colors.surfaceInverse,
  },
  heroImg: { ...StyleSheet.absoluteFillObject },
  heroScrim: { ...StyleSheet.absoluteFillObject },
  heroOverlay: { position: "absolute", left: spacing.lg, right: spacing.lg, bottom: spacing.lg },
  heroLabel: {
    color: colors.warning, fontWeight: "700", fontSize: 11, letterSpacing: 2, textTransform: "uppercase",
  },
  heroBadge: {
    flexDirection: "row", alignItems: "center", gap: 6,
    alignSelf: "flex-start", marginBottom: spacing.sm,
    backgroundColor: "rgba(181,135,53,0.18)",
    paddingHorizontal: spacing.sm, paddingVertical: 4, borderRadius: radius.sm,
  },
  heroTitle: { ...type.h1, color: colors.onSurfaceInverse, fontSize: 22, lineHeight: 28 },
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
  filtersWrap: {
    marginTop: spacing.xl,
    gap: spacing.sm,
    paddingVertical: spacing.sm,
    borderTopWidth: 1, borderTopColor: colors.border,
    backgroundColor: colors.surface,
  },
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
  eraChip: {
    height: 32, paddingHorizontal: spacing.md,
    borderRadius: radius.pill,
    backgroundColor: colors.surfaceSecondary,
    borderWidth: 1, borderColor: colors.border,
    alignItems: "center", justifyContent: "center",
    flexShrink: 0,
  },
  countryPill: {
    flexDirection: "row", alignItems: "center", gap: spacing.sm,
    backgroundColor: colors.surfaceSecondary,
    borderRadius: radius.pill,
    paddingHorizontal: spacing.md, paddingVertical: 10,
    borderWidth: 1, borderColor: colors.border,
  },
  countryPillText: { flex: 1, ...type.body, fontWeight: "600" },
  section: { marginTop: spacing.xl, paddingHorizontal: spacing.xl },
  sectionTitle: { ...type.label, marginBottom: spacing.md },
  empty: { ...type.small, fontStyle: "italic", textAlign: "center", paddingVertical: spacing.xxl },
  endText: { ...type.small, fontStyle: "italic", textAlign: "center", paddingVertical: spacing.xl },
  // Feed card
  card: {
    marginHorizontal: spacing.xl,
    marginTop: spacing.md,
    backgroundColor: colors.surfaceSecondary,
    borderRadius: radius.md,
    borderWidth: 1, borderColor: colors.border,
    paddingVertical: spacing.md,
  },
  cardHead: {
    flexDirection: "row", alignItems: "center", gap: spacing.sm,
    paddingHorizontal: spacing.md, marginBottom: spacing.sm,
  },
  cardAvatar: {
    width: 40, height: 40, borderRadius: 20,
    alignItems: "center", justifyContent: "center",
  },
  cardEra: { ...type.body, fontWeight: "700", fontSize: 13 },
  cardMeta: { ...type.small, fontSize: 11, color: colors.onSurfaceTertiary, marginTop: 1 },
  cardTitle: {
    fontFamily: serif, fontSize: 19, lineHeight: 26, fontWeight: "600", color: colors.onSurface,
    paddingHorizontal: spacing.md, marginTop: 2,
  },
  cardSummary: { ...type.body, color: colors.onSurfaceSecondary, paddingHorizontal: spacing.md, marginTop: spacing.xs, lineHeight: 21 },
  cardImage: { width: "100%", height: 200, marginTop: spacing.md, backgroundColor: colors.surfaceTertiary },
  cardStats: {
    flexDirection: "row", justifyContent: "space-between",
    paddingHorizontal: spacing.md, paddingVertical: spacing.sm,
    borderBottomWidth: 1, borderBottomColor: colors.border,
  },
  heartIcon: {
    width: 18, height: 18, borderRadius: 9, backgroundColor: colors.brand,
    alignItems: "center", justifyContent: "center",
  },
  statText: { ...type.small, fontSize: 12 },
  cardActions: { flexDirection: "row", paddingTop: spacing.sm, paddingHorizontal: 0 },
  actionBtn: {
    flex: 1,
    flexDirection: "row", alignItems: "center", justifyContent: "center",
    gap: 6, paddingVertical: spacing.sm,
  },
  actionText: { ...type.body, fontSize: 13, fontWeight: "600", color: colors.onSurfaceSecondary },
  // Country modal
  modalRoot: { flex: 1, backgroundColor: colors.surface },
  modalHeader: {
    flexDirection: "row", alignItems: "center", justifyContent: "space-between",
    paddingHorizontal: spacing.xl, paddingVertical: spacing.md,
    borderBottomWidth: 1, borderBottomColor: colors.border,
  },
  modalTitle: { ...type.h2, fontSize: 18 },
  searchBar: {
    flexDirection: "row", alignItems: "center", gap: spacing.sm,
    marginHorizontal: spacing.xl, marginTop: spacing.md,
    backgroundColor: colors.surfaceSecondary, borderRadius: radius.pill,
    paddingHorizontal: spacing.md, paddingVertical: 10,
    borderWidth: 1, borderColor: colors.border,
  },
  searchInput: { flex: 1, ...type.body, color: colors.onSurface },
  countryRow: {
    flexDirection: "row", alignItems: "center", gap: spacing.md,
    paddingVertical: spacing.md, paddingHorizontal: spacing.sm,
    borderBottomWidth: 1, borderBottomColor: colors.border,
  },
  countryRowSelected: { backgroundColor: colors.brandTertiary },
  countryRowName: { flex: 1, ...type.bodyLg, fontWeight: "600" },
  flag: { width: 36, height: 26, borderRadius: 4 },
});
