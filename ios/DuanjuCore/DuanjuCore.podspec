Pod::Spec.new do |spec|
  spec.name = 'DuanjuCore'
  spec.version = '0.2.0'
  spec.summary = '小果影视原生核心'
  spec.homepage = 'https://github.com/fish2018/guoapp'
  spec.author = 'GuoApp contributors'
  spec.source = { :path => '.' }
  spec.license = { :type => 'See application repository' }
  spec.ios.deployment_target = '14.8'
  # 含 .c：SecTrustCompat.c 为 iOS 14.8 补上 iOS 15 才有的
  # SecTrustCopyCertificateChain（Go 的 crypto/x509 硬引用它）。
  spec.source_files = 'Sources/**/*.{h,m,c}'
  spec.public_header_files = 'Sources/*.h'
  spec.vendored_frameworks = 'DuanjuCore.xcframework'
  spec.static_framework = true
  spec.frameworks = 'Foundation', 'CoreFoundation', 'Security'
  spec.libraries = 'resolv'
  spec.pod_target_xcconfig = { 'DEFINES_MODULE' => 'YES' }
  spec.user_target_xcconfig = {
    'OTHER_LDFLAGS' => '$(inherited) -Wl,-u,_DuanjuRequest -Wl,-u,_DuanjuFree -Wl,-export_dynamic',
    'STRIP_STYLE' => 'non-global'
  }
end
