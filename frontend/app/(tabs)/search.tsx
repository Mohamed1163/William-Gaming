import React, { useState, useCallback } from "react";
import { View, Text, TextInput, ScrollView, StyleSheet, Pressable, ActivityIndicator } from "react-native";
import { Image } from "expo-image";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { Ionicons } from "@expo/vector-icons";
import { useRouter } from "expo-router";
import { api, ml, type EventItem, type Country } from "@/src/lib/api";
import { useLang } from "@/src/lib/lang";
import { colors, spacing, radius, type } from "@/src/lib/theme";
import { EventRow } from "./index";

export default function SearchScreen() {
  const insets = useSafeAreaInsets();
  const { t, lang } = useLang();
  const router = useRouter();
  const [q, setQ] = useState("");
  const [loading, setLoading] = useState(false);
  const [events, setEvents] = useState<EventItem[]>([]);
  const [countries, setCountries] = useState<Country[]>([]);

  const doSearch = useCallback(async (text: string) => {
    if (text.trim().length < 2) {
      setEvents([]); setCountries([]); return;
    }
    setLoading(true);
    try {
      const res = await api<{ events: EventItem[]; countries: Country[] }>(`/search?q=${encodeURIComponent(text)}`);
      setEvents(res.events); setCountries(res.countries);
    } catch (e) {
      console.warn("search", e);
    } finally { setLoading(false); }
  }, []);

  return (
    <View style={{ flex: 1, backgroundColor: colors.surface, paddingTop: insets.top }}>
      <View style={styles.header}>
        <Text style={styles.title}>{t("search")}</Text>
        <View style={styles.inputWrap}>
          <Ionicons name="search" size={18} color={colors.onSurfaceTertiary} />
          <TextInput
            testID="search-input"
            value={q}
            onChangeText={(text) => { setQ(text); doSearch(text); }}
            placeholder={t("searchPlaceholder")}
            placeholderTextColor={colors.onSurfaceTertiary}
            style={styles.input}
            autoCorrect={false}
            autoCapitalize="none"
          />
        </View>
      </View>

      <ScrollView contentContainerStyle={{ padding: spacing.xl, paddingBottom: 120 }}>
        {loading && <ActivityIndicator color={colors.brand} style={{ marginVertical: spacing.lg }} />}
        {!loading && q.length >= 2 && events.length === 0 && countries.length === 0 && (
          <Text style={styles.empty}>{t("noResults")}</Text>
        )}
        {countries.length > 0 && (
          <>
            <Text style={styles.section}>{t("countries")}</Text>
            <View style={styles.row}>
              {countries.map((c) => (
                <Pressable
                  key={c.code}
                  testID={`search-country-${c.code}`}
                  style={styles.chip}
                  onPress={() => router.push(`/country/${c.code}`)}
                >
                  <Image source={{ uri: c.flag_url }} style={styles.flag} contentFit="cover" />
                  <Text style={styles.chipText}>{ml(c.name, lang)}</Text>
                </Pressable>
              ))}
            </View>
          </>
        )}
        {events.length > 0 && (
          <>
            <Text style={styles.section}>{t("history")}</Text>
            {events.map((ev) => <EventRow key={ev.id} ev={ev} lang={lang} onPress={() => router.push(`/event/${ev.id}`)} />)}
          </>
        )}
      </ScrollView>
    </View>
  );
}

const styles = StyleSheet.create({
  header: { paddingHorizontal: spacing.xl, paddingVertical: spacing.md, backgroundColor: colors.surface, borderBottomWidth: 1, borderBottomColor: colors.border },
  title: { ...type.h1, marginBottom: spacing.md },
  inputWrap: {
    flexDirection: "row", alignItems: "center", gap: spacing.sm,
    backgroundColor: colors.surfaceSecondary,
    borderWidth: 1, borderColor: colors.border,
    paddingHorizontal: spacing.md, paddingVertical: spacing.sm,
    borderRadius: radius.md,
  },
  input: { flex: 1, ...type.body, padding: 0, color: colors.onSurface },
  section: { ...type.label, marginTop: spacing.lg, marginBottom: spacing.sm },
  row: { flexDirection: "row", flexWrap: "wrap", gap: spacing.sm },
  chip: { flexDirection: "row", alignItems: "center", gap: 8, backgroundColor: colors.surfaceSecondary, paddingHorizontal: spacing.md, paddingVertical: 6, borderRadius: radius.pill, borderWidth: 1, borderColor: colors.border },
  flag: { width: 20, height: 14, borderRadius: 2 },
  chipText: { ...type.body, fontSize: 13, fontWeight: "600" },
  empty: { ...type.small, fontStyle: "italic", textAlign: "center", marginTop: spacing.xl },
});
