import React, { useState } from "react";
import { View, Text, TextInput, Pressable, StyleSheet, KeyboardAvoidingView, Platform, ScrollView } from "react-native";
import { Image } from "expo-image";
import { useRouter } from "expo-router";
import { useAuth } from "@/src/lib/auth";
import { useLang } from "@/src/lib/lang";
import { colors, spacing, radius, type } from "@/src/lib/theme";

export default function Register() {
  const router = useRouter();
  const { signUp } = useAuth();
  const { t } = useLang();
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setError(null);
    setBusy(true);
    try {
      await signUp(email.trim(), password, name.trim());
      router.replace("/(tabs)");
    } catch (e: any) {
      setError(e.message || "Register failed");
    } finally { setBusy(false); }
  };

  return (
    <KeyboardAvoidingView behavior={Platform.OS === "ios" ? "padding" : "height"} style={{ flex: 1, backgroundColor: colors.surface }}>
      <ScrollView contentContainerStyle={styles.wrap} keyboardShouldPersistTaps="handled">
        <Image source={require("../../assets/images/logo.png")} style={styles.logo} contentFit="contain" />
        <Text style={styles.brand}>EVENTO</Text>
        <Text style={styles.tagline}>{t("createAccount")}</Text>

        <TextInput testID="reg-name" placeholder={t("name")} placeholderTextColor={colors.onSurfaceTertiary} value={name} onChangeText={setName} style={styles.input} />
        <TextInput testID="reg-email" placeholder={t("email")} placeholderTextColor={colors.onSurfaceTertiary} value={email} onChangeText={setEmail} keyboardType="email-address" autoCapitalize="none" autoCorrect={false} style={styles.input} />
        <TextInput testID="reg-password" placeholder={t("password")} placeholderTextColor={colors.onSurfaceTertiary} value={password} onChangeText={setPassword} secureTextEntry style={styles.input} />
        {error && <Text style={styles.err} testID="reg-error">{error}</Text>}

        <Pressable testID="reg-submit" style={[styles.btn, busy && { opacity: 0.6 }]} disabled={busy} onPress={submit}>
          <Text style={styles.btnText}>{t("register")}</Text>
        </Pressable>

        <Pressable testID="goto-login" onPress={() => router.replace("/auth/login")}>
          <Text style={styles.link}>{t("haveAccount")}</Text>
        </Pressable>
      </ScrollView>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  wrap: { flex: 1, justifyContent: "center", paddingHorizontal: spacing.xl, gap: spacing.md },
  logo: { width: 100, height: 100, alignSelf: "center", marginBottom: spacing.sm },
  brand: { ...type.display, textAlign: "center", letterSpacing: 5, fontSize: 28 },
  tagline: { ...type.small, textAlign: "center", marginBottom: spacing.xl },
  input: { backgroundColor: colors.surfaceSecondary, borderWidth: 1, borderColor: colors.border, borderRadius: radius.md, paddingHorizontal: spacing.md, paddingVertical: spacing.md, ...type.body, color: colors.onSurface },
  btn: { backgroundColor: colors.brand, paddingVertical: spacing.md, borderRadius: radius.md, alignItems: "center", marginTop: spacing.sm },
  btnText: { color: colors.onBrand, fontWeight: "700", fontSize: 15 },
  link: { textAlign: "center", color: colors.brand, marginTop: spacing.md, fontWeight: "600" },
  err: { color: colors.error, fontSize: 13, textAlign: "center" },
});
