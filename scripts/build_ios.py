import argparse
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from app_build import app, prepare_bundled_modules

root = Path(__file__).resolve().parents[1]


def run(arguments, **kwargs):
    result = subprocess.run(arguments, cwd=kwargs.pop('cwd', root),
                            capture_output=True, text=True, **kwargs)
    if result.returncode != 0:
        print(f'命令失败: {" ".join(arguments)}')
        combined = (result.stdout or '') + '\n' + (result.stderr or '')
        # Flutter 的签名诊断会掩盖真正的编译错误，这里把 error/fatal 行单独挑出来
        markers = ('error:', 'fatal error', 'not supported', 'unsupported',
                   'failed to', 'cannot be', 'unable to', 'is not defined',
                   'exception')
        noise = ('-ferror-limit', 'diagnostics-show-note', 'serialize-diagnostic-file',
                 '-Werror', 'error-limit=', 'RegisterExecutionPolicyException')
        hits = [line for line in combined.splitlines()
                if any(m in line.lower() for m in markers)
                and not any(n in line for n in noise)]
        if hits:
            print(f'--- 关键错误行 ({len(hits)}) ---')
            for line in hits[-60:]:
                print(f'  {line.strip()[:400]}')
            print('--- 关键错误行结束 ---')
        if result.stdout:
            print('stdout 最后 80 行:')
            for line in result.stdout.strip().split('\n')[-80:]:
                print(f'  {line}')
        if result.stderr:
            print('stderr 最后 80 行:')
            for line in result.stderr.strip().split('\n')[-80:]:
                print(f'  {line}')
        raise SystemExit(result.returncode)


def validate_unsigned_application(application):
    executable = application / 'Runner'
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise SystemExit('iOS 包缺少可执行的 Runner。')
    run(['xcrun', 'lipo', str(executable), '-verify_arch', 'arm64'])
    if (application / 'embedded.mobileprovision').exists():
        raise SystemExit('未签名 iOS 包不应包含 provisioning profile。')
    signature = subprocess.run(['codesign', '-d', str(application)],
                               capture_output=True, text=True)
    if signature.returncode == 0 or 'not signed at all' not in signature.stderr:
        raise SystemExit('Runner.app 未通过无签名检查：' + signature.stderr)


def validate_package(package, prefix):
    with zipfile.ZipFile(package) as archive:
        for name in [prefix + '/Runner', prefix + '/Info.plist']:
            if name not in archive.namelist() or archive.getinfo(name).file_size == 0:
                raise SystemExit('iOS 压缩包缺少必要文件：' + name)
        mpv_path = prefix + '/Frameworks/Mpv.framework/Mpv'
        if mpv_path not in archive.namelist() or b'guoapp-ios-pixelbuffer' not in archive.read(mpv_path):
            raise SystemExit('iOS 压缩包缺少 VideoToolbox 原始帧后端。')
        corrupt = archive.testzip()
        if corrupt:
            raise SystemExit('iOS 压缩包损坏：' + corrupt)


def write_app_config():
    display = app.display_name
    config = root / 'ios' / 'Flutter' / 'AppVariant.xcconfig'
    config.write_text(f'PRODUCT_BUNDLE_IDENTIFIER = {app.bundle_identifier}\n'
                      f'APP_DISPLAY_NAME = {display}\n', encoding='utf-8')


def build_core(simulator=False, bundles=()):
    if platform.system() != 'Darwin':
        raise SystemExit('iOS 构建需要 macOS 和完整 Xcode。')
    prepare_bundled_modules(bundles)
    go = shutil.which('go')
    if not go:
        raise SystemExit('请安装 Go 1.24.1 或更新版本。')
    environment = os.environ.copy()
    environment.setdefault('GOPROXY', 'https://goproxy.cn,direct')
    environment.setdefault('GOSUMDB', 'sum.golang.org')
    environment['CGO_ENABLED'] = '1'
    environment['GOTOOLCHAIN'] = os.environ.get('GOTOOLCHAIN', 'local')
    slices = [('iphoneos', 'arm64', 'arm64-apple-ios14.8')]
    if simulator:
        slices.extend([
            ('iphonesimulator', 'arm64', 'arm64-apple-ios14.8-simulator'),
            ('iphonesimulator', 'amd64', 'x86_64-apple-ios14.8-simulator'),
        ])
    libraries = []
    for sdk, architecture, triple in slices:
        sdk_path = subprocess.check_output(['xcrun', '--sdk', sdk, '--show-sdk-path'], text=True).strip()
        compiler = subprocess.check_output(['xcrun', '--sdk', sdk, '--find', 'clang'], text=True).strip()
        directory = root / 'native' / 'build' / 'ios' / f'{sdk}-{architecture}'
        headers = directory / 'Headers'
        headers.mkdir(parents=True, exist_ok=True)
        output = directory / 'libDuanjuCore.a'
        flags = shlex.join(['-isysroot', sdk_path, '-target', triple])
        build_env = environment | {
            'GOOS': 'ios', 'GOARCH': architecture, 'CC': compiler,
            'CGO_CFLAGS': flags, 'CGO_LDFLAGS': flags,
        }
        run([go, 'build', '-trimpath', '-buildmode=c-archive', *app.go_arguments,
             '-o', str(output), './bridge'], cwd=root / 'native', env=build_env)
        shutil.copy2(output.with_suffix('.h'), headers / 'DuanjuCore.h')
        libraries.append((sdk, output, headers))
    arguments = ['xcodebuild', '-create-xcframework']
    device = libraries[0]
    arguments.extend(['-library', str(device[1]), '-headers', str(device[2])])
    if simulator:
        universal = root / 'native' / 'build' / 'ios' / 'simulator-universal'
        universal.mkdir(parents=True, exist_ok=True)
        archive = universal / 'libDuanjuCore.a'
        run(['xcrun', 'lipo', '-create', str(libraries[1][1]), str(libraries[2][1]), '-output', str(archive)])
        arguments.extend(['-library', str(archive), '-headers', str(libraries[1][2])])
    framework = root / 'ios' / 'DuanjuCore' / 'DuanjuCore.xcframework'
    if framework.exists():
        shutil.rmtree(framework)
    run(arguments + ['-output', str(framework)])


def build_with_xcodebuild(application):
    """绕开 Flutter 的 Development Team 前置检查，直接无签名构建 Runner.app。

    `flutter build ios --no-codesign` 在部分 Xcode 版本上仍会因未设置
    DEVELOPMENT_TEAM 而在准备阶段中止，失败信息却只给出签名提示，
    掩盖真实原因。这里直接驱动 xcodebuild 并彻底关闭签名。
    """
    print('=' * 72)
    print('flutter build ios 失败，回退到 xcodebuild（完全禁用代码签名）')
    print('=' * 72)
    ios = root / 'ios'
    # 复用 Flutter 已生成的 DerivedData，只重做链接与签名阶段
    derived = root / 'build' / 'ios'
    run(['xcodebuild',
         '-workspace', str(ios / 'Runner.xcworkspace'),
         '-scheme', 'Runner',
         '-configuration', 'Release',
         '-destination', 'generic/platform=iOS',
         '-derivedDataPath', str(derived),
         'CODE_SIGNING_ALLOWED=NO',
         'CODE_SIGNING_REQUIRED=NO',
         'CODE_SIGN_IDENTITY=',
         'CODE_SIGN_STYLE=Manual',
         'DEVELOPMENT_TEAM=',
         'PROVISIONING_PROFILE_SPECIFIER=',
         'build'], cwd=ios)
    built = derived / 'Build' / 'Products' / 'Release-iphoneos' / 'Runner.app'
    if not built.is_dir():
        raise SystemExit('xcodebuild 未生成 Runner.app：' + str(built))
    application.parent.mkdir(parents=True, exist_ok=True)
    if application.exists():
        shutil.rmtree(application)
    shutil.copytree(built, application, symlinks=True)
    print('xcodebuild 回退构建成功：' + str(application))


def main():
    parser = argparse.ArgumentParser(description='构建 iOS 核心和应用')
    parser.add_argument('--core-only', action='store_true')
    parser.add_argument('--simulator', action='store_true', help='额外生成模拟器核心；不启动模拟器')
    parser.add_argument('--export-options', type=Path, help='使用自己的 Xcode 签名配置导出 IPA')
    parser.add_argument('--bundle', action='append', default=[], help='内置模块目录，可多次指定；也可用逗号分隔写在环境变量 BUNDLED_MODULES 里')
    options = parser.parse_args()
    write_app_config()
    build_core(options.simulator, options.bundle)
    if options.core_only:
        return
    flutter = shutil.which('flutter')
    if not flutter or not shutil.which('pod'):
        raise SystemExit('请安装 Flutter 和 CocoaPods。')
    # pub get 失败最常见的原因是 lock 的 sdks 段与当前工具链不匹配，
    # 导致 pub 重新求解时撞上某个包的 SDK 约束。失败时先跑兼容性检查，
    # 把根因直接打出来，省去翻日志猜的时间。
    try:
        run([flutter, 'pub', 'get'])
    except SystemExit:
        print('\n===== pub get 失败，正在诊断依赖解析 =====', flush=True)
        try:
            run([sys.executable, str(root / 'scripts' / 'check_dart_sdk_compat.py')],
                check=False)
        except Exception as exc:
            print('依赖诊断脚本执行失败: %s' % exc)
        raise
    # 编译前静态校验 ContentTranslation 的 API 契约（static 成员不得用实例访问）。
    # 这类错误 Dart 编译器只在打包阶段才报，日志里容易被签名诊断掩盖。
    run([sys.executable, str(root / 'scripts' / 'check_translation_api.py')])
    # Patch all podspecs with deployment target >= 15.0 down to 14.8
    import glob as globmod
    for podspec in globmod.glob(str(root / '.symlinks/plugins/**/*.podspec'), recursive=True):
        text = Path(podspec).read_text()
        patched = re.sub(
            r"(deployment_target\s*=\s*['\"])(1[5-9]\.\d+)(['\"])",
            r"\g<1>14.8\g<3>",
            text
        )
        if patched != text:
            Path(podspec).write_text(patched)
            print(f'Patched {podspec}')
    run(['pod', 'install'], cwd=root / 'ios')
    run([sys.executable, str(root / 'native/ios_mpv/build.py')])
    output = root / 'dist' / 'ios'
    output.mkdir(parents=True, exist_ok=True)
    version = re.search(r'^version:\s*(\S+)', (root / 'pubspec.yaml').read_text(), re.MULTILINE).group(1)
    artifacts = []
    if options.export_options:
        config = options.export_options.expanduser().resolve()
        if not config.is_file():
            raise SystemExit('ExportOptions.plist 不存在。')
        run([flutter, 'build', 'ipa', '--release', '--no-pub', '--export-options-plist', str(config), *app.flutter_arguments])
        for package in (root / 'build' / 'ios' / 'ipa').glob('*.ipa'):
            destination = output / f'{app.slug}-{version}-ios.ipa'
            validate_package(package, 'Payload/Runner.app')
            shutil.copy2(package, destination)
            artifacts.append(destination)
    else:
        application = root / 'build' / 'ios' / 'iphoneos' / 'Runner.app'
        try:
            run([flutter, 'build', 'ios', '--release', '--no-codesign', '--no-pub',
                 *app.flutter_arguments])
        except SystemExit:
            build_with_xcodebuild(application)
        validate_unsigned_application(application)
        symbols = subprocess.check_output(['xcrun', 'nm', '-gU', str(application / 'Runner')], text=True)
        for symbol in ['_DuanjuRequest', '_DuanjuFree']:
            if symbol not in symbols:
                raise SystemExit('iOS 包缺少 FFI 入口：' + symbol)
        # Go 的 crypto/x509 在 darwin 上用
        #   //go:cgo_import_dynamic x509_SecTrustCopyCertificateChain ...
        # 硬引用 SecTrustCopyCertificateChain —— 这是 iOS 15.0 才引入的函数，
        # 且没有任何运行时可用性检查。符号随 libDuanjuCore.a 静态链接进
        # Runner 后，iOS 14.8 的 dyld 加载阶段就会终止进程（装得上、点开秒退）。
        #
        # 兼容实现在 ios/DuanjuCore/Sources/SecTrustCompat.c。这里断言它确实
        # 被链接进 Runner 了：`nm -gU` 只列已定义的全局符号，缺了就说明
        # podspec 的 source_files 没把 .c 编译进去，或者链接时被丢掉了。
        # 宁可让构建在这里失败，也不要产出一个必闪退的包。
        if '_SecTrustCopyCertificateChain' not in symbols:
            raise SystemExit(
                'iOS 包缺少 SecTrustCopyCertificateChain 兼容实现：'
                'ios/DuanjuCore/Sources/SecTrustCompat.c 没有被编译进 DuanjuCore，'
                '请检查 podspec 的 source_files 是否包含 .c 扩展名。'
            )
        payload = output / 'Payload'
        if payload.exists():
            shutil.rmtree(payload)
        payload.mkdir(parents=True)
        shutil.copytree(application, payload / application.name, symlinks=True)
        ipa = output / f'{app.slug}-{version}-ios-unsigned.ipa'
        if ipa.exists():
            ipa.unlink()
        run(['ditto', '-c', '-k', '--sequesterRsrc', '--keepParent', str(payload), str(ipa)])
        validate_package(ipa, 'Payload/Runner.app')
        # 对成品 IPA 做完整二进制体检：最低系统版本、架构、@rpath 依赖可解析性。
        # iOS 14.8 上「装得上但秒退」几乎都是这些环节出问题，日志里能直接看到。
        # --fix 会把高于 14.8 的最低版本用 vtool 降级，然后重新打包。
        try:
            run([sys.executable, str(root / 'scripts' / 'audit_ipa.py'), str(ipa)])
        except SystemExit:
            print('体检未通过，尝试自动降级最低系统版本后重新打包 ...')
            shutil.rmtree(payload)
            shutil.copytree(application, payload / application.name, symlinks=True)
            repaired = subprocess.run(
                [sys.executable, str(root / 'scripts' / 'audit_ipa.py'),
                 '--fix', str(payload / application.name)],
                capture_output=True, text=True, cwd=root)
            print(repaired.stdout)
            if repaired.stderr:
                print(repaired.stderr)
            if repaired.returncode != 0:
                raise SystemExit('IPA 体检未通过且自动降级失败，请查看上方报告。')
            ipa.unlink()
            run(['ditto', '-c', '-k', '--sequesterRsrc', '--keepParent', str(payload), str(ipa)])
            validate_package(ipa, 'Payload/Runner.app')
            run([sys.executable, str(root / 'scripts' / 'audit_ipa.py'), str(ipa)])
        shutil.rmtree(payload)
        artifacts.append(ipa)
    if not artifacts:
        raise SystemExit('未生成 iOS 安装包。')
    for artifact in artifacts:
        print(artifact)


if __name__ == '__main__':
    main()
