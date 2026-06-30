import React from "react";
import { View, Text, ScrollView, Pressable, StyleSheet } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { Ionicons } from "@expo/vector-icons";
import { useRouter } from "expo-router";
import { useAuth } from "@/src/lib/auth";
import { useLang } from "@/src/lib/lang";
import { LANG_LABELS } from "@/src/lib/i18n";
import type { Lang } from "@/src/lib/api";
import { colors, spacing, radius, type } from "@/src/lib/theme";

const LANGS: Lang[] = ["en", "ar", "fr", "es", "pt"];

export default function ProfileScreen() {
  const insets = useSafeAreaInsets();
  const { user, signOut, isPremium } = useAuth();
  const { t, lang, setLang } = useLang();
  const router = useRouter();

  const sub = user?.subscription_status || "free";
  const isAdmin = user?.role === "admin";

  return (
    <ScrollView
      style={{ flex: 1, backgroundColor: colors.surface }}
      contentContainerStyle={{ paddingTop: insets.top + spacing.md, paddingBottom: 120, paddingHorizontal: spacing.xl }}
    >
      <Text style={styles.title}>{t("profile")}</Text>

      <View style={styles.userCard}>
        <View style={styles.avatar}>
          <Ionicons name="person" size={28} color={colors.onBrand} />
        </View>
        <View style={{ flex: 1 }}>
          <Text style={styles.userName} testID="profile-name">{user?.name || "—"}</Text>
          <Text style={styles.userEmail}>{user?.email}</Text>
          <View style={[styles.badge, isPremium ? styles.badgePremium : styles.badgeFree]}>
            <Ionicons name={isPremium ? "sparkles" : "lock-closed"} size={11} color={isPremium ? colors.onBrand : colors.onSurfaceSecondary} />
            <Text style={[styles.badgeText, isPremium && { color: colors.onBrand }]}>
              {sub === "trialing" ? t("trialActive") : sub === "active" ? t("active") : sub === "cancelled" ? t("cancelled") : t("freeAccount")}
            </Text>
          </View>
        </View>
      </View>

      {!isPremium && (
        <Pressable testID="profile-upgrade-btn" style={styles.cta} onPress={() => router.push("/paywall")}>
          <Ionicons name="sparkles" size={18} color={colors.onBrand} />
          <Text style={styles.ctaText}>{t("unlock")}</Text>
        </Pressable>
      )}

      <Text style={styles.section}>{t("language")}</Text>
      <View style={styles.langRow}>
        {LANGS.map((l) => (
          <Pressable
            key={l}
            testID={`lang-${l}`}
            style={[styles.langChip, lang === l && styles.langChipSel]}
            onPress={() => setLang(l)}
          >
            <Text style={[styles.langText, lang === l && styles.langTextSel]}>{LANG_LABELS[l]}</Text>
          </Pressable>
        ))}
      </View>

      <Text style={styles.section}>{t("subscription")}</Text>
      <Pressable style={styles.row} onPress={() => router.push("/paywall")}>
        <Ionicons name="card" size={20} color={colors.onSurface} />
        <Text style={styles.rowText}>{t("subscription")}</Text>
        <Ionicons name="chevron-forward" size={18} color={colors.onSurfaceTertiary} />
      </Pressable>

      {isAdmin && (
        <>
          <Text style={styles.section}>{t("admin")}</Text>
          <Pressable testID="profile-admin-btn" style={styles.row} onPress={() => router.push("/admin")}>
            <Ionicons name="construct" size={20} color={colors.onSurface} />
            <Text style={styles.rowText}>{t("admin")}</Text>
            <Ionicons name="chevron-forward" size={18} color={colors.onSurfaceTertiary} />
          </Pressable>
        </>
      )}

      <Pressable testID="profile-logout-btn" style={[styles.row, { marginTop: spacing.xl }]} onPress={async () => { await signOut(); router.replace("/auth/login"); }}>
        <Ionicons name="log-out" size={20} color={colors.error} />
        <Text style={[styles.rowText, { color: colors.error }]}>{t("logout")}</Text>
      </Pressable>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  title: { ...type.h1, marginBottom: spacing.lg },
  userCard: {
    flexDirection: "row", alignItems: "center", gap: spacing.md,
    backgroundColor: colors.surfaceSecondary,
    borderRadius: radius.lg, padding: spacing.lg,
    borderWidth: 1, borderColor: colors.border,
  },
  avatar: {
    width: 56, height: 56, borderRadius: 28,
    backgroundColor: colors.brand, alignItems: "center", justifyContent: "center",
  },
  userName: { ...type.h2, fontSize: 18 },
  userEmail: { ...type.small, marginTop: 2 },
  badge: {
    flexDirection: "row", alignItems: "center", gap: 4, alignSelf: "flex-start",
    paddingHorizontal: spacing.sm, paddingVertical: 3, borderRadius: radius.pill,
    marginTop: spacing.sm,
  },
  badgePremium: { backgroundColor: colors.brand },
  badgeFree: { backgroundColor: colors.surfaceTertiary },
  badgeText: { fontSize: 10, fontWeight: "700", color: colors.onSurfaceSecondary },
  cta: {
    marginTop: spacing.lg,
    flexDirection: "row", alignItems: "center", justifyContent: "center", gap: spacing.sm,
    backgroundColor: colors.brand, paddingVertical: spacing.md, borderRadius: radius.md,
  },
  ctaText: { color: colors.onBrand, fontWeight: "700", fontSize: 15 },
  section: { ...type.label, marginTop: spacing.xl, marginBottom: spacing.md },
  langRow: { flexDirection: "row", flexWrap: "wrap", gap: spacing.sm },
  langChip: {
    paddingHorizontal: spacing.md, paddingVertical: 8,
    borderRadius: radius.pill, backgroundColor: colors.surfaceSecondary,
    borderWidth: 1, borderColor: colors.border,
  },
  langChipSel: { backgroundColor: colors.brand, borderColor: colors.brand },
  langText: { ...type.body, fontSize: 13, fontWeight: "600", color: colors.onSurfaceSecondary },
  langTextSel: { color: colors.onBrand },
  row: {
    flexDirection: "row", alignItems: "center", gap: spacing.md,
    paddingVertical: spacing.md, paddingHorizontal: spacing.lg,
    backgroundColor: colors.surfaceSecondary,
    borderRadius: radius.md, marginTop: spacing.sm,
    borderWidth: 1, borderColor: colors.border,
  },
  rowText: { ...type.bodyLg, flex: 1, fontWeight: "600" },
});
