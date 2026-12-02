"""提取 Mach-O 的 undefined 符号表（纯标准库，无需 macOS 工具）。

用途
----
排查「iOS 14.8 装得上但点开秒退」时，`dyld: Symbol not found` 这一类
崩溃的**唯一决定性证据**就是 undefined 符号表：

  * 二进制里引用了某个 Swift 运行时符号
  * 而目标系统（iOS 14.8）的 Swift 运行时不提供它
  => dyld 在加载阶段直接终止进程，界面根本来不及显示

为什么不能只看 LC_LOAD_DYLIB
----------------------------
`LC_LOAD_DYLIB` 只告诉你「这个二进制需要哪个动态库」。而
`libswiftCore.dylib` 在 iOS 12.2 ~ 14.8 上一直存在，但**它导出的符号
集合是随系统版本增长的**：用 Xcode 16 编译出来的代码会引用 Swift 5.10
才有的新符号，iOS 14.8 自带的 Swift 5.3 运行时没有 → 加载即崩。

这类问题靠「逐个二进制看最低系统版本」是查不出来的，因为二进制本身的
LC_BUILD_VERSION 完全合规。

Swift 符号的命名规则
---------------------
Swift mangling 形如 `$s`（符号）+ 模块名 + 段信息，例如：

    $s10MediaKit3PluginC7textureAAyyF          模块 MediaKit
    $ss5Int32Vg_toSpysxx                      标准库
    $sSa9decodeJSONySS_SitF                  协议见证表

模块名长度是**变长编码**的（数字位用 0x80..0x9F 编码），因此下面用
「从 $s 开始，解析出模块名前缀」的方式做近似归类，用于快速判断
「这个符号来自我们的业务代码，还是来自 Swift 标准库」。
"""

import struct
import sys

LC_SYMTAB = 0x2
LC_DYSYMTAB = 0xB
LC_SEGMENT_64 = 0x19
LC_SEGMENT = 0x1

MH_MAGIC_64 = 0xFEEDFACF
MH_MAGIC_32 = 0xFEEDFACE
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF

N_STAB = 0xE0
N_TYPE = 0x0E
N_EXT = 0x01

N_UNDF = 0x0
N_ABS = 0x2
N_SECT = 0xE

N_WEAK_REF = 0x0040
N_WEAK_DEF = 0x0080


def _read_u32(data, offset):
    return struct.unpack_from('<I', data, offset)[0]


def _read_u64(data, offset):
    return struct.unpack_from('<Q', data, offset)[0]


def _parse_slice(data, offset, is_64):
    """解析单个 Mach-O slice，返回 undefined 符号列表与 dylib 名。"""
    if is_64:
        ncmds = _read_u32(data, offset + 16)
        sizeofcmds = _read_u32(data, offset + 20)
        header_size = 32
    else:
        ncmds = _read_u32(data, offset + 12)
        sizeofcmds = _read_u32(data, offset + 16)
        header_size = 28

    cmd_offset = offset + header_size
    symtab = None
    dysymtab = None
    segments = []

    for _ in range(ncmds):
        if cmd_offset + 8 > len(data):
            break
        cmd, cmdsize = struct.unpack_from('<II', data, cmd_offset)
        if cmdsize == 0:
            break
        if cmd == LC_SYMTAB:
            symoff, nsyms, stroff, strsize = struct.unpack_from('<IIII', data, cmd_offset + 8)
            symtab = (symoff, nsyms, stroff, strsize)
        elif cmd == LC_DYSYMTAB:
            fields = struct.unpack_from('<IIIIIIIIIIIIII', data, cmd_offset + 8)
            # ilocalsym, nlocalsym, iextdefsym, nextdefsym, iundefsym, nundefsym
            dysymtab = fields
        elif cmd in (LC_SEGMENT_64, LC_SEGMENT):
            segname = data[cmd_offset + 8:cmd_offset + 24].rstrip(b'\x00').decode('utf-8', 'replace')
            if segname == '__TEXT':
                if cmd == LC_SEGMENT_64:
                    text_off = _read_u64(data, cmd_offset + 40)
                    text_size = _read_u64(data, cmd_offset + 48)
                else:
                    text_off = _read_u32(data, cmd_offset + 40)
                    text_size = _read_u32(data, cmd_offset + 44)
                segments.append((text_off, text_size))
        cmd_offset += cmdsize

    undefined = []
    if symtab is None:
        return undefined, segments

    symoff, nsyms, stroff, strsize = symtab

    # 优先用 dysymtab 给出 undefined 符号的范围；没有就退化为扫描全部外部符号
    undef_range = None
    if dysymtab is not None:
        iundefsym = dysymtab[4]
        nundefsym = dysymtab[5]
        if nundefsym:
            undef_range = (iundefsym, nundefsym)

    for i in range(nsyms):
        entry_off = offset + symoff + i * (16 if is_64 else 12)
        if entry_off + (16 if is_64 else 12) > len(data):
            break
        if is_64:
            n_strx, n_type, _n_sect, n_desc, n_value = struct.unpack_from(
                '<IBBHQ', data, entry_off)
        else:
            n_strx, n_type, _n_sect, n_desc, n_value = struct.unpack_from(
                '<IBBhI', data, entry_off)

        if (n_type & N_STAB) or (n_type & N_TYPE) != N_UNDF:
            continue
        if not (n_type & N_EXT):
            # 本地 undefined（通常是编译器生成的临时符号）不参与 dyld 解析
            continue
        if undef_range is not None:
            if not (undef_range[0] <= i < undef_range[0] + undef_range[1]):
                continue

        name_off = offset + stroff + n_strx
        if name_off >= len(data):
            continue
        end = data.find(b'\x00', name_off)
        if end < 0:
            end = len(data)
        name = data[name_off:end].decode('utf-8', 'replace')
        if name:
            undefined.append((name, bool(n_desc & N_WEAK_REF)))

    return undefined, segments


def undefined_symbols(path):
    """Return (undefined_symbols, weak_flags) for a Mach-O file (fat or thin).

    weak_flags maps symbol name -> True when the reference is a weak import
    (N_WEAK_REF).  A strong reference to a symbol the target system does not
    export makes dyld terminate the process at load time — that is exactly the
    "installs fine, crashes on launch" symptom.
    """
    with open(path, 'rb') as fh:
        data = fh.read()
    if len(data) < 8:
        return [], []

    magic = struct.unpack('>I', data[:4])[0]
    slices = []
    if magic in (FAT_MAGIC, FAT_MAGIC_64):
        nfat = _read_u32(data, 4)
        for i in range(nfat):
            entry = 8 + i * 20
            if entry + 20 > len(data):
                break
            cputype, _cpusub, offset, _size, _align = struct.unpack_from(
                '<IIIII', data, entry)
            slices.append((offset, magic == FAT_MAGIC_64))
    else:
        slices.append((0, magic == MH_MAGIC_64))

    all_undef = []
    dylibs = []
    for off, is_64 in slices:
        if off + 8 > len(data):
            continue
        sub_magic = struct.unpack_from('<I', data, off)[0]
        if sub_magic not in (MH_MAGIC_64, MH_MAGIC_32):
            continue
        undef, _segments = _parse_slice(data, off, sub_magic == MH_MAGIC_64)
        all_undef.extend(undef)
    seen = {}
    for name, weak in all_undef:
        seen.setdefault(name, weak)
    return sorted(seen.keys()), {k: v for k, v in seen.items()}


def is_swift_symbol(sym):
    """Mach-O 的 C 符号名会把 Swift mangling 前面加一个下划线。

    Swift mangling 以 $s（静态/全局）或 $S（可替换）开头，
    在 Mach-O 符号表里表现为 _$s... / _$S...。
    """
    body = sym[1:] if sym.startswith('_') else sym
    return body.startswith('$s') or body.startswith('$S')


def swift_modules(symbols):
    """把 Swift 符号按「模块」粗分类。

    Swift mangling 的模块名是长度前缀编码，这里用一个近似算法：
    从 $s 之后开始，逐段读「长度前缀 + 标识符」，取第一段作为模块名。
    识别不出来就归到 '(unknown)'。
    """
    modules = {}
    for sym in symbols:
        if not is_swift_symbol(sym):
            modules.setdefault('(non-swift)', []).append(sym)
            continue
        body = sym[1:] if sym.startswith('_') else sym
        name = body[2:] if body[1] in 'sS' else body
        # 跳过前缀修饰（$s 是 static 之类）
        idx = 0
        length = 0
        module = None
        while idx < len(name):
            ch = name[idx]
            if ch.isdigit():
                length = length * 10 + int(ch)
                idx += 1
                continue
            if 0x80 <= ord(ch) <= 0x9F:
                # 变长编码的长度增量
                length = length * 10 + (ord(ch) - 0x80)
                idx += 1
                continue
            # 读到标识符
            ident = []
            while idx < len(name) and (name[idx].isalnum() or name[idx] == '_'):
                ident.append(name[idx])
                idx += 1
            token = ''.join(ident)
            if length and token:
                module = token
                break
            if token and not module:
                # 可能是协议/类型前缀，继续
                pass
            length = 0
            if len(module or '') == 0 and idx >= len(name):
                break
        modules.setdefault(module or '(unknown)', []).append(sym)
    return modules


def main():
    if len(sys.argv) < 2:
        print('用法: macho_symbols.py <Mach-O 文件> [...]', file=sys.stderr)
        return 2
    for path in sys.argv[1:]:
        symbols, weak = undefined_symbols(path)
        print('=' * 74)
        print('文件: %s' % path)
        print('undefined 符号数: %d' % len(symbols))
        strong = [s for s in symbols if not weak.get(s)]
        print('  强引用: %d   弱引用: %d' % (len(strong), len(symbols) - len(strong)))
        swift = [s for s in symbols if is_swift_symbol(s)]
        other = [s for s in symbols if s not in swift]
        print('  其中 Swift 符号: %d' % len(swift))
        if swift:
            mods = swift_modules(swift)
            print('  Swift 模块分布:')
            for mod, syms in sorted(mods.items(), key=lambda kv: -len(kv[1]))[:15]:
                print('    %-34s %d' % (mod, len(syms)))
        if other:
            print('  非 Swift 符号（前 30）:')
            for s in other[:30]:
                print('    %s%s' % (s, '  [弱]' if weak.get(s) else ''))
        print()
    return 0


if __name__ == '__main__':
    sys.exit(main())
