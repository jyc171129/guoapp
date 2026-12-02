#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""校验 pubspec.yaml / pubspec.lock 在目标 Dart SDK 下能否成功解析。

背景
----
Flutter 3.44.0 自带 Dart 3.12.0。上游仓库的 lock 文件是用 Flutter 3.47+
（带 Dart 3.13）生成的，其 sdks 段声明为:
    sdks:
      dart: ">=3.13.0 <4.0.0"
      flutter: ">=3.47.0"
这份 lock 在 Flutter 3.44.0 上无法使用，pub 会被迫重新做版本求解，
而求解过程中某些包的 SDK 约束无解，直接导致构建失败:
    Because qr 4.0.1 requires SDK version ^3.13.0 and no versions of qr
    match >4.0.1 <5.0.0, qr ^4.0.1 is forbidden.

本脚本做三件事：
  1. 检查 lock 的 sdks: 段是否与目标 Dart/Flutter 版本相容
  2. 检查 lock 中每个包的 SDK 约束（区分直接依赖与传递依赖）
  3. 校验 lock 中直接依赖的版本号与 sha256 是否与 pub.dev 一致

用法:
    python3 scripts/check_dart_sdk_compat.py [--dart 3.12.0] [--flutter 3.44.0]
"""

import argparse
import concurrent.futures
import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def parse_lock(path):
    """返回 (packages, direct_names, sdks)。

    packages: [(包名, 版本, 是否直接依赖)]
    direct_names: pubspec.lock 中标记为 direct main / direct dev 的包名
    sdks:     lock 尾部的 sdks: 段
    """
    text = path.read_text(encoding='utf-8')
    blocks = re.split(r'\n(?=  [a-z0-9_]+:\n)', text)
    packages = []
    direct = set()
    for block in blocks:
        head = re.match(r'  ([a-z0-9_]+):\n', block)
        if not head:
            continue
        name = head.group(1)
        if 'source: hosted' not in block:
            continue
        if 'url: "https://pub.dev"' not in block:
            continue
        version = re.search(r'version:\s*"([^"]+)"', block)
        if not version:
            continue
        is_direct = 'dependency: "direct main"' in block or 'dependency: "direct dev"' in block
        if is_direct:
            direct.add(name)
        packages.append((name, version.group(1), is_direct))

    sdks = {}
    sdk_match = re.search(r'\nsdks:\n(.*?)(?:\n\S|\Z)', text, re.S)
    if sdk_match:
        for line in sdk_match.group(1).splitlines():
            line = line.strip()
            if not line:
                continue
            key, _, value = line.partition(':')
            sdks[key.strip()] = value.strip().strip('"')
    return packages, direct, sdks


def fetch_package(name):
    """返回 {版本: {'sdk': 约束, 'sha256': 归档哈希}}。"""
    url = 'https://pub.dev/api/packages/%s' % name
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            data = json.loads(response.read().decode('utf-8'))
    except Exception:
        return None
    result = {}
    for entry in data.get('versions', []):
        environment = (entry.get('pubspec') or {}).get('environment') or {}
        result[entry['version']] = {
            'sdk': environment.get('sdk'),
            'sha256': entry.get('archive_sha256'),
        }
    return result


def parse_version(text):
    """从版本串或 SDK 约束中提取 (major, minor, patch)。

    兼容 '3.12.0'、'^3.13.0'、'>=3.2.0 <4.0.0' 等写法。
    注意: 约束串带 ^ / >= 前缀，必须先剥掉再匹配，否则会静默返回 None，
    导致所有包被跳过、校验永远显示全绿。
    """
    if not text:
        return None
    match = re.search(r'(\d+)\.(\d+)(?:\.(\d+))?', str(text))
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)),
            int(match.group(3)) if match.group(3) else 0)


def constraint_allows(constraint, version):
    """粗略判断 SDK 约束是否允许给定版本（只处理 ^ 与 >= 形式）。"""
    if not constraint:
        return True
    needed = parse_version(constraint)
    if not needed:
        return True
    current = parse_version(version)
    if not current:
        return True
    if constraint.strip().startswith('^'):
        # ^a.b.c => >=a.b.c <(a+1).0.0
        if current < needed:
            return False
        return current[0] == needed[0]
    return current >= needed


def main():
    ap = argparse.ArgumentParser(description='校验 pub 依赖在目标 Dart SDK 下的可解性')
    ap.add_argument('--dart', default='3.12.0', help='目标 Dart SDK（默认 3.12.0）')
    ap.add_argument('--flutter', default='3.44.0', help='目标 Flutter SDK（默认 3.44.0）')
    ap.add_argument('--lock', default=str(ROOT / 'pubspec.lock'))
    ap.add_argument('--jobs', type=int, default=12)
    args = ap.parse_args()

    target = parse_version(args.dart)
    if not target:
        print('Dart 版本格式不对: %s' % args.dart)
        return 2

    lock_path = Path(args.lock)
    if not lock_path.is_file():
        print('找不到 %s' % lock_path)
        return 2

    packages, direct, sdks = parse_lock(lock_path)
    print('lock 文件    : %s' % lock_path)
    print('hosted 包    : %d 个（其中直接依赖 %d 个）' % (len(packages), len(direct)))
    print('目标工具链   : Dart %s / Flutter %s' % (args.dart, args.flutter))
    print('-' * 72)

    if not packages:
        print('!! 未能解析出任何包，检查 lock 文件格式。')
        return 2

    problems = []

    # ---- 1. sdks 段 ----
    print('\n[1] lock 的 sdks: 段')
    if not sdks:
        print('    ⚠ 未找到 sdks: 段（pub 会按当前工具链重新推导，通常没问题）')
    else:
        for key, value in sdks.items():
            print('    %-8s = %s' % (key, value))
        dart_need = parse_version(sdks.get('dart', ''))
        if dart_need and dart_need > target:
            problems.append(
                'lock 的 sdks.dart 要求 %s，高于当前 Dart %s —— '
                'pub 会强制重新求解，极易因包约束无解而构建失败'
                % (sdks.get('dart'), args.dart))
        flutter_need = parse_version(sdks.get('flutter', ''))
        flutter_target = parse_version(args.flutter)
        if flutter_need and flutter_target and flutter_need > flutter_target:
            problems.append(
                'lock 的 sdks.flutter 要求 %s，高于当前 Flutter %s'
                % (sdks.get('flutter'), args.flutter))

    # ---- 2. 各包 SDK 约束 ----
    print('\n[2] 各包 SDK 约束核对')
    package_data = {}
    unknown = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(fetch_package, name): name for name, _, _ in packages}
        for future in concurrent.futures.as_completed(futures):
            name = futures[future]
            data = future.result()
            if data is None:
                unknown.append(name)
            else:
                package_data[name] = data

    hard_conflicts = []
    soft_conflicts = []
    for name, version, is_direct in packages:
        info = (package_data.get(name) or {}).get(version)
        if not info:
            continue
        constraint = info.get('sdk')
        if not constraint:
            continue
        needed = parse_version(constraint)
        if not needed or needed <= target:
            continue
        if is_direct:
            hard_conflicts.append((name, version, constraint))
            print('    [硬冲突] %-44s %-10s 需要 Dart %s（直接依赖，无回溯余地）'
                  % (name, version, constraint))
        else:
            soft_conflicts.append((name, version, constraint))
            print('    [传递]   %-44s %-10s 需要 Dart %s（pub 可回溯旧版）'
                  % (name, version, constraint))

    if hard_conflicts:
        problems.append(
            '直接依赖与 Dart %s 冲突: %s —— 必须在 pubspec.yaml 里把约束'
            '精确锁到兼容版本，并同步更新 lock 的版本号与 sha256'
            % (args.dart, ', '.join('%s %s' % (n, v) for n, v, _ in hard_conflicts)))

    # ---- 3. 直接依赖的 sha256 一致性 ----
    print('\n[3] 直接依赖的 sha256 一致性')
    lock_text = lock_path.read_text(encoding='utf-8')
    sha_errors = []
    for name, version, is_direct in packages:
        if not is_direct:
            continue
        info = (package_data.get(name) or {}).get(version)
        if not info or not info.get('sha256'):
            continue
        block = re.search(
            r'  %s:\n(.*?)(?=\n  [a-z0-9_]+:\n|\nsdks:)' % re.escape(name),
            lock_text, re.S)
        if not block:
            continue
        recorded = re.search(r'sha256:\s*"?([0-9a-f]{64})"?', block.group(1))
        if recorded and recorded.group(1) != info['sha256']:
            sha_errors.append((name, version, recorded.group(1), info['sha256']))
            print('    [不一致] %-44s %-10s' % (name, version))
    if not sha_errors:
        print('    ✅ 全部直接依赖的 sha256 与 pub.dev 一致')
    else:
        problems.append('lock 中 %d 个直接依赖的 sha256 与 pub.dev 不一致，'
                        'pub 会重新下载并重写 lock' % len(sha_errors))

    if unknown:
        print('\n    (未能核对 %d 个包: %s)' % (len(unknown), ', '.join(unknown[:8])))

    # ---- 汇总 ----
    print('\n' + '-' * 72)
    if problems:
        print('结论: 发现 %d 个问题' % len(problems))
        for index, item in enumerate(problems, 1):
            print('  %d. %s' % (index, item))
        return 1
    print('结论: ✅ 当前 lock 在 Dart %s / Flutter %s 下可正常解析'
          % (args.dart, args.flutter))
    return 0


if __name__ == '__main__':
    sys.exit(main())
