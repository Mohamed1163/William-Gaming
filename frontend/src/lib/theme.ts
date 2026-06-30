// Centralized theme tokens from /app/design_guidelines.json
import { Platform } from "react-native";

export const colors = {
  surface: "#FAF8F5",
  onSurface: "#1C1A17",
  surfaceSecondary: "#F0EBE1",
  onSurfaceSecondary: "#4A4743",
  surfaceTertiary: "#E6DFD3",
  onSurfaceTertiary: "#635E58",
  surfaceInverse: "#2B2824",
  onSurfaceInverse: "#FAF8F5",
  brand: "#A73C27",
  onBrand: "#FAF8F5",
  brandSecondary: "#C96C59",
  brandTertiary: "#EBD0CB",
  onBrandTertiary: "#661E10",
  success: "#4A6B53",
  warning: "#B58735",
  error: "#963232",
  info: "#425A6B",
  border: "#E3DCD1",
  borderStrong: "#C2B8A7",
};

export const spacing = { xs: 4, sm: 8, md: 12, lg: 16, xl: 24, xxl: 32, xxxl: 48 };
export const radius = { sm: 6, md: 12, lg: 20, pill: 999 };

export const serif = Platform.select({
  ios: "Cormorant Garamond",
  android: "serif",
  default: "Georgia",
});
export const sans = Platform.select({
  ios: "System",
  android: "sans-serif",
  default: "System",
});

export const type = {
  display: { fontFamily: serif, fontSize: 32, lineHeight: 38, color: colors.onSurface, fontWeight: "600" as const },
  h1: { fontFamily: serif, fontSize: 26, lineHeight: 32, color: colors.onSurface, fontWeight: "600" as const },
  h2: { fontFamily: serif, fontSize: 22, lineHeight: 28, color: colors.onSurface, fontWeight: "600" as const },
  body: { fontFamily: sans, fontSize: 14, lineHeight: 22, color: colors.onSurface },
  bodyLg: { fontFamily: sans, fontSize: 16, lineHeight: 24, color: colors.onSurface },
  small: { fontFamily: sans, fontSize: 12, lineHeight: 16, color: colors.onSurfaceSecondary },
  label: { fontFamily: sans, fontSize: 12, lineHeight: 16, color: colors.onSurfaceTertiary, letterSpacing: 0.6, textTransform: "uppercase" as const },
};
