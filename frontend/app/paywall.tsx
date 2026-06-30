import React, { useState } from "react";
import { View, Text, Pressable, StyleSheet, ScrollView } from "react-native";
import { Image } from "expo-image";
import { Ionicons } from "@expo/vector-icons";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useRouter } from "expo-router";
import { api } from "@/src/lib/api";
import { useAuth } from "@/src/lib/auth";
import { useLang } from "@/src/lib/lang";
import { colors, spacing, radius, type, serif } from "@/src/lib/theme";

const PLANS = [
  { id: "yearly", price: "€59.99", per: "perYear", note: "Save 28%" },
  { id: "monthly", price: "€6.99", per: "perMonth", note: "" },
] as const;

const PAY_METHODS = [
  { id: "card", icon: "card" as const, label: "card" },
  { id: "paypal", icon: "logo-paypal" as const, label: "paypal" },
  { id: "blik", icon: "phone-portrait" as const, label: "blik" },
  { id: "bank", icon: "business" as const, label: "bank" },
];

export default function Paywall() {
  const insets = useSafeAreaInsets();
  const { t } = useLang();
  const { refresh } = useAuth();
  const router = useRouter();
  const [plan, setPlan] = useState<"monthly" | "yearly">("yearly");
  const [method, setMethod] = useState<string>("card");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const start = async () => {
    setBusy(true); setErr(null);
    try {
      await api("/subscription/start-trial", { method: "POST", body: { plan, payment_method: method } });
      await refresh();
      router.back();
    } catch (e: any) { setErr(e.message); }
    finally { setBusy(false); }
  };

  return (
    <ScrollView style={{ flex: 1, backgroundColor: colors.surfaceInverse }} contentContainerStyle={{ paddingBottom: 120 }}>
      <View style={{ paddingTop: insets.top + spacing.md, paddingHorizontal: spacing.xl }}>
        <Pressable testID="paywall-close" onPress={() => router.back()} style={styles.closeBtn}>
          <Ionicons name="close" size={22} color={colors.onSurfaceInverse} />
        </Pressable>
      </View>

      <Image
        source={{ uri: "https://images.unsplash.com/photo-1676616756850-604906fee601?w=800" }}
        style={styles.heroImg}
        contentFit="cover"
      />

      <View style={styles.body}>
        <Text style={styles.title} testID="paywall-title">{t("paywallTitle")}</Text>
        <Text style={styles.subtitle}>{t("paywallSubtitle")}</Text>

        <View style={styles.features}>
          {["paywallFeature1", "paywallFeature2", "paywallFeature3", "paywallFeature4"].map((k) => (
            <View key={k} style={styles.featureRow}>
              <Ionicons name="checkmark-circle" size={18} color={colors.warning} />
              <Text style={styles.featureText}>{t(k)}</Text>
            </View>
          ))}
        </View>

        <View style={styles.plans}>
          {PLANS.map((p) => {
            const sel = plan === p.id;
            return (
              <Pressable
                key={p.id}
                testID={`plan-${p.id}`}
                style={[styles.planCard, sel && styles.planSel]}
                onPress={() => setPlan(p.id as any)}
              >
                {p.note ? <Text style={styles.planBadge}>{p.note}</Text> : null}
                <Text style={[styles.planLabel, sel && { color: colors.warning }]}>{t(p.id)}</Text>
                <Text style={styles.planPrice}>{p.price}</Text>
                <Text style={styles.planPer}>{t(p.per)}</Text>
              </Pressable>
            );
          })}
        </View>

        <Text style={styles.section}>{t("paymentMethod")}</Text>
        <View style={styles.methods}>
          {PAY_METHODS.map((m) => {
            const sel = method === m.id;
            return (
              <Pressable
                key={m.id}
                testID={`method-${m.id}`}
                style={[styles.method, sel && styles.methodSel]}
                onPress={() => setMethod(m.id)}
              >
                <Ionicons name={m.icon} size={20} color={sel ? colors.warning : colors.onSurfaceInverse} />
                <Text style={[styles.methodText, sel && { color: colors.warning }]}>{t(m.label)}</Text>
              </Pressable>
            );
          })}
        </View>

        {err && <Text style={styles.err}>{err}</Text>}
        <Pressable testID="paywall-cta" style={[styles.cta, busy && { opacity: 0.6 }]} disabled={busy} onPress={start}>
          <Text style={styles.ctaText}>{t("startTrial")}</Text>
        </Pressable>
        <Text style={styles.fine}>
          7 days free, then {plan === "yearly" ? "€59.99/year" : "€6.99/month"} · Cancel anytime
        </Text>
      </View>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  closeBtn: { alignSelf: "flex-end", padding: spacing.xs },
  heroImg: { width: "100%", height: 180 },
  body: { padding: spacing.xl, gap: spacing.md },
  title: { fontFamily: serif, fontSize: 30, color: colors.onSurfaceInverse, fontWeight: "700", lineHeight: 36 },
  subtitle: { color: colors.onSurfaceInverse, opacity: 0.7, fontSize: 14, lineHeight: 21 },
  features: { gap: spacing.sm, marginTop: spacing.md },
  featureRow: { flexDirection: "row", alignItems: "center", gap: spacing.sm },
  featureText: { color: colors.onSurfaceInverse, fontSize: 14 },
  plans: { flexDirection: "row", gap: spacing.md, marginTop: spacing.lg },
  planCard: {
    flex: 1, backgroundColor: "rgba(255,255,255,0.06)",
    borderWidth: 1, borderColor: "rgba(255,255,255,0.12)",
    borderRadius: radius.md, padding: spacing.lg, gap: 2, position: "relative",
  },
  planSel: { borderColor: colors.warning, backgroundColor: "rgba(181,135,53,0.12)" },
  planBadge: { position: "absolute", top: -10, right: spacing.md, backgroundColor: colors.warning, color: "#1C1A17", fontSize: 10, fontWeight: "700", paddingHorizontal: 6, paddingVertical: 2, borderRadius: 4 },
  planLabel: { color: colors.onSurfaceInverse, fontSize: 12, fontWeight: "700", textTransform: "uppercase", letterSpacing: 1 },
  planPrice: { color: colors.onSurfaceInverse, fontSize: 24, fontWeight: "700", fontFamily: serif },
  planPer: { color: colors.onSurfaceInverse, opacity: 0.6, fontSize: 11 },
  section: { color: colors.onSurfaceInverse, opacity: 0.7, fontSize: 11, fontWeight: "700", letterSpacing: 1, textTransform: "uppercase", marginTop: spacing.md },
  methods: { flexDirection: "row", flexWrap: "wrap", gap: spacing.sm },
  method: {
    flexDirection: "row", alignItems: "center", gap: 6,
    paddingHorizontal: spacing.md, paddingVertical: spacing.sm,
    borderRadius: radius.pill, borderWidth: 1, borderColor: "rgba(255,255,255,0.12)",
    backgroundColor: "rgba(255,255,255,0.04)",
  },
  methodSel: { borderColor: colors.warning },
  methodText: { color: colors.onSurfaceInverse, fontSize: 13, fontWeight: "600" },
  cta: { backgroundColor: colors.brand, paddingVertical: spacing.md, borderRadius: radius.md, alignItems: "center", marginTop: spacing.lg },
  ctaText: { color: colors.onBrand, fontWeight: "700", fontSize: 15 },
  fine: { color: colors.onSurfaceInverse, opacity: 0.5, fontSize: 11, textAlign: "center", marginTop: spacing.sm },
  err: { color: colors.error, fontSize: 13, textAlign: "center" },
});
