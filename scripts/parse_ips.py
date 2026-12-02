#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分析 iOS 崩溃报告 (.ips) 或设备 syslog 文本，定位「启动即闪退」根因。

用法:
    python3 parse_ips.py <文件路径>

支持两种输入，自动识别:
    1. iOS 崩溃报告 .ips  (iOS 13+ 格式: 首行 JSON header + 次行 JSON body)
    2. 设备 syslog 文本    (idevicesyslog / Apple Configurator Console 导出的纯文本)

设计原则: 只做静态解析, 不依赖任何第三方库, Windows / macOS / Linux 均可直接跑。
"""

import io
import json
import re
import sys
from pathlib import Path

# ---------------------------------------------------------------- 诊断规则表

# (规则名, 严重级别, 结论, 处置建议)
VERDICTS = {
    "DYLD_LIBRARY_NOT_LOADED": (
        "致命",
        "动态库加载失败: dyld 找不到某个 dylib/framework。",
        "该库不在 IPA 的 Frameworks/ 里, 或框架内的 @rpath 解析路径缺失。"
        "典型场景: 缺 /usr/lib/swift (系统 Swift 运行时唯一位置)、"
        "或自编译 framework 未被正确嵌入。",
    ),
    "DYLD_SYMBOL_NOT_FOUND": (
        "致命",
        "符号未找到: 链接时要求的符号在目标系统上不存在。",
        "最常见是 Swift 运行时符号 (iOS 14.8 的系统 Swift 比 Xcode 16 编出的要旧), "
        "或依赖了 iOS 15+ 才有的系统框架符号。",
    ),
    "DYLD_VERSION_MISMATCH": (
        "致命",
        "动态库版本不匹配: 二进制的最低系统版本高于设备系统版本。",
        "该 framework 是按更高的 iOS 版本编译的, iOS 14.8 上 dyld 直接拒绝加载。",
    ),
    "DYLD_OTHER": (
        "致命",
        "dyld 报告了加载期错误。",
        "查看原始 syslog 行的完整内容判断具体缺失项。",
    ),
    "EXC_BREAKPOINT_DYLD": (
        "致命",
        "SIGTRAP 断点异常, 崩溃点位于 dyld。",
        "这是 dyld 主动 abort 的典型特征 (缺库 / 缺符号 / 版本不符)。"
        "请务必同时抓取 syslog 以拿到 dyld 的具体报错行。",
    ),
    "EXC_BAD_ACCESS": (
        "严重",
        "非法内存访问 (野指针 / 越界 / 空指针解引用)。",
        "业务代码层面的内存问题, 不是加载期问题。",
    ),
    "SWIFT_RUNTIME_MISSING": (
        "致命",
        "引用了系统 Swift 运行时, 但 iOS 14.8 上不存在对应符号。",
        "iOS 14.8 的 /usr/lib/swift 比编译时 Xcode 16.2 自带的要旧。"
        "对策: 降低 Swift 语言版本 / 嵌入 Swift 标准库 (back-deployment) / 改用 Objective-C。",
    ),
    "SWIFT_FATAL": (
        "严重",
        "Swift 运行时主动 fatalError。",
        "业务逻辑层面的断言失败, 不是加载期问题。",
    ),
    "UNCAUGHT_EXCEPTION": (
        "严重",
        "未捕获的 Objective-C 异常导致终止。",
        "查看异常名称与 reason 字段。",
    ),
    "MISSING_SYMBOL_CLASS": (
        "严重",
        "缺少 Objective-C 类 (Class not found / unrecognized selector)。",
        "通常是某个 framework 没有被正确嵌入或链接。",
    ),
    "GO_RUNTIME": (
        "严重",
        "Go runtime 崩溃。",
        "DuanjuCore 静态库里的 Go 核心初始化或运行期出错。",
    ),
    "SIGNAL_OTHER": (
        "一般",
        "进程被信号终止, 但未匹配到更具体的模式。",
        "参考下方崩溃现场与镜像列表继续分析。",
    ),
}

# syslog 正则 -------------------------------------------------------------
SYSLOG_RULES = [
    ("DYLD_LIBRARY_NOT_LOADED",
     re.compile(r"dyld\[\d+\]:\s*Library not loaded:\s*(.+?)(?:\s*\((?:.*)\))?$", re.M)),
    ("DYLD_SYMBOL_NOT_FOUND",
     re.compile(r"dyld\[\d+\]:\s*Symbol not found:\s*(.+?)(?:\s*\((?:.*)\))?$", re.M)),
    ("DYLD_VERSION_MISMATCH",
     re.compile(r"dyld\[\d+\]:\s*(.+?)\s+built for iOS\s+([\d.]+)\s+but linked against", re.M)),
    ("DYLD_OTHER",
     re.compile(r"dyld\[\d+\]:\s*(?:warning:?\s*)?(Symbol\(s\) not found|"
                r"cannot load|failed to load|Library not loaded|"
                r"no such file or directory|image not found)", re.M)),
]

GENERIC_RULES = [
    ("EXC_BAD_ACCESS",
     re.compile(r"(?:EXC_BAD_ACCESS|SIGSEGV|SIGBUS)\b", re.I)),
    ("SWIFT_FATAL",
     re.compile(r"(?:Fatal error:\s*.+|Swift runtime failure|"
                r"swift_reportError|illegal instruction.*Swift)", re.I)),
    ("UNCAUGHT_EXCEPTION",
     re.compile(r"Terminating app due to uncaught exception", re.I)),
    ("MISSING_SYMBOL_CLASS",
     re.compile(r"(?:Class\s+\S+\s+not found|unrecognized selector|"
                r"NSClassFromString.*nil|missing required symbol)", re.I)),
    ("GO_RUNTIME",
     re.compile(r"(?:runtime: goroutine|runtime\.throw|panic:|"
                r"signal SIGSEGV.*go_|go:runtime)", re.I)),
]

# iOS 14.8 缺失的系统 Swift 运行时符号（节选自已知差异）
SWIFT_SYSTEM_MISSING = (
    "libswift_Concurrency", "libswift_StringProcessing", "libswift_RegexBuilder",
    "libswift_Observation", "libswift_Synchronization", "libswift_AsyncSequence",
)


def read_text(path):
    raw = Path(path).read_bytes()
    for enc in ("utf-8", "utf-16", "gbk", "latin-1"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


# ------------------------------------------------------------------ syslog

def analyze_syslog(text):
    hits = []
    for code, pattern in SYSLOG_RULES:
        for m in pattern.finditer(text):
            hits.append((code, m.group(0).strip()))
    for code, pattern in GENERIC_RULES:
        for m in pattern.finditer(text):
            hits.append((code, m.group(0).strip()[:200]))
    # Swift 运行时缺失的独立探测
    for lib in SWIFT_SYSTEM_MISSING:
        if lib in text:
            hits.append(("SWIFT_RUNTIME_MISSING",
                         "syslog 提及 %s (iOS 14.8 系统不提供该库)" % lib))
    # 进程启动被系统拒绝的信号
    for m in re.finditer(
            r"(?:SpringBoard|Watchdog|RunningBoard).{0,80}"
            r"(?:termination reason|jetsam|crash|exited|violation)", text, re.I):
        hits.append(("SIGNAL_OTHER", m.group(0).strip()[:200]))
    return hits


# --------------------------------------------------------------------- .ips

def load_ips(text):
    """兼容 iOS 13+ 的两行 JSON 与单行大 JSON 两种格式。"""
    text = text.strip()
    if not text:
        return None, None
    # 尝试整体解析
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj.get("header", {}) or {}, obj
    except ValueError:
        pass
    # 逐行尝试：第一行 header，第二行 body
    lines = [l for l in text.splitlines() if l.strip()]
    if not lines:
        return None, None
    header = {}
    body = {}
    try:
        header = json.loads(lines[0])
    except ValueError:
        header = {}
    if len(lines) > 1:
        try:
            body = json.loads(lines[1])
        except ValueError:
            body = {}
    merged = dict(header)
    merged.update({k: v for k, v in body.items() if k not in merged})
    return header, merged


def ips_hits(doc):
    hits = []
    exc = doc.get("exception") or {}
    term = doc.get("termination") or {}
    indicator = str(term.get("indicator", "") or "")
    exc_type = str(exc.get("type", "") or "")
    signal = exc.get("signal")
    namespace = str(term.get("namespace", "") or "")

    blob = json.dumps(doc, ensure_ascii=False)
    for code, pattern in GENERIC_RULES:
        if pattern.search(blob):
            hits.append((code, indicator or exc_type or code))

    # dyld abort 特征：SIGTRAP + 崩溃栈首帧在 dyld / libsystem_kernel
    if "SIGTRAP" in exc_type or signal == 5 or "Abort trap" in indicator:
        frames = collect_frames(doc)
        top = " ".join(frames[:6]).lower()
        if "dyld" in top or "dyld" in blob[:4000].lower():
            hits.append(("EXC_BREAKPOINT_DYLD",
                         "%s / %s" % (exc_type or "SIGTRAP", indicator or "-")))
        else:
            hits.append(("SIGNAL_OTHER",
                         "%s / %s" % (exc_type or "-", indicator or "-")))

    for lib in SWIFT_SYSTEM_MISSING:
        if lib in blob:
            hits.append(("SWIFT_RUNTIME_MISSING",
                         "崩溃报告引用 %s" % lib))
    return hits


def collect_frames(doc):
    """从 faultingThread / threads 里抽出可读的栈帧描述。"""
    frames = []
    ft = doc.get("faultingThread")
    threads = doc.get("threads") or []
    target = None
    if ft is not None:
        for t in threads:
            if t.get("triggered") or t.get("index") == ft or t.get("id") == ft:
                target = t
                break
    if target is None and threads:
        target = threads[0]
    if target is None:
        return frames
    for fr in target.get("frames") or []:
        img = fr.get("imageOffset", fr.get("imageIndex"))
        name = fr.get("symbol") or fr.get("symbolLocation") or ""
        frames.append("%s(+0x%s)" % (name, img) if img is not None else str(name))
    return frames


def list_images(doc):
    out = []
    for img in doc.get("usedImages") or []:
        out.append((img.get("name", "?"), img.get("path", ""),
                    img.get("uuid", "")[:8]))
    return out


# ------------------------------------------------------------------- 输出

def emit(hits, extra=None):
    hits = [h for h in hits if h[0] in VERDICTS]
    # 去重保序
    seen, ordered = set(), []
    for code, detail in hits:
        key = (code, detail)
        if key not in seen:
            seen.add(key)
            ordered.append((code, detail))
    ordered.sort(key=lambda x: 0 if x[0].startswith(("DYLD", "EXC_BREAKPOINT")) else 1)

    print("=" * 72)
    print("iOS 真机闪退诊断结论")
    print("=" * 72)
    if not ordered:
        print("\n未匹配到已知模式。")
        print("这通常说明:")
        print("  · 崩溃不是加载期问题（dyld 没有报错）")
        print("  · 或者日志不是完整的 syslog / .ips 被截断了")
        print("\n建议: 改用实时 syslog 抓取（见 docs/ios148-device-diagnostics.md），")
        print("      在手机上手动点击启动 App，同步观察 dyld 报错行。")
    for code, detail in ordered:
        sev, concl, action = VERDICTS[code]
        print("\n[%s] %s" % (sev, code))
        print("  证据: %s" % detail)
        print("  结论: %s" % concl)
        print("  处置: %s" % action)
    if extra:
        print("\n" + "-" * 72)
        print(extra)
    print()


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    path = sys.argv[1]
    if not Path(path).exists():
        print("文件不存在: %s" % path)
        return 2
    text = read_text(path)

    header, doc = load_ips(text)
    is_ips = bool(doc) and ("exception" in doc or "termination" in doc
                             or "usedImages" in doc or "procName" in doc)

    if is_ips:
        print("文件类型: iOS 崩溃报告 (.ips)")
        print("App    : %s" % (doc.get("app_name") or doc.get("procName") or "?"))
        print("Bundle : %s" % (doc.get("bundleID") or "?"))
        print("系统   : %s" % (doc.get("os_version") or "?"))
        print("时间   : %s" % (doc.get("timestamp") or "?"))
        print()
        hits = ips_hits(doc)
        frames = collect_frames(doc)
        extra = []
        if frames:
            extra.append("崩溃现场栈帧（触发线程）:")
            extra.extend("  %2d. %s" % (i, f) for i, f in enumerate(frames[:15]))
        imgs = list_images(doc)
        third = [(n, p, u) for n, p, u in imgs
                 if "/Frameworks/" in p or "/System/Library/PrivateFrameworks/" not in p]
        if third:
            extra.append("\n进程中加载到的第三方镜像:")
            extra.extend("  - %-46s %s" % (n, u) for n, p, u in third[:40])
        emit(hits, "\n".join(extra) if extra else None)
    else:
        print("文件类型: syslog 纯文本")
        size = len(text.splitlines())
        print("行数    : %d" % size)
        print()
        hits = analyze_syslog(text)
        # 把命中的原始行打印出来，方便直接看到上下文
        extra = ["命中相关的原始日志行:"]
        for line in text.splitlines():
            low = line.lower()
            if ("dyld" in low or "crash" in low or "sigtrap" in low
                    or "exception" in low or "fatal error" in low
                    or "libswift" in low or "not loaded" in low
                    or "not found" in low):
                extra.append("  " + line.strip()[:300])
        emit(hits, "\n".join(extra[:120]) if len(extra) > 1 else None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
