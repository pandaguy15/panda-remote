// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Panda Technologies. Part of Panda Remote, a modified RustDesk; see PANDA-NOTICE.
// Panda Remote — branding constants and edition helpers for the Flutter UI.
//
// The edition is baked into the Rust core at build time (PANDA_EDITION) and
// exposed through the existing `mainGetHardOption` FFI as "panda-edition", so no
// bridge changes are needed. Upstream files only call into this file.
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_hbb/models/platform_model.dart';

class PandaBrand {
  PandaBrand._();

  // ---- Colours (white background, red #DD3333 accents) ---------------------
  static const Color red = Color(0xFFDD3333);
  static const Color redDark = Color(0xFFB82828);
  static const Color redSoft = Color(0x1ADD3333);
  static const Color ink = Color(0xFF1F2328);
  static const Color muted = Color(0xFF6B7280);
  static const Color line = Color(0xFFE5E7EB);
  static const Color ok = Color(0xFF16A34A);

  // ---- Text ----------------------------------------------------------------
  static const String company = 'Panda Technologies';
  static const String supportUrl = 'https://pandatechs.com/contact-us';
  static const String supportUrlLabel = 'pandatechs.com/contact-us';
  static const String logoAsset = 'assets/panda_logo.png';
  // AGPL-3.0 §5(d) "Appropriate Legal Notices" + §13 source offer.
  static const String sourceUrl = 'https://remote.pandatechs.com/source.html';
  static const String legalNotice =
      'Panda Remote is free software: you can redistribute it and/or modify it '
      'under the terms of the GNU Affero General Public License version 3. '
      'It is based on RustDesk (Copyright © Purslane Tech Pte. Ltd. and the '
      'RustDesk contributors) with modifications by Panda Technologies.\n\n'
      'This program comes with ABSOLUTELY NO WARRANTY, to the extent permitted '
      'by law. The complete corresponding source code is available at '
      'remote.pandatechs.com/source.html.';

  static String? _edition;

  /// support | service | technician | '' (stock upstream build)
  static String get edition {
    _edition ??= _readEdition();
    return _edition!;
  }

  static String _readEdition() {
    try {
      return bind.mainGetHardOption(key: 'panda-edition');
    } catch (_) {
      return '';
    }
  }

  static bool get isPanda => edition.isNotEmpty;
  static bool get isSupport => edition == 'support';
  static bool get isService => edition == 'service';
  static bool get isTechnician => edition == 'technician' || edition == 'tech';

  /// Human-facing product name (window titles, headers). The internal app name
  /// (config dir / service name) is space-free and set in src/panda.rs.
  static String get displayName {
    switch (edition) {
      case 'support':
        return 'Panda Remote Support';
      case 'service':
        return 'Panda Remote Service';
      case 'technician':
      case 'tech':
        return 'Panda Remote Technician';
      default:
        return 'Panda Remote';
    }
  }

  /// Main window title. The Support screen shows its version in the footer; the
  /// Technician and Service windows carry it in the title bar.
  static String get windowTitle =>
      isSupport ? displayName : '$displayName $version';

  /// Panda Remote release baked in at build time (PANDA_VERSION, e.g. "1.0.0").
  static String get version {
    final v = hardOption('panda-version');
    return v.isEmpty ? 'dev' : v;
  }

  static String hardOption(String key) {
    try {
      return bind.mainGetHardOption(key: key);
    } catch (_) {
      return '';
    }
  }

  /// Policy flags (service edition): consent / banner / notify, "Y" or "N".
  static bool policy(String flag, {bool fallback = true}) {
    final v = hardOption('panda-$flag');
    if (v.isEmpty) return fallback;
    return v == 'Y';
  }

  /// Logo with a graceful fallback (red rounded square + "P") so a missing
  /// asset never breaks the UI.
  static Widget logo({double size = 64}) {
    return Image.asset(
      logoAsset,
      width: size,
      height: size,
      filterQuality: FilterQuality.medium,
      errorBuilder: (_, __, ___) => Container(
        width: size,
        height: size,
        decoration: BoxDecoration(
          color: red,
          borderRadius: BorderRadius.circular(size * 0.22),
        ),
        alignment: Alignment.center,
        child: Text('P',
            style: TextStyle(
                color: Colors.white,
                fontSize: size * 0.55,
                fontWeight: FontWeight.w700)),
      ),
    );
  }

  /// Quit the whole program (attended edition: closing = end of support; the
  /// in-memory one-time password dies with the process).
  static void quit() {
    SystemNavigator.pop();
    // https://github.com/flutter/flutter/issues/66631
    exit(0);
  }

  /// Light, red-accented theme overrides applied on top of upstream's theme.
  static ThemeData themed(ThemeData base) {
    if (!isPanda) return base;
    return base.copyWith(
      colorScheme: base.colorScheme.copyWith(primary: red, secondary: red),
      primaryColor: red,
      textSelectionTheme: base.textSelectionTheme.copyWith(
          cursorColor: red, selectionColor: redSoft, selectionHandleColor: red),
    );
  }
}
