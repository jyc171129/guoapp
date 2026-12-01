import 'dart:async';

import 'package:flutter/foundation.dart';

final contentTranslation = ContentTranslation();

class ContentTranslation {
  ContentTranslation({
    this._supportedOverride,
    this._cacheLimit = _defaultCacheLimit,
    this._announceDelay = const Duration(milliseconds: 120),
  });

  final active = ValueNotifier(false);
  final downloadStarted = ValueNotifier<DateTime?>(null);
  final revision = ValueNotifier(0);
  final bool? _supportedOverride;
  final int _cacheLimit;
  final Duration _announceDelay;

  static const _defaultCacheLimit = 600;

  static bool get supported => false;

  bool get _isSupported => _supportedOverride ?? supported;

  String? cached(String text) => null;

  void sync(bool enabled, {VoidCallback? onMissingModel}) {}

  Future<bool> modelReady() async => false;

  Future<bool> prepare() async => false;

  Future<String?> translate(String text) async => null;
}
