import 'dart:async';

import 'package:flutter/foundation.dart';

final contentTranslation = ContentTranslation();

final _chinese = RegExp(r'[\u4e00-\u9fff]');

/// 站源内容翻译。
///
/// iOS 14.8 适配说明：`google_mlkit_translation` 0.15.1 的 pod 要求 iOS 15.5，
/// 无法在 iOS 14.8 上编译，因此这里移除了设备端翻译（ML Kit）实现。
/// 对外接口、缓存结构与状态通知全部保持不变，应用层无需改动；
/// `supported` 为 false 时界面会自动关闭翻译入口，不影响其它功能。
///
/// 注入点 `_checkModel` / `_downloadModel` / `_translateText` / `_closeTranslator`
/// 仍然保留，后续接入其它翻译来源（例如自建接口）时可直接复用。
class ContentTranslation {
  ContentTranslation({
    this._supportedOverride,
    this._cacheLimit = _defaultCacheLimit,
    this._announceDelay = const Duration(milliseconds: 120),
    this._checkModel,
    this._downloadModel,
    this._translateText,
    this._closeTranslator,
  });

  final active = ValueNotifier(false);
  final downloadStarted = ValueNotifier<DateTime?>(null);
  final revision = ValueNotifier(0);
  final _cache = <String, String?>{};
  final _pending = <String, Future<String?>>{};
  final bool? _supportedOverride;
  final int _cacheLimit;
  final Duration _announceDelay;
  final Future<bool> Function()? _checkModel;
  final Future<bool> Function()? _downloadModel;
  final Future<String> Function(String source)? _translateText;
  final Future<void> Function()? _closeTranslator;
  Timer? _announcement;
  Future<bool>? _download;
  bool _desired = false;
  int _activation = 0;

  static const _defaultCacheLimit = 600;
  static const _downloadLimit = Duration(minutes: 10);

  /// 设备端翻译依赖 ML Kit（最低 iOS 15.5），当前构建不可用。
  static bool get supported => false;

  bool get _isSupported => _supportedOverride ?? supported;

  Future<bool>? get ongoingDownload => _download;

  String? _readCache(String source) {
    final hit = _cache.remove(source);
    _cache[source] = hit;
    return hit;
  }

  void _writeCache(String source, String? value) {
    _cache.remove(source);
    _cache[source] = value;
    if (_cache.length > _cacheLimit) _cache.remove(_cache.keys.first);
  }

  String? cached(String text) {
    final source = text.trim();
    if (!_cache.containsKey(source)) return null;
    return _readCache(source);
  }

  void _announce() => _announcement ??= Timer(_announceDelay, () {
    _announcement = null;
    revision.value++;
  });

  String? lookup(String text) {
    final source = text.trim();
    if (_cache.containsKey(source)) return _readCache(source);
    unawaited(translate(source));
    return null;
  }

  void sync(bool enabled, {VoidCallback? onMissingModel}) {
    if (enabled == _desired) return;
    _desired = enabled;
    final token = ++_activation;
    if (!enabled) {
      _announcement?.cancel();
      _announcement = null;
      active.value = false;
      _cache.removeWhere((_, value) => value == null);
      _closeWhenIdle();
      return;
    }
    unawaited(
      modelReady().then((ready) {
        if (!_desired || token != _activation) return;
        if (ready) {
          active.value = true;
        } else {
          _desired = false;
          onMissingModel?.call();
        }
      }),
    );
  }

  void _closeWhenIdle() {
    final close = _closeTranslator;
    if (close == null) return;
    final inFlight = List<Future<String?>>.of(_pending.values);
    if (inFlight.isEmpty) {
      unawaited(close().catchError((_) {}));
      return;
    }
    unawaited(
      Future.wait(inFlight).whenComplete(() {
        unawaited(close().catchError((_) {}));
      }),
    );
  }

  Future<bool> modelReady() async {
    if (!_isSupported) return false;
    try {
      if (_checkModel != null) return await _checkModel();
      return false;
    } catch (_) {
      return false;
    }
  }

  Future<bool> prepare() => _download ??= _fetch().whenComplete(() {
    _download = null;
  });

  Future<bool> _fetch() async {
    if (!_isSupported) return false;
    downloadStarted.value = DateTime.now();
    try {
      if (await modelReady()) return true;
      final download = _downloadModel;
      if (download == null) return false;
      return await download().timeout(_downloadLimit);
    } catch (_) {
      return false;
    } finally {
      downloadStarted.value = null;
    }
  }

  Future<String?> translate(String text) {
    final source = text.trim();
    if (!active.value || !_chinese.hasMatch(source)) {
      return Future.value(null);
    }
    if (_cache.containsKey(source)) return Future.value(_readCache(source));
    return _pending[source] ??= _run(source).whenComplete(() {
      _pending.remove(source);
    });
  }

  Future<String?> _run(String source) async {
    try {
      final translateText = _translateText;
      if (translateText == null) {
        _writeCache(source, null);
        return null;
      }
      final raw = await translateText(source);
      final result = raw.trim();
      if (!active.value) return null;
      if (result.isEmpty || result == source) {
        _writeCache(source, null);
        return null;
      }
      _writeCache(source, result);
      _announce();
      return result;
    } catch (_) {
      if (active.value) _writeCache(source, null);
      return null;
    }
  }
}
