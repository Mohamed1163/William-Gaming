import React, { useEffect, useState, useCallback } from "react";
import { View, Text, ScrollView, Pressable, StyleSheet, ActivityIndicator, TextInput, KeyboardAvoidingView, Platform } from "react-native";
import { Image } from "expo-image";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";
import { useLocalSearchParams, useRouter } from "expo-router";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import * as Haptics from "expo-haptics";
import { api, ml, type EventItem } from "@/src/lib/api";
import { useAuth } from "@/src/lib/auth";
import { useLang } from "@/src/lib/lang";
import { colors, spacing, radius, type, serif } from "@/src/lib/theme";

interface Comment { id: string; user_name: string; text: string; created_at: string }

export default function EventDetail() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const insets = useSafeAreaInsets();
  const { t, lang } = useLang();
  const { user, isPremium } = useAuth();
  const router = useRouter();
  const [ev, setEv] = useState<EventItem | null>(null);
  const [comments, setComments] = useState<Comment[]>([]);
  const [liked, setLiked] = useState(false);
  const [likes, setLikes] = useState(0);
  const [loading, setLoading] = useState(true);
  const [commentText, setCommentText] = useState("");
  const [fullStory, setFullStory] = useState<string>("");
  const [storyLoading, setStoryLoading] = useState(false);

  const load = useCallback(async () => {
    if (!id) return;
    try {
      const [e, c, l] = await Promise.all([
        api<EventItem>(`/events/${id}`),
        api<Comment[]>(`/events/${id}/comments`),
        user ? api<{ liked: boolean }>(`/events/${id}/liked`) : Promise.resolve({ liked: false }),
      ]);
      setEv(e); setComments(c); setLikes(e.likes); setLiked(l.liked);
    } catch (err) { console.warn(err); }
    finally { setLoading(false); }
  }, [id, user]);

  useEffect(() => { load(); }, [load]);

  const toggleLike = async () => {
    if (!user) { router.push("/auth/login"); return; }
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light);
    try {
      const r = await api<{ liked: boolean }>(`/events/${id}/like`, { method: "POST" });
      setLiked(r.liked);
      setLikes((n) => n + (r.liked ? 1 : -1));
    } catch (e) { console.warn(e); }
  };

  const postComment = async () => {
    if (!commentText.trim()) return;
    if (!isPremium) { router.push("/paywall"); return; }
    try {
      const c = await api<Comment>(`/events/${id}/comments`, { method: "POST", body: { text: commentText.trim() } });
      setComments((p) => [c, ...p]);
      setCommentText("");
    } catch (e: any) {
      if (String(e.message).toLowerCase().includes("premium")) router.push("/paywall");
    }
  };

  const generateStory = async () => {
    if (!isPremium) { router.push("/paywall"); return; }
    setStoryLoading(true);
    try {
      const r = await api<{ story: string }>(`/events/${id}/generate-story`, { method: "POST" });
      setFullStory(r.story);
    } catch (e) { console.warn(e); }
    finally { setStoryLoading(false); }
  };

  if (loading || !ev) {
    return <View style={{ flex: 1, alignItems: "center", justifyContent: "center", backgroundColor: colors.surface }}><ActivityIndicator color={colors.brand} /></View>;
  }

  const heroImg = ev.image_url || `https://images.unsplash.com/photo-1564769662533-4f00a87b4056?w=1200`;
  const storyText = fullStory || ml(ev.story, lang);
  const showStory = isPremium && storyText;

  return (
    <KeyboardAvoidingView behavior={Platform.OS === "ios" ? "padding" : "height"} style={{ flex: 1, backgroundColor: colors.surface }}>
      <ScrollView contentContainerStyle={{ paddingBottom: 140 }}>
        <View style={styles.hero}>
          <Image source={{ uri: heroImg }} style={StyleSheet.absoluteFillObject} contentFit="cover" />
          <LinearGradient colors={["transparent", "rgba(28,26,23,0.9)"]} style={StyleSheet.absoluteFillObject} />
          <View style={[styles.heroTop, { paddingTop: insets.top + spacing.sm }]}>
            <Pressable testID="event-back" onPress={() => router.back()} style={styles.iconBtn}>
              <Ionicons name="arrow-back" size={22} color={colors.onSurfaceInverse} />
            </Pressable>
          </View>
          <View style={styles.heroBottom}>
            <Text style={styles.heroEra}>{ev.era.toUpperCase()} · {ev.category.toUpperCase()}</Text>
            <Text style={styles.heroTitle} testID="event-title">{ml(ev.title, lang)}</Text>
            <Text style={styles.heroDate}>{ev.date_label}</Text>
          </View>
        </View>

        <View style={styles.body}>
          <Text style={styles.summary}>{ml(ev.summary, lang)}</Text>

          {ev.locked && !showStory ? (
            <View style={styles.locked}>
              <Ionicons name="lock-closed" size={28} color={colors.warning} />
              <Text style={styles.lockedTitle}>{t("locked")}</Text>
              <Pressable testID="event-unlock-btn" style={styles.unlockBtn} onPress={() => router.push("/paywall")}>
                <Text style={styles.unlockText}>{t("unlock")}</Text>
              </Pressable>
            </View>
          ) : showStory ? (
            <Text style={styles.story} testID="event-story">{storyText}</Text>
          ) : (
            <Pressable testID="event-gen-story" onPress={generateStory} style={styles.unlockBtn}>
              {storyLoading ? <ActivityIndicator color={colors.onBrand} /> : <Text style={styles.unlockText}>{t("generateStory")}</Text>}
            </Pressable>
          )}

          <View style={styles.actions}>
            <Pressable testID="event-like-btn" onPress={toggleLike} style={styles.likeBtn}>
              <Ionicons name={liked ? "heart" : "heart-outline"} size={22} color={liked ? colors.brand : colors.onSurface} />
              <Text style={styles.likeCount}>{likes}</Text>
            </Pressable>
          </View>

          <Text style={styles.section}>{t("comments")}</Text>
          {comments.length === 0 && <Text style={styles.muted}>—</Text>}
          {comments.map((c) => (
            <View key={c.id} style={styles.comment}>
              <Text style={styles.commentName}>{c.user_name}</Text>
              <Text style={styles.commentText}>{c.text}</Text>
            </View>
          ))}

          <View style={styles.commentInputWrap}>
            {!user ? (
              <Pressable
                testID="event-login-cta"
                style={[styles.commentInput, { justifyContent: "center" }]}
                onPress={() => router.push("/auth/login")}
              >
                <Text style={{ color: colors.onSurfaceTertiary }}>{t("login")} →</Text>
              </Pressable>
            ) : !isPremium ? (
              <Pressable
                testID="event-comment-paywall"
                style={styles.commentPaywall}
                onPress={() => router.push("/paywall")}
              >
                <Ionicons name="lock-closed" size={14} color={colors.warning} />
                <Text style={styles.commentPaywallText} numberOfLines={2}>{t("premiumToComment")}</Text>
                <Text style={styles.commentPaywallCTA}>{t("unlock")}</Text>
              </Pressable>
            ) : (
              <>
                <TextInput
                  testID="event-comment-input"
                  value={commentText}
                  onChangeText={setCommentText}
                  placeholder={t("addComment")}
                  placeholderTextColor={colors.onSurfaceTertiary}
                  style={styles.commentInput}
                  multiline
                />
                <Pressable testID="event-comment-send" style={styles.sendBtn} onPress={postComment}>
                  <Ionicons name="send" size={18} color={colors.onBrand} />
                </Pressable>
              </>
            )}
          </View>
        </View>
      </ScrollView>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  hero: { height: 320, backgroundColor: colors.surfaceInverse },
  heroTop: { flexDirection: "row", paddingHorizontal: spacing.lg },
  iconBtn: { width: 40, height: 40, borderRadius: 20, backgroundColor: "rgba(0,0,0,0.4)", alignItems: "center", justifyContent: "center" },
  heroBottom: { position: "absolute", bottom: spacing.lg, left: spacing.xl, right: spacing.xl },
  heroEra: { color: colors.warning, fontSize: 11, letterSpacing: 2, fontWeight: "700", marginBottom: spacing.xs },
  heroTitle: { fontFamily: serif, fontSize: 28, color: colors.onSurfaceInverse, lineHeight: 34, fontWeight: "700" },
  heroDate: { color: colors.onSurfaceInverse, opacity: 0.7, fontSize: 13, marginTop: spacing.xs },
  body: { padding: spacing.xl, gap: spacing.md },
  summary: { ...type.bodyLg, fontStyle: "italic", color: colors.onSurfaceSecondary },
  locked: {
    backgroundColor: colors.surfaceSecondary,
    borderRadius: radius.md, padding: spacing.xl,
    alignItems: "center", gap: spacing.sm,
    borderWidth: 1, borderColor: colors.border,
  },
  lockedTitle: { ...type.h2, color: colors.onSurfaceSecondary },
  unlockBtn: { backgroundColor: colors.brand, paddingHorizontal: spacing.xl, paddingVertical: spacing.md, borderRadius: radius.md, alignItems: "center" },
  unlockText: { color: colors.onBrand, fontWeight: "700" },
  story: { ...type.bodyLg, lineHeight: 26 },
  actions: { flexDirection: "row", gap: spacing.md, marginTop: spacing.lg },
  likeBtn: { flexDirection: "row", alignItems: "center", gap: 8, paddingHorizontal: spacing.lg, paddingVertical: spacing.sm, borderRadius: radius.pill, backgroundColor: colors.surfaceSecondary, borderWidth: 1, borderColor: colors.border },
  likeCount: { fontWeight: "700", color: colors.onSurface },
  section: { ...type.label, marginTop: spacing.lg },
  muted: { ...type.small, fontStyle: "italic" },
  comment: { borderTopWidth: 1, borderTopColor: colors.border, paddingVertical: spacing.md },
  commentName: { ...type.body, fontWeight: "700" },
  commentText: { ...type.body, color: colors.onSurfaceSecondary, marginTop: 2 },
  commentInputWrap: { flexDirection: "row", alignItems: "flex-end", gap: spacing.sm, marginTop: spacing.md },
  commentInput: { flex: 1, minHeight: 44, maxHeight: 120, backgroundColor: colors.surfaceSecondary, borderRadius: radius.md, paddingHorizontal: spacing.md, paddingVertical: spacing.sm, ...type.body, borderWidth: 1, borderColor: colors.border },
  sendBtn: { width: 44, height: 44, borderRadius: 22, backgroundColor: colors.brand, alignItems: "center", justifyContent: "center" },
  commentPaywall: {
    flex: 1, flexDirection: "row", alignItems: "center", gap: spacing.sm,
    backgroundColor: colors.brandTertiary, borderWidth: 1, borderColor: colors.brand,
    borderRadius: radius.md, paddingHorizontal: spacing.md, paddingVertical: spacing.md,
  },
  commentPaywallText: { flex: 1, ...type.small, color: colors.onBrandTertiary, fontWeight: "600" },
  commentPaywallCTA: { color: colors.brand, fontWeight: "700", fontSize: 12, letterSpacing: 0.5 },
});
