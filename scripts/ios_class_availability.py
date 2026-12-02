"""iOS 各版本新增的 Objective-C 类清单（用于 dyld 加载期符号检查）。

背景
----
Swift 的 `@available` / `#available` **只保护运行时执行路径，不会让链接期
变成弱引用**。只要一段引用了 iOS 15 新类的代码被编译进二进制，那个类的
强符号引用（`OBJC_CLASS_$_Xxx`）就会写进 framework 的符号表。

iOS 14.8 上如果 dyld 在加载阶段找不到这个类，会直接终止进程 —— 表现就是
「TrollStore 装得上，点开秒退，界面都来不及显示」。

实测案例
--------
上游可用 IPA（部署目标 iOS 15.1）的 media_kit_video.framework 里：

    _OBJC_CLASS_$_AVPictureInPictureControllerContentSource   [强引用]

这个类是 iOS 15.0 才引入的。上游目标 15.1 所以没事，但我们把部署目标压到
14.8 之后，同样的强引用就会导致启动即崩。

用法
----
把本文件里的清单喂给 macho_symbols.undefined_symbols()，比对「强引用的
ObjC 类」与「目标系统不提供的类」，命中即报问题。
"""

# 类名 -> 最低 iOS 版本（该版本起系统才提供这个类）
IOS_CLASS_MIN_VERSION = {
    # --- iOS 15.0 ---
    'AVPictureInPictureControllerContentSource': '15.0',
    'AVPictureInPictureController': '9.0',
    'UISheetPresentationController': '15.0',
    'UISheetPresentationControllerDetent': '15.0',
    'UIWindowSceneActivationRequestOptions': '13.0',
    'UISceneActivationConditions': '13.0',
    'UIApplicationSupportsMultipleScenes': '13.0',
    'UIKeyWindow': '15.0',
    'UIHostingConfiguration': '16.0',
    'UIContentUnavailableConfiguration': '17.0',
    'UIDocumentPickerViewController(forOpeningContentTypes:)': '14.0',
    'UIFontMetrics': '16.0',
    'UIPasteboard': '10.0',
    'UITraitOverrides': '16.0',
    'UIMenuSystem': '14.0',
    'UIEditMenuInteraction': '16.0',
    'UIAccessibilityTextAttribute': '13.0',
    'UIAccessibilityCustomAction': '13.0',
    # --- iOS 16.0 ---
    'Charts': '16.0',
    'Observation': '17.0',
    'RegexBuilder': '16.0',
    'Synchronization': '18.0',
    'SwiftData': '17.0',
    'CoreTransferable': '17.0',
    'AppIntents': '16.0',
    # --- 跨版本（确认存在于 iOS 14.8 的，列在这里做「已核对」对照）---
    'PHPickerViewController': '14.0',
    'PHPickerConfiguration': '14.0',
    'PHPickerFilter': '14.0',
    'UTType': '14.0',
    'UIWindowScene': '13.0',
    'UIScene': '13.0',
}


def parse_version(text):
    parts = []
    for chunk in str(text).split('.'):
        try:
            parts.append(int(chunk))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def unavailable_class_references(target='14.8', strong_classes=None):
    """找出目标系统不提供的、且被**强引用**的 ObjC 类。

    strong_classes —— {类名: True} 形式的字典，表示扫描二进制时实际发现的
                      强引用类。**传 None 表示不启用过滤**（只按清单判断）；
                      传空字典表示「扫描过但一个都没有」，此时结果应为空。

    返回 [(类名, 最低版本, 说明), ...]
    """
    target_v = parse_version(target)
    problems = []
    for name, min_ver in sorted(IOS_CLASS_MIN_VERSION.items()):
        # 注意：不能用 `if strong_classes and ...` —— 空字典是 falsy，
        # 那样会跳过过滤条件，把清单里所有类都报出来（假阳性）。
        if strong_classes is not None and not strong_classes.get(name):
            continue
        if parse_version(min_ver) > target_v:
            problems.append((name, min_ver,
                            'iOS %s 起才提供该类，%s 上不存在' % (min_ver, target)))
    return problems


def format_class_reference_problems(problems):
    if not problems:
        return ''
    lines = []
    for name, min_ver, note in problems:
        lines.append('  [X] %s  (iOS %s 起才提供)' % (name, min_ver))
        lines.append('      %s' % note)
        lines.append('      强引用会在 dyld 加载阶段导致进程被直接终止 —— '
                     '表现就是「装得上、点开秒退」')
    return '\n'.join(lines)
