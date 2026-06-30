import React, { useEffect, useState } from "react";
import { View, Text, ScrollView, Pressable, StyleSheet, ActivityIndicator } from "react-native";
import { Image } from "expo-image";
import { Ionicons } from "@expo/vector-icons";
import { useLocalSearchParams, useRouter } from "expo-router";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { api, ml, type Country, type EventItem } from "@/src/lib/api";
import { useLang } from "@/src/lib/lang";
import { colors, spacing, radius, type, serif } from "@/src/lib/theme";
import { EventRow } from "../(tabs)/index";

export default function CountryDetail() {
  const { code } = useLocalSearchParams<{ code: string }>();
  const insets = useSafeAreaInsets();
  const { t, lang } = useLang();
  const router = useRouter();
  const [country, setCountry] = useState<Country | null>(null);
  const [events, setEvents] = useState<EventItem[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    (async () => {
      try {
        const [c, ev] = await Promise.all([
          api<Country>(`/countries/${code}`),
          api<EventItem[]>(`/events?country=${code}&limit=100`),
        ]);
        setCountry(c); setEvents(ev);
      } catch (e) { console.warn(e); }
      finally { setLoading(false); }
    })();
  }, [code]);

  if (loading || !country) {
    return <View style={{ flex: 1, alignItems: "center", justifyContent: "center", backgroundColor: colors.surface }}><ActivityIndicator color={colors.brand} /></View>;
  }

  return (
    <ScrollView style={{ flex: 1, backgroundColor: colors.surface }} contentContainerStyle={{ paddingBottom: 120 }}>
      <View style={[styles.header, { paddingTop: insets.top + spacing.sm }]}>
        <Pressable testID="country-back" onPress={() => router.back()} style={styles.back}>
          <Ionicons name="arrow-back" size={22} color={colors.onSurface} />
        </Pressable>
      </View>
      <View style={styles.heroBlock}>
        <Image source={{ uri: country.flag_url }} style={styles.flag} contentFit="cover" />
        <Text style={styles.name}>{ml(country.name, lang)}</Text>
        <Text style={styles.region}>{country.region}</Text>
      </View>
      <View style={{ paddingHorizontal: spacing.xl }}>
        <Text style={styles.section}>{t("history")} · {events.length}</Text>
        {events.length === 0 ? (
          <Text style={styles.empty}>{t("noEvents")}</Text>
        ) : (
          events.map((e) => <EventRow key={e.id} ev={e} lang={lang} onPress={() => router.push(`/event/${e.id}`)} />)
        )}
      </View>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  header: { paddingHorizontal: spacing.lg },
  back: { width: 40, height: 40, borderRadius: 20, alignItems: "center", justifyContent: "center", backgroundColor: colors.surfaceSecondary },
  heroBlock: { alignItems: "center", paddingVertical: spacing.xl },
  flag: { width: 140, height: 90, borderRadius: radius.md, borderWidth: 1, borderColor: colors.border },
  name: { fontFamily: serif, fontSize: 32, fontWeight: "700", color: colors.onSurface, marginTop: spacing.md },
  region: { ...type.small, marginTop: 2 },
  section: { ...type.label, marginTop: spacing.lg, marginBottom: spacing.sm },
  empty: { ...type.small, fontStyle: "italic", textAlign: "center", marginTop: spacing.xl },
});
