"""Parse Mach-O binaries and report the minimum OS version (LC_BUILD_VERSION / LC_VERSION_MIN_IPHONEOS).

Usage: python macho_minos.py <file-or-dir> [...]
Works on any OS (pure stdlib) so it can inspect IPA contents on Windows.
"""
import os
import struct
import sys

FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF
MH_MAGIC = 0xFEEDFACE
MH_MAGIC_64 = 0xFEEDFACF

LC_VERSION_MIN_IPHONEOS = 0x25
LC_BUILD_VERSION = 0x32

PLATFORMS = {
    1: 'macOS', 2: 'iOS', 3: 'tvOS', 4: 'watchOS', 6: 'macCatalyst',
    7: 'iOSSimulator', 8: 'tvOSSimulator', 9: 'watchOSSimulator',
    11: 'DriverKit', 12: 'visionOS', 13: 'visionOSSimulator',
}

CPU_TYPES = {
    0x0100000C: 'arm64', 0x01000007: 'x86_64', 0x0000000C: 'arm',
    0x0200000C: 'arm64e', 0x00000007: 'i386',
}

CPU_ARCH_ABI64 = 0x01000000


def cpu_name(cputype):
    """Resolve a Mach-O cpu_type_t to a readable architecture name.

    cpu_type_t keeps the ABI64 flag in the high word, so masking with
    0x00FFFFFF alone would collapse arm64 (0x0100000C) onto arm
    (0x0000000C) and every arm64 binary would be reported as "arm".
    """
    base = cputype & 0x00FFFFFF
    abi64 = bool(cputype & CPU_ARCH_ABI64)
    if base == 0x0C:  # ARM / ARM64
        return 'arm64' if abi64 else 'arm'
    if base == 0x07:  # x86 / x86_64
        return 'x86_64' if abi64 else 'i386'
    return CPU_TYPES.get(cputype, hex(cputype))


def _ver(raw):
    return '%d.%d.%d' % ((raw >> 16) & 0xFFFF, (raw >> 8) & 0xFF, raw & 0xFF)


def _parse_slice(data, base, offset):
    magic = struct.unpack_from('<I', data, offset)[0]
    if magic not in (MH_MAGIC, MH_MAGIC_64):
        return None
    is64 = magic == MH_MAGIC_64
    cputype, cpusubtype = struct.unpack_from('<II', data, offset + 4)
    filetype, ncmds, sizeofcmds, flags = struct.unpack_from('<IIII', data, offset + 16)
    header_size = 32 if is64 else 28
    cmd_offset = offset + header_size
    result = {
        'arch': cpu_name(cputype),
        'platform': None, 'minos': None, 'sdk': None,
        'filetype': filetype, 'ncmds': ncmds,
        'dylibs': [], 'rpaths': [],
    }
    for _ in range(ncmds):
        if cmd_offset + 8 > len(data):
            break
        cmd, cmdsize = struct.unpack_from('<II', data, cmd_offset)
        if cmdsize == 0:
            break
        if cmd == LC_BUILD_VERSION:
            platform, minos, sdk, ntools = struct.unpack_from('<IIII', data, cmd_offset + 8)
            result['platform'] = PLATFORMS.get(platform, str(platform))
            result['minos'] = _ver(minos)
            result['sdk'] = _ver(sdk)
        elif cmd == LC_VERSION_MIN_IPHONEOS:
            version, sdk = struct.unpack_from('<II', data, cmd_offset + 8)
            result['platform'] = 'iOS'
            result['minos'] = _ver(version)
            result['sdk'] = _ver(sdk)
        elif cmd == 0x0C:  # LC_LOAD_DYLIB
            nameoff = struct.unpack_from('<I', data, cmd_offset + 8)[0]
            start = cmd_offset + nameoff
            end = data.find(b'\x00', start)
            result['dylibs'].append(data[start:end].decode('utf-8', 'replace'))
        elif cmd == 0x8000001C:  # LC_RPATH
            nameoff = struct.unpack_from('<I', data, cmd_offset + 8)[0]
            start = cmd_offset + nameoff
            end = data.find(b'\x00', start)
            result['rpaths'].append(data[start:end].decode('utf-8', 'replace'))
        cmd_offset += cmdsize
    return result


def inspect(path):
    with open(path, 'rb') as fh:
        data = fh.read()
    if len(data) < 8:
        return None
    magic = struct.unpack('>I', data[:4])[0]
    slices = []
    if magic in (FAT_MAGIC, FAT_MAGIC_64):
        nfat = struct.unpack('>I', data[4:8])[0]
        offset = 8
        for _ in range(nfat):
            if magic == FAT_MAGIC:
                cputype, cpusubtype, slice_off, slice_size, align = struct.unpack_from('>IIIII', data, offset)
            else:
                cputype, cpusubtype, slice_off, slice_size, align, _r = struct.unpack_from('>IIQQII', data, offset)
            offset += 32 if magic == FAT_MAGIC_64 else 20
            parsed = _parse_slice(data, 0, slice_off)
            if parsed:
                parsed['offset'] = slice_off
                parsed['size'] = slice_size
                slices.append(parsed)
    else:
        parsed = _parse_slice(data, 0, 0)
        if parsed:
            slices.append(parsed)
    return slices


def is_binary(path):
    try:
        with open(path, 'rb') as fh:
            head = fh.read(4)
        if len(head) < 4:
            return False
        return head in (b'\xca\xfe\xba\xbe', b'\xbf\xba\xfe\xca',
                        b'\xce\xfa\xed\xfe', b'\xcf\xfa\xed\xfe')
    except OSError:
        return False


def main():
    targets = sys.argv[1:]
    if not targets:
        print('usage: macho_minos.py <file-or-dir> [...]')
        return 1
    files = []
    for target in targets:
        if os.path.isdir(target):
            for dirpath, _dirs, names in os.walk(target):
                for name in names:
                    full = os.path.join(dirpath, name)
                    if is_binary(full):
                        files.append(full)
        elif os.path.isfile(target) and is_binary(target):
            files.append(target)
    if not files:
        print('未找到 Mach-O 二进制')
        return 1
    print('%-70s %-9s %-9s %-9s' % ('文件', '架构', '平台', '最低版本'))
    print('-' * 100)
    bad = []
    for path in sorted(files):
        try:
            slices = inspect(path)
        except Exception as exc:
            print('%-70s 解析失败: %s' % (path[-70:], exc))
            continue
        if not slices:
            continue
        for s in slices:
            minos = s['minos'] or '?'
            flag = ''
            if s['platform'] in ('iOS', 'iOSSimulator') and s['minos']:
                try:
                    parts = [int(x) for x in s['minos'].split('.')]
                    while len(parts) < 3:
                        parts.append(0)
                    if tuple(parts) > (14, 8, 0):
                        flag = '  <== 高于 14.8'
                        bad.append((path, s))
                except ValueError:
                    pass
            print('%-70s %-9s %-9s %-9s%s' % (
                os.path.basename(path)[:70], s['arch'], s['platform'] or '?',
                minos, flag))
    print()
    if bad:
        print('=== 以下二进制要求高于 iOS 14.8，会在 dyld 阶段直接被拒绝 ===')
        for path, s in bad:
            print('  %s  (%s %s)' % (path, s['arch'], s['minos']))
        return 2
    print('=== 全部二进制最低版本均不高于 iOS 14.8 ===')
    return 0


if __name__ == '__main__':
    sys.exit(main())
