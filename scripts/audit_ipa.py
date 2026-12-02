"""Full binary audit of an iOS IPA / .app bundle.

Checks, for every Mach-O inside the bundle:
  1. LC_BUILD_VERSION / LC_VERSION_MIN_IPHONEOS minimum OS version (must be <= 14.8)
  2. Architectures present (must include arm64 for device)
  3. Every @rpath / @executable_path dependency resolves to a file that exists
  4. The main executable's LC_LOAD_DYLIB list is complete

Run on the build machine (needs macOS tools) or on any OS with --pure
(pure-python Mach-O parsing, no otool/vtool required).

Usage:
  python scripts/audit_ipa.py <file.ipa> [more.ipa ...]
  python scripts/audit_ipa.py --app <path/to/Runner.app>
"""
import argparse
import os
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from macho_minos import inspect, is_binary  # noqa: E402
from macho_symbols import undefined_symbols  # noqa: E402
from ios148_compat import embedded_library_names, missing_system_library  # noqa: E402
from ios_class_availability import (  # noqa: E402
    format_class_reference_problems,
    unavailable_class_references,
)

MAX_IOS = (14, 8, 0)


def ver_tuple(text):
    if not text:
        return None
    try:
        parts = [int(x) for x in text.split('.')]
    except ValueError:
        return None
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def collect_from_dir(directory):
    """Return list of (relpath, abs_path) for Mach-O files under directory."""
    found = []
    for dirpath, _dirs, names in os.walk(directory):
        for name in names:
            full = os.path.join(dirpath, name)
            if is_binary(full):
                found.append((os.path.relpath(full, directory), full))
    return found


def collect_from_ipa(ipa):
    """Extract IPA into temp dir and return (root_dir, [(relpath, abs_path)])."""
    import tempfile
    temp = tempfile.mkdtemp(prefix='ipa_audit_')
    with zipfile.ZipFile(ipa) as archive:
        archive.extractall(temp)
    app = None
    for dirpath, dirs, _names in os.walk(temp):
        for d in dirs:
            if d.endswith('.app'):
                app = os.path.join(dirpath, d)
    if app is None:
        raise SystemExit('IPA 内未找到 .app bundle: ' + ipa)
    return temp, app, collect_from_dir(app)


def resolve_dependency(dep, app_dir, binary_dir):
    """Return (resolved_path or None, reason)."""
    if dep.startswith('@rpath/'):
        rest = dep[len('@rpath/'):]
        candidates = []
        for base in (app_dir + '/Frameworks', binary_dir):
            candidates.append(os.path.normpath(os.path.join(base, rest)))
        for c in candidates:
            if os.path.exists(c):
                return c, ''
        # rpath entries declared by the binary
        if os.path.isfile(binary_dir):
            try:
                slices = inspect(binary_dir) or []
            except OSError:
                slices = []
            for s in slices:
                for rpath in s.get('rpaths', []):
                    base = rpath.replace('@executable_path', app_dir)
                    base = base.replace('@loader_path', binary_dir)
                    c = os.path.normpath(os.path.join(base, rest))
                    if os.path.exists(c):
                        return c, ''
        return None, '@rpath 无法解析'
    if dep.startswith('@executable_path/'):
        c = os.path.normpath(os.path.join(app_dir, dep[len('@executable_path/'):]))
        return (c, '') if os.path.exists(c) else (None, '@executable_path 无法解析')
    if dep.startswith('@loader_path/'):
        c = os.path.normpath(os.path.join(binary_dir, dep[len('@loader_path/'):]))
        return (c, '') if os.path.exists(c) else (None, '@loader_path 无法解析')
    if dep.startswith('/usr/lib/') or dep.startswith('/System/'):
        return dep, ''
    if dep.startswith('/'):
        return (dep, '') if os.path.exists(dep) else (None, '绝对路径不存在')
    return None, '未知依赖形式'


def lower_minos(binary_path, target='14.8'):
    """Rewrite LC_BUILD_VERSION / LC_VERSION_MIN_IPHONEOS with vtool.

    dyld refuses to load a binary whose minimum OS version exceeds the running
    system ("building for iOS 15.0, but linking against ..."). vtool can rewrite
    the load command so the binary claims an older minimum.

    Returns (ok, message).
    """
    if not shutil.which('vtool'):
        return False, 'vtool 不可用'
    result = subprocess.run(
        ['vtool', '-set-build-version', 'ios', target, '-replace',
         '-output', binary_path + '.patched', binary_path],
        capture_output=True, text=True)
    if result.returncode != 0:
        return False, (result.stderr or result.stdout).strip()[:200]
    os.replace(binary_path + '.patched', binary_path)
    return True, '已降级到 iOS ' + target


def audit(app_dir, entries, fix=False):
    problems = []
    print('=' * 78)
    print('IPA 二进制体检  (目标最高版本 iOS 14.8)')
    print('=' * 78)

    # ---- 1. main executable ----
    main = os.path.join(app_dir, 'Runner')
    if not os.path.isfile(main):
        problems.append('缺少主可执行文件 Runner')
    else:
        slices = inspect(main) or []
        arches = [s['arch'] for s in slices]
        print('主可执行文件 Runner: 架构=%s' % (','.join(arches) or '?'))
        if 'arm64' not in arches:
            problems.append('主可执行文件缺少 arm64 架构: %s' % arches)
        for s in slices:
            if s['platform'] in ('iOS', 'iOSSimulator') and s['minos']:
                v = ver_tuple(s['minos'])
                if v and v > MAX_IOS:
                    problems.append('Runner 要求 iOS %s（高于 14.8）' % s['minos'])

    # ---- 2. frameworks present ----
    frameworks_dir = os.path.join(app_dir, 'Frameworks')
    embedded = []
    loose_dylibs = []
    if os.path.isdir(frameworks_dir):
        for name in sorted(os.listdir(frameworks_dir)):
            if name.endswith('.framework'):
                embedded.append(name)
            elif name.endswith('.dylib'):
                loose_dylibs.append(name)
    print('\n内嵌 framework (%d):' % len(embedded))
    for name in embedded:
        print('  - %s' % name)
    if loose_dylibs:
        print('\n内嵌独立 dylib (%d):' % len(loose_dylibs))
        for name in loose_dylibs:
            print('  - %s' % name)
    required = ['App.framework', 'Flutter.framework', 'Mpv.framework']
    for name in required:
        if name not in embedded:
            problems.append('缺少必需的 framework: %s' % name)
    if len(embedded) < 3:
        problems.append('内嵌 framework 数量异常少（%d），很可能是打包遗漏' % len(embedded))

    # ---- 2b. iOS 14.8 系统库兼容性（最常见的秒退原因）----
    embedded_names = embedded_library_names(app_dir)
    missing_libs = {}
    private_frameworks = set()
    swift_deps = set()
    rpath_map = {}
    for rel, full in entries:
        try:
            slices = inspect(full) or []
        except OSError:
            continue
        for s in slices:
            for dep in s.get('dylibs', []):
                if dep.startswith('/usr/lib/') or dep.startswith('/System/'):
                    gone, note = missing_system_library(dep, embedded_names)
                    if gone:
                        missing_libs.setdefault(dep, set()).add(rel)
                    if '/PrivateFrameworks/' in dep:
                        private_frameworks.add(dep)
                if 'libswift' in dep:
                    swift_deps.add(dep)
            if s.get('rpaths'):
                rpath_map.setdefault(rel, set()).update(s['rpaths'])
    if missing_libs:
        print('\n!! 以下系统库在 iOS 14.8 上不存在，dyld 会在加载阶段直接终止进程:')
        for dep, users in sorted(missing_libs.items()):
            print('  [X] %s  (%s)' % (dep, '; '.join(sorted(users))))
            print('      原因: %s' % 'iOS 14.8 系统不含该库')
            problems.append('依赖 iOS 14.8 不存在的系统库: %s（被 %s 引用）'
                            % (dep, ', '.join(sorted(users))))
    else:
        print('\n系统库兼容性: 未发现 iOS 14.8 缺失的系统库')
    if private_frameworks:
        print('\n（提示）引用了系统私有框架，确认目标系统存在即可: %s'
              % ', '.join(sorted(private_frameworks)))
    if swift_deps:
        print('\nSwift 运行时依赖: %s' % ', '.join(sorted(swift_deps)))
        no_swift_path = [rel for rel, paths in rpath_map.items()
                         if '/usr/lib/swift' not in paths and 'libswift' in ' '.join(paths)]
        if no_swift_path:
            print('  [X] 以下二进制的运行路径缺少 /usr/lib/swift: %s'
                  % ', '.join(sorted(no_swift_path)))
            problems.append('二进制运行路径缺少 /usr/lib/swift: %s'
                            % ', '.join(sorted(no_swift_path)))
        else:
            print('  运行路径已包含 /usr/lib/swift，OK')

    # ---- 2c. ObjC 类的强引用检查（iOS 15+ 新类的最隐蔽秒退原因）----
    # Swift 的 @available / #available 只保护运行时执行路径，不会让链接期
    # 变成弱引用。只要引用了 iOS 15 新类的代码被编译进二进制，那个类的强
    # 符号引用就会写进符号表；iOS 14.8 上 dyld 找不到就直接终止进程。
    print('\n检查 ObjC 类的强引用（iOS 15+ 新类会导致加载即崩）:')
    strong_classes = {}
    class_users = {}
    for rel, full in entries:
        try:
            symbols, weak_flags = undefined_symbols(full)
        except (OSError, struct.error):
            continue
        for sym in symbols:
            # Mach-O 符号表里的 ObjC 类引用形如 _OBJC_CLASS_$_AVAudioSession
            # （前导下划线是 C 符号的命名空间前缀）。
            if not sym.startswith('_OBJC_CLASS_$_'):
                continue
            cls = sym[len('_OBJC_CLASS_$_'):]
            if not weak_flags.get(sym):
                strong_classes[cls] = True
                class_users.setdefault(cls, set()).add(rel)
    class_problems = unavailable_class_references(
        target='14.8', strong_classes=strong_classes)
    if class_problems:
        print(format_class_reference_problems(class_problems))
        for name, _min_ver, _note in class_problems:
            users = ', '.join(sorted(class_users.get(name, [])))
            problems.append('强引用 iOS 14.8 不存在的类: %s（被 %s 引用）'
                            % (name, users))
    else:
        print('  OK：未发现对 iOS 14.8 不存在类的强引用')
    # 把实际出现过的强引用类打出来，方便人工核对
    if strong_classes:
        interesting = sorted(
            c for c in strong_classes
            if c.startswith(('AV', 'UI', 'PH', 'UT', 'Swift', 'Observation')))
        if interesting:
            print('  （参考）强引用的系统类: %s' % ', '.join(interesting[:40]))

    # ---- 3. per-binary minos + dependency resolution ----
    print('\n逐个二进制检查:')
    print('  %-46s %-8s %-9s %s' % ('文件', '架构', '最低版本', '依赖'))
    print('  ' + '-' * 74)
    fixed = []
    for rel, full in entries:
        slices = inspect(full) or []
        if not slices:
            continue
        for s in slices:
            minos = s['minos'] or '?'
            flag = ''
            if s['platform'] in ('iOS', 'iOSSimulator') and s['minos']:
                v = ver_tuple(s['minos'])
                if v and v > MAX_IOS:
                    flag = '  <== 超过 14.8!'
                    if fix:
                        ok, message = lower_minos(full)
                        if ok:
                            flag = '  -> 已自动降级为 14.8'
                            fixed.append(rel)
                            minos = '14.8'
                        else:
                            flag = '  -> 降级失败: %s' % message
                            problems.append('%s (%s) 要求 iOS %s，高于 14.8（vtool 降级失败：%s）'
                                            % (rel, s['arch'], s['minos'], message))
                    else:
                        problems.append('%s (%s) 要求 iOS %s，高于 14.8' % (rel, s['arch'], s['minos']))
            deps = [d for d in s['dylibs'] if d.startswith('@')]
            unresolved = []
            for d in deps:
                resolved, reason = resolve_dependency(d, app_dir, os.path.dirname(full))
                if resolved is None:
                    unresolved.append('%s (%s)' % (d, reason))
                    problems.append('%s 依赖无法解析: %s' % (rel, d))
            dep_txt = 'ok' if deps and not unresolved else ('无' if not deps else '缺失!')
            print('  %-46s %-8s %-9s %s%s' % (
                rel[-46:], s['arch'], minos, dep_txt, flag))
            rpaths = s.get('rpaths') or []
            if rpaths:
                print('  %-46s   rpath: %s' % ('', ', '.join(rpaths)))
    if fixed:
        print('\n已自动降级 %d 个二进制:' % len(fixed))
        for name in fixed:
            print('  - %s' % name)

    # ---- 4. Info.plist ----
    plist = os.path.join(app_dir, 'Info.plist')
    if os.path.isfile(plist):
        text = Path(plist).read_text(encoding='utf-8', errors='replace')
        import re
        m = re.search(r'<key>MinimumOSVersion</key>\s*<string>([^<]+)</string>', text)
        if m:
            v = ver_tuple(m.group(1))
            print('\nInfo.plist MinimumOSVersion = %s' % m.group(1))
            if v and v > MAX_IOS:
                problems.append('Info.plist MinimumOSVersion %s 高于 14.8' % m.group(1))
        else:
            print('\nInfo.plist 未声明 MinimumOSVersion')
        # 设备族 / 架构能力：TrollStore 不校验，但缺失时部分系统会拒绝启动
        for key, label in (('UIDeviceFamily', '设备族'),
                           ('UIRequiredDeviceCapabilities', '所需设备能力')):
            found = re.search(r'<key>%s</key>\s*(<array>.*?</array>)' % key, text, re.S)
            if found:
                items = re.findall(r'<(string|integer)>([^<]+)</\1>', found.group(1))
                print('  %s: %s' % (label, ', '.join(v for _t, v in items)))
            else:
                print('  [X] %s 缺失（%s）' % (label, key))
                problems.append('Info.plist 缺少 %s（%s）' % (label, key))

    print('\n' + '=' * 78)
    if problems:
        print('发现 %d 个问题:' % len(problems))
        for p in problems:
            print('  [!] %s' % p)
        print('=' * 78)
        return 1
    print('体检通过：所有二进制最低版本 <= iOS 14.8，依赖均可解析')
    print('=' * 78)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', nargs='+')
    parser.add_argument('--app', action='store_true', help='输入是 .app 目录而非 ipa')
    parser.add_argument('--fix', action='store_true',
                        help='把高于 14.8 的最低版本自动降级（需要 macOS 的 vtool）')
    options = parser.parse_args()
    rc = 0
    for path in options.paths:
        print('\n>>> 检查: %s' % path)
        if options.app or os.path.isdir(path):
            app_dir = path
            entries = collect_from_dir(app_dir)
        else:
            _temp, app_dir, entries = collect_from_ipa(path)
        rc |= audit(app_dir, entries, fix=options.fix)
    return rc


if __name__ == '__main__':
    sys.exit(main())
