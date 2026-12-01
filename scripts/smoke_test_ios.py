"""Smoke-test the built iOS app in a simulator and capture any crash log.

The simulator runs a recent iOS runtime, so this proves the app's startup path
(Go core init, plugin registration, engine bootstrap) is sound. It cannot
reproduce an iOS 14.8-specific dyld rejection, but it reliably catches the
"crashes on launch" class of bugs: missing symbols, bad plugin registration,
Go runtime init failures.

Usage: python scripts/smoke_test_ios.py [--simulator "iPhone 11"]
"""

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(args, **kwargs):
    result = subprocess.run(args, capture_output=True, text=True, **kwargs)
    return result


def simulator_list():
    result = run(['xcrun', 'simctl', 'list', 'devices', 'available', '--json'])
    if result.returncode != 0:
        return []
    import json
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return []
    devices = []
    for runtime, entries in data.get('devices', {}).items():
        if 'iOS' not in runtime:
            continue
        for entry in entries:
            if entry.get('isAvailable'):
                devices.append((runtime, entry['name'], entry['udid']))
    return devices


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--simulator', default='iPhone 11')
    parser.add_argument('--app', default=str(ROOT / 'build' / 'ios' / 'iphonesimulator' / 'Runner.app'))
    parser.add_argument('--timeout', type=int, default=180)
    options = parser.parse_args()

    devices = simulator_list()
    if not devices:
        print('没有可用的 iOS 模拟器，跳过冒烟测试')
        return 0

    chosen = None
    for runtime, name, udid in devices:
        if name == options.simulator:
            chosen = (runtime, name, udid)
            break
    if chosen is None:
        runtime, name, udid = devices[-1]
        chosen = (runtime, name, udid)
        print('未找到 %s，改用 %s (%s)' % (options.simulator, name, runtime))
    runtime, name, udid = chosen
    print('模拟器: %s  runtime: %s  udid: %s' % (name, runtime, udid))

    app_path = Path(options.app)
    if not app_path.is_dir():
        print('未找到模拟器 App 包：%s' % app_path)
        print('（先执行 flutter build ios --simulator --debug）')
        return 0

    bundle_id = 'com.guoapp.app'
    info = app_path / 'Info.plist'
    if info.is_file():
        with info.open('rb') as handle:
            bundle_id = plistlib.load(handle).get('CFBundleIdentifier', bundle_id)
    print('Bundle ID: %s' % bundle_id)

    run(['xcrun', 'simctl', 'boot', udid])
    time.sleep(5)
    run(['xcrun', 'simctl', 'bootstatus', udid, '-b'])

    crash_dir = Path.home() / 'Library' / 'Logs' / 'DiagnosticReports'
    before = set(crash_dir.glob('*.ips')) if crash_dir.is_dir() else set()

    print('安装应用...')
    install = run(['xcrun', 'simctl', 'install', udid, str(app_path)])
    if install.returncode != 0:
        print('安装失败: %s' % install.stderr.strip()[:500])
        return 1

    print('启动应用...')
    launch = run(['xcrun', 'simctl', 'launch', '--console-pty', udid, bundle_id],
                 timeout=options.timeout)
    time.sleep(8)

    # 应用是否还活着 = 没闪退
    running = run(['xcrun', 'simctl', 'spawn', udid, 'launchctl', 'list'])
    alive = bundle_id in running.stdout
    print('\n应用进程仍在运行: %s' % ('是' if alive else '否（可能已崩溃）'))

    after = set(crash_dir.glob('*.ips')) if crash_dir.is_dir() else set()
    new_crashes = sorted(after - before)
    if new_crashes:
        print('\n发现新的崩溃报告:')
        for path in new_crashes:
            print('  ' + str(path))
            try:
                text = path.read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            # ips 第一行是 JSON 元数据，其余是 payload
            print(text[:4000])
        return 1

    print('\n未产生崩溃报告。')
    if not alive:
        print('但进程已退出，请检查上面的 console 输出。')
        if launch.stdout:
            print('--- launch stdout ---')
            print(launch.stdout[-3000:])
        if launch.stderr:
            print('--- launch stderr ---')
            print(launch.stderr[-3000:])
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
