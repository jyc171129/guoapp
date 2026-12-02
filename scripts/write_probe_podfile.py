"""生成最小复现探针用的 ios/Podfile。

为什么需要单独一个脚本
--------------------
`flutter create` 生成的 iOS 工程**不包含 Podfile**——Flutter 在
`flutter build ios` 时才用 `templates/cocoapods/Podfile-ios` 模板生成它。
早期版本的 CI 脚本直接对 `ios/Podfile` 跑 `sed`，结果因为文件不存在而
报错 `sed: ios/Podfile: No such file or directory`，整个探针步骤失败，
连带把后面的二进制体检与模拟器冒烟测试一起跳过。

把 Podfile 的内容放在 Python 里生成，可以：
  * 避免 YAML 块标量里嵌 heredoc 的缩进地狱（终止符必须顶格）
  * 保证平台版本与 rpath 设置只有一处来源，改一处即可全局生效

用法：python3 scripts/write_probe_podfile.py <探针工程目录>
"""

import sys
from pathlib import Path

DEPLOYMENT_TARGET = '14.8'

PODFILE_TEMPLATE = """platform :ios, '{target}'
ENV['COCOAPODS_DISABLE_STATS'] = 'true'

project 'Runner', {{
  'Debug' => :debug,
  'Profile' => :release,
  'Release' => :release,
}}

def flutter_root
  generated = File.expand_path(File.join('..', 'Flutter', 'Generated.xcconfig'), __FILE__)
  raise 'Run flutter pub get before pod install' unless File.exist?(generated)
  File.foreach(generated) do |line|
    matches = line.match(/FLUTTER_ROOT\\=(.*)/)
    return matches[1].strip if matches
  end
  raise 'FLUTTER_ROOT is missing from Generated.xcconfig'
end

require File.expand_path(File.join('packages', 'flutter_tools', 'bin', 'podhelper'), flutter_root)
flutter_ios_podfile_setup

target 'Runner' do
  use_frameworks!
  flutter_install_all_ios_pods File.dirname(File.realpath(__FILE__))
  target 'RunnerTests' do
    inherit! :search_paths
  end
end

post_install do |installer|
  installer.pods_project.targets.each do |target|
    flutter_additional_ios_build_settings(target)
    target.build_configurations.each do |config|
      config.build_settings['IPHONEOS_DEPLOYMENT_TARGET'] = '{target}'
      config.build_settings['ENABLE_BITCODE'] = 'NO'
      # /usr/lib/swift 是系统 Swift 运行时的唯一位置，缺了会
      #   dyld: Library not loaded: @rpath/libswiftCore.dylib
      rpaths = Array(config.build_settings['LD_RUNPATH_SEARCH_PATHS']).map(&:to_s)
      ['$(inherited)', '@executable_path/Frameworks',
       '@loader_path/Frameworks', '/usr/lib/swift'].each do |entry|
        rpaths << entry unless rpaths.include?(entry)
      end
      config.build_settings['LD_RUNPATH_SEARCH_PATHS'] = rpaths
    end
  end
end
"""


def main():
    if len(sys.argv) < 2:
        print('用法: write_probe_podfile.py <探针工程目录>', file=sys.stderr)
        return 2
    project = Path(sys.argv[1]).resolve()
    ios_dir = project / 'ios'
    if not ios_dir.is_dir():
        print('!! 探针工程没有 ios 目录: %s' % ios_dir)
        return 1
    podfile = ios_dir / 'Podfile'
    podfile.write_text(
        PODFILE_TEMPLATE.format(target=DEPLOYMENT_TARGET),
        encoding='utf-8',
    )
    print('已生成 %s (platform :ios, %r)' % (podfile, DEPLOYMENT_TARGET))
    return 0


if __name__ == '__main__':
    sys.exit(main())
