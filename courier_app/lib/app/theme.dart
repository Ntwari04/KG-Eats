import 'package:flutter/material.dart';

/// Kigali Eats design tokens (docs/design-system.md). The web's tokens live in app/web/static/style.css :root;
/// these are the same values for the native courier app. Do not change the palette or the font.
abstract final class KeColors {
  static const indigo = Color(0xFF5145E5); // buttons, links, the current tab, the focus ring
  static const indigoSoft = Color(0xFFEEEDFC);
  static const lime = Color(0xFFC6F36B); // highlights and online status, always with ink on it
  static const cloud = Color(0xFFF8F8FC); // backgrounds
  static const ink = Color(0xFF191927); // dark surfaces and text
  static const white = Color(0xFFFFFFFF);
  static const muted = Color(0xFF77778A);
  static const mutedInk = Color(0xFF5E5E70); // small text on white
  static const border = Color(0xFFE8E8F0);
  static const success = Color(0xFF16A36A);
  static const successInk = Color(0xFF0E7A4F);
  static const warningInk = Color(0xFF8A5A00);
  static const warningSoft = Color(0xFFFEF4E1);
  static const error = Color(0xFFE05252);
  static const errorInk = Color(0xFFB23A3A);
}

abstract final class KeSpace {
  static const xs = 4.0, sm = 8.0, md = 12.0, lg = 16.0, xl = 24.0, xxl = 32.0;
}

abstract final class KeRadius {
  static const sm = 10.0, md = 12.0, card = 16.0, pill = 999.0;
}

const _font = 'PlusJakartaSans';

ThemeData keTheme() {
  final scheme = ColorScheme.fromSeed(
    seedColor: KeColors.indigo,
    primary: KeColors.indigo,
    onPrimary: KeColors.white,
    secondary: KeColors.lime,
    onSecondary: KeColors.ink,
    surface: KeColors.white,
    onSurface: KeColors.ink,
    error: KeColors.error,
  );
  const text = TextTheme(
    headlineSmall: TextStyle(fontSize: 24, fontWeight: FontWeight.w700, height: 1.25, color: KeColors.ink),
    titleLarge: TextStyle(fontSize: 22, fontWeight: FontWeight.w700, height: 1.3, color: KeColors.ink),
    titleMedium: TextStyle(fontSize: 16, fontWeight: FontWeight.w600, height: 1.35, color: KeColors.ink),
    bodyLarge: TextStyle(fontSize: 16, fontWeight: FontWeight.w400, height: 1.5, color: KeColors.ink),
    bodyMedium: TextStyle(fontSize: 14, fontWeight: FontWeight.w400, height: 1.5, color: KeColors.ink),
    bodySmall: TextStyle(fontSize: 12, fontWeight: FontWeight.w500, height: 1.45, color: KeColors.mutedInk),
    labelLarge: TextStyle(fontSize: 15, fontWeight: FontWeight.w600),
  );
  final buttonShape = RoundedRectangleBorder(borderRadius: BorderRadius.circular(KeRadius.md));
  return ThemeData(
    useMaterial3: true,
    fontFamily: _font,
    colorScheme: scheme,
    scaffoldBackgroundColor: KeColors.cloud,
    textTheme: text,
    appBarTheme: const AppBarTheme(
      backgroundColor: KeColors.cloud,
      foregroundColor: KeColors.ink,
      elevation: 0,
      scrolledUnderElevation: 0,
      titleTextStyle: TextStyle(fontFamily: _font, fontSize: 18, fontWeight: FontWeight.w700, color: KeColors.ink),
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(
        minimumSize: const Size.fromHeight(48), // at least 44 px on touch screens
        backgroundColor: KeColors.indigo,
        foregroundColor: KeColors.white,
        disabledBackgroundColor: KeColors.indigo.withValues(alpha: .45),
        disabledForegroundColor: KeColors.white,
        shape: buttonShape,
        textStyle: const TextStyle(fontFamily: _font, fontSize: 15, fontWeight: FontWeight.w600),
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        minimumSize: const Size.fromHeight(48),
        foregroundColor: KeColors.indigo,
        side: const BorderSide(color: KeColors.border),
        backgroundColor: KeColors.white,
        shape: buttonShape,
        textStyle: const TextStyle(fontFamily: _font, fontSize: 15, fontWeight: FontWeight.w600),
      ),
    ),
    textButtonTheme: TextButtonThemeData(
      style: TextButton.styleFrom(minimumSize: const Size(48, 48), foregroundColor: KeColors.indigo),
    ),
    inputDecorationTheme: InputDecorationTheme(
      filled: true,
      fillColor: KeColors.white,
      contentPadding: const EdgeInsets.symmetric(horizontal: KeSpace.lg, vertical: 14),
      border: OutlineInputBorder(
          borderRadius: BorderRadius.circular(KeRadius.sm), borderSide: const BorderSide(color: KeColors.border)),
      enabledBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(KeRadius.sm), borderSide: const BorderSide(color: KeColors.border)),
      focusedBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(KeRadius.sm),
          borderSide: const BorderSide(color: KeColors.indigo, width: 2)),
      errorBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(KeRadius.sm), borderSide: const BorderSide(color: KeColors.error)),
      labelStyle: const TextStyle(color: KeColors.mutedInk),
      hintStyle: const TextStyle(color: KeColors.muted),
    ),
    cardTheme: CardThemeData(
      color: KeColors.white,
      elevation: 0,
      margin: EdgeInsets.zero,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(KeRadius.card),
        side: const BorderSide(color: KeColors.border),
      ),
    ),
    snackBarTheme: const SnackBarThemeData(
      behavior: SnackBarBehavior.floating,
      backgroundColor: KeColors.ink,
      contentTextStyle: TextStyle(fontFamily: _font, color: KeColors.white, fontSize: 14),
    ),
  );
}
