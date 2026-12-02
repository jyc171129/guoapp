#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""iOS 14.8 真机闪退一键取证工具（Windows / macOS / Linux 通用）。

设计原则:
  · 只调用现成的开源 CLI（pymobiledevice3 或 libimobiledevice），不自己实现 USB 协议
  · 本脚本自身零第三方依赖，只用 Python 标准库
  · 不做任何安装动作，只检测环境并给出安装指引

用法:
    python3 scripts/ios148_crash_hunt.py doctor        # 检查环境与设备连接
    python3 scripts/ios148_crash_hunt.py pull [目录]     # 拉取手机里的崩溃报告并解析
    python3 scripts/ios148_crash_hunt.py watch [秒数]    # 实时抓 syslog（推荐，抓 dyld 报错）
    python3 scripts/ios148_crash_hunt.py parse <文件>    # 解析已有的 .ips 或日志文件
    python3 scripts/ios148_crash_hunt.py <文件>           # parse 的简写

进程名 / Bundle ID 提示:
    可执行文件名   Runner
    Bundle ID      com.guoapp.app
    显示名         小果影视
    -> 手机「分析数据」里的崩溃文件名形如 Runner-2026-12-02-093012.ips
"""

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from parse_ips import (  # noqa: E402
    VERDICTS, analyze_syslog, collect_frames, emit, ips_hits, list_images,
    load_ips, read_text,
)

EXECUTABLE_NAME = 'Runner'
BUNDLE_ID = 'com.guoapp.app'
DISPLAY_NAME = '小果影视'

HERE = Path(__file__).resolve().parent
DEFAULT_OUT = HERE.parent / 'device-logs'

# syslog 里与本 App 相关的关键词（用于实时过滤，保留上下文）
INTEREST = (
    'dyld', 'runner', 'guoapp', 'com.guoapp.app', 'DuanjuCore',
    'libswift', 'mpv', 'media_kit', 'ffmpeg', 'TrollStore',
)


# ------------------------------------------------------------------ 环境探测

def _run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           errors='replace')
        return p.returncode, (p.stdout or '') + (p.stderr or '')
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, str(exc)


def find_pymobiledevice3():
    """返回可执行命令数组，找不到返回 None。"""
    exe = shutil.which('pymobiledevice3')
    if exe:
        return [exe]
    code, out = _run([sys.executable, '-m', 'pymobiledevice3', '--help'], timeout=40)
    if code == 0:
        return [sys.executable, '-m', 'pymobiledevice3']
    return None


def find_libimobiledevice():
    """返回 (syslog_cmd, crash_cmd, id_cmd)，全找不到返回 (None, None, None)。"""
    slog = shutil.which('idevicesyslog')
    crash = shutil.which('idevicecrashreport')
    ident = shutil.which('idevice_id')
    if not (slog or crash or ident):
        return None, None, None
    return slog, crash, ident


def has_apple_service():
    """Windows: 检查 Apple 的 usbmuxd 服务是否在跑。

    实现方式：纯 socket 探测本机 27015 端口（Apple Mobile Device
    Service 监听的端口）。不调用任何外部命令，因此在受限环境下
    也能正常工作。

    返回 True / False / None(非 Windows 或无法判定)
    """
    if os.name != 'nt':
        return None
    import socket
    for host in ('127.0.0.1',):
        try:
            with socket.create_connection((host, 27015), timeout=2):
                return True
        except OSError:
            continue
    return False


def list_devices():
    """返回 [(udid, 描述)]，尽力而为。"""
    devices = []
    pmd = find_pymobiledevice3()
    if pmd:
        code, out = _run(pmd + ['usbmux', 'list'], timeout=40)
        if code == 0:
            for line in out.splitlines():
                line = line.strip()
                if line.startswith('{'):          # JSON 行
                    devices.append((line[:120], 'pymobiledevice3'))
                elif line and not line.startswith('['):
                    devices.append((line[:120], 'pymobiledevice3'))
            if devices:
                return devices
    _, _, ident = find_libimobiledevice()
    if ident:
        code, out = _run([ident, '-l'])
        if code == 0:
            for udid in out.split():
                devices.append((udid, 'libimobiledevice'))
    return devices


# -------------------------------------------------------------------- doctor

def cmd_doctor(args):
    print('=' * 68)
    print('环境体检 —— iOS 14.8 真机闪退取证')
    print('=' * 68)

    print('\n[1] Python')
    print('    版本 %s  (%s)' % (sys.version.split()[0], sys.executable))

    print('\n[2] pymobiledevice3  (推荐，纯 Python，pip 装即用)')
    pmd = find_pymobiledevice3()
    print('    %s' % ('已就绪 -> ' + ' '.join(pmd) if pmd
                      else '未安装  ->  pip install pymobiledevice3'))

    print('\n[3] libimobiledevice  (预编译 exe，免编译)')
    slog, crash, ident = find_libimobiledevice()
    if slog or crash or ident:
        print('    idevicesyslog     : %s' % (slog or '-'))
        print('    idevicecrashreport: %s' % (crash or '-'))
        print('    idevice_id        : %s' % (ident or '-'))
    else:
        print('    未安装  ->  下载 Windows 预编译包:')
        print('      https://github.com/jrjr/libimobiledevice-windows/releases')
        print('      （解压后把目录加进 PATH 即可，无需编译）')

    print('\n[4] Apple 设备驱动 (Windows 必需)')
    svc = has_apple_service()
    if svc is None:
        print('    非 Windows 平台，跳过')
    elif svc:
        print('    Apple Mobile Device Service: 运行中')
    else:
        print('    Apple Mobile Device Service: 未运行')
        print('    -> 装 iTunes (Microsoft Store 版) 或 Apple Devices 即可带上该服务')
        print('    -> 装好后手机需弹出「信任此电脑」并点信任')

    print('\n[5] 已连接设备')
    devices = list_devices()
    if devices:
        for udid, src in devices:
            print('    - %s  [%s]' % (udid, src))
    else:
        print('    未检测到设备')
        print('    -> 用数据线连电脑，手机解锁并在弹窗点「信任」')
        print('    -> iOS 14.8 若提示「无法信任」，需在  设置>通用>还原>重置位置与隐私 后重试')

    print('\n[6] 本工具')
    print('    崩溃报告解析器: %s' % (HERE / 'parse_ips.py'))
    print('    目标进程: %s  (Bundle ID %s, 显示名 %s)'
          % (EXECUTABLE_NAME, BUNDLE_ID, DISPLAY_NAME))
    print('\n下一步建议：')
    print('  · 先试零安装方案：手机 设置 > 隐私与安全性 > 分析与改进 > 分析数据')
    print('    找 %s-*.ips，点开后右上角分享，传回电脑后跑：' % EXECUTABLE_NAME)
    print('      python3 scripts/ios148_crash_hunt.py parse <文件.ips>')
    print('  · 要抓 dyld 实时报错（决定性证据）：')
    print('      python3 scripts/ios148_crash_hunt.py watch 60')
    print('    然后在手机上手动点击启动 App。')
    print()
    return 0


# ---------------------------------------------------------------------- pull

def cmd_pull(args):
    out_dir = Path(args.directory) if args.directory else DEFAULT_OUT
    out_dir.mkdir(parents=True, exist_ok=True)

    pmd = find_pymobiledevice3()
    _, crash, _ = find_libimobiledevice()

    ok = False
    if pmd:
        print('使用 pymobiledevice3 拉取崩溃报告 ...')
        code, msg = _run(pmd + ['crash', 'pull', str(out_dir)], timeout=180)
        if code == 0:
            ok = True
        else:
            print('  失败: %s' % msg.strip()[:400])
    if not ok and crash:
        print('使用 idevicecrashreport 拉取崩溃报告 ...')
        code, msg = _run([crash, str(out_dir)], timeout=180)
        if code == 0:
            ok = True
        else:
            print('  失败: %s' % msg.strip()[:400])

    if not ok:
        print('\n无法拉取。可改用零安装方案：从手机「分析数据」导出 .ips 后用 parse 子命令。')
        return 1

    ips_files = sorted(out_dir.rglob('*.ips'))
    print('\n共取到 %d 个崩溃报告' % len(ips_files))
    mine = [f for f in ips_files
            if EXECUTABLE_NAME.lower() in f.name.lower()
            or 'guoapp' in f.name.lower()]
    print('其中疑似本 App 的: %d 个' % len(mine))

    if not ips_files:
        print('（手机里没有崩溃报告 —— 这本身也是信息：'
              '若 App 是「装上打不开」且系统没记崩溃，'
              '更可能是签名/entitlement 被系统拒绝，而非代码崩溃。）')
        return 0

    target = mine or ips_files
    print('\n' + '=' * 68)
    for f in target[:5]:
        analyze_file(f)
    print('=' * 68)
    print('全部文件保留在: %s' % out_dir)
    return 0


# --------------------------------------------------------------------- watch

def cmd_watch(args):
    seconds = args.seconds
    pmd = find_pymobiledevice3()
    _, slog, _ = find_libimobiledevice()

    if pmd:
        cmd = pmd + ['syslog', 'live']
        src = 'pymobiledevice3 syslog live'
    elif slog:
        cmd = [slog]
        src = 'idevicesyslog'
    else:
        print('没有可用的日志抓取工具。')
        print('装其一即可：')
        print('  pip install pymobiledevice3')
        print('  或下载 Windows 预编译包:')
        print('    https://github.com/jrjr/libimobiledevice-windows/releases')
        return 1

    stamp = time.strftime('%Y%m%d-%H%M%S')
    log_path = Path(args.out) if args.out else (DEFAULT_OUT / ('syslog-%s.txt' % stamp))
    log_path.parent.mkdir(parents=True, exist_ok=True)

    print('=' * 68)
    print('实时抓取设备日志: %s' % src)
    print('时长: %d 秒   输出: %s' % (seconds, log_path))
    print('-' * 68)
    print('现在请在手机上手动点击启动 App（保持手机解锁、数据线连接）。')
    print('抓取中，Ctrl+C 可提前结束。')
    print('=' * 68)

    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT,
                                universal_newlines=True, errors='replace',
                                bufsize=1)
    except OSError as exc:
        print('启动失败: %s' % exc)
        return 1

    deadline = time.time() + seconds
    captured = []
    try:
        with log_path.open('w', encoding='utf-8') as fh:
            while time.time() < deadline:
                if proc.poll() is not None:
                    break
                line = proc.stdout.readline()
                if not line:
                    time.sleep(0.05)
                    continue
                fh.write(line)
                fh.flush()
                low = line.lower()
                if any(k in low for k in INTEREST):
                    captured.append(line.rstrip())
                    # 实时高亮决定性证据
                    if ('dyld' in low and ('not loaded' in low or 'not found' in low
                                           or 'built for' in low)):
                        print('\033[31m>>> %s\033[0m' % line.rstrip()[:400])
                    elif 'dyld' in low or 'libswift' in low:
                        print('    %s' % line.rstrip()[:300])
    except KeyboardInterrupt:
        print('\n用户中断，停止抓取。')
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    print('\n抓取结束，共 %d 行，命中相关 %d 行' % (
        sum(1 for _ in log_path.open('r', encoding='utf-8', errors='replace')), len(captured)))
    print('\n' + '=' * 68)
    analyze_file(log_path)
    print('=' * 68)
    return 0


# --------------------------------------------------------------------- parse

def analyze_file(path):
    path = Path(path)
    if not path.exists():
        print('文件不存在: %s' % path)
        return
    text = read_text(path)
    header, doc = load_ips(text)
    is_ips = bool(doc) and ('exception' in doc or 'termination' in doc
                             or 'usedImages' in doc or 'procName' in doc)
    if is_ips:
        print('\n>>> %s  [崩溃报告]' % path.name)
        print('    App  : %s' % (doc.get('app_name') or doc.get('procName') or '?'))
        print('    系统 : %s' % (doc.get('os_version') or '?'))
        print('    时间 : %s' % (doc.get('timestamp') or '?'))
        hits = ips_hits(doc)
        extra = []
        frames = collect_frames(doc)
        if frames:
            extra.append('崩溃现场栈帧（触发线程）:')
            extra.extend('  %2d. %s' % (i, f) for i, f in enumerate(frames[:15]))
        imgs = list_images(doc)
        third = [(n, u) for n, p, u in imgs if '/Frameworks/' in p]
        if third:
            extra.append('\n进程中加载到的内嵌框架:')
            extra.extend('  - %-46s %s' % (n, u) for n, u in third[:40])
        emit(hits, '\n'.join(extra) if extra else None)
    else:
        print('\n>>> %s  [日志文本]' % path.name)
        hits = analyze_syslog(text)
        extra = ['命中的原始日志行:']
        for line in text.splitlines():
            low = line.lower()
            if ('dyld' in low or 'libswift' in low or 'not loaded' in low
                    or 'not found' in low or 'fatal error' in low
                    or 'exception' in low or 'crash' in low):
                extra.append('  ' + line.strip()[:300])
        emit(hits, '\n'.join(extra[:120]) if len(extra) > 1 else None)


def cmd_parse(args):
    for f in args.files:
        analyze_file(f)
    return 0


# ---------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(
        description='iOS 14.8 真机闪退取证工具',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__)
    ap.add_argument('command', nargs='?',
                    help='doctor | pull | watch | parse | <文件路径>')
    ap.add_argument('rest', nargs='*', help='子命令参数 / 文件路径')
    ap.add_argument('--directory', help='pull: 崩溃报告输出目录')
    ap.add_argument('--out', help='watch: syslog 输出文件')
    ap.add_argument('--seconds', type=int, default=90, help='watch: 抓取时长（秒）')
    args = ap.parse_args()

    if not args.command:
        ap.print_help()
        return 2

    cmd = args.command
    if cmd == 'doctor':
        return cmd_doctor(args)
    if cmd == 'pull':
        return cmd_pull(args)
    if cmd == 'watch':
        return cmd_watch(args)
    if cmd == 'parse':
        if not args.rest:
            print('parse 需要文件路径')
            return 2
        return cmd_parse(argparse.Namespace(files=args.rest))
    # 简写：直接给文件路径
    analyze_file(cmd)
    for f in args.rest:
        analyze_file(f)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('\n已取消')
        sys.exit(130)
