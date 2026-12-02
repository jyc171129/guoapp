// iOS 14.8 兼容层：SecTrustCopyCertificateChain
//
// 背景
// ----
// SecTrustCopyCertificateChain 是 iOS 15.0 / macOS 12.0 才引入的函数。
// Go 的 crypto/x509 在 darwin 平台用
//     //go:cgo_import_dynamic x509_SecTrustCopyCertificateChain ...
// 引用它 —— 这是链接期的**硬引用**，没有任何运行时可用性检查。
//
// 该符号随 libDuanjuCore.a（Go 用 -buildmode=c-archive 产出的静态库）被
// 静态链接进 Runner。iOS 14.8 的 dyld 在加载 Runner 时找不到它，直接终止
// 进程。崩溃报告里写的是：
//
//   Termination Description: DYLD, symbol '_SecTrustCopyCertificateChain'
//   not found, expected in '.../Security.framework/Security',
//   needed by '.../Runner.app/Runner'
//
// 表现就是「TrollStore 装得上、点开秒退，界面都来不及显示」。
//
// 注意：Go 侧编译时虽然带了 -target arm64-apple-ios14.8，但静态库里的
// undefined symbol 不会在编译期与目标系统的可用性做校验，所以那个参数
// 对这个问题无效。
//
// 做法
// ----
// 用 iOS 2.0 起就存在的 SecTrustGetCertificateCount /
// SecTrustGetCertificateAtIndex 提供一个语义等价的实现。链接器据此把该符号
// 视为已定义，Runner 里不再有这条 undefined 记录，dyld 也就不需要去系统里
// 找它。
//
// 语义与系统实现一致：调用方（Go 的 root_darwin.go）已经完成了
// SecTrustEvaluateWithError，这里只负责把评估后的证书链取出来。返回值是
// +1 引用（调用方负责 CFRelease），数组内元素由 CFArray 自动 retain。

#include <Security/Security.h>

// 显式指定默认可见性：Pods 若以 -fvisibility=hidden 编译，符号会变成局部
// 的，链接器依然会认为 Go 那条引用没有定义。必须保证它是导出的全局符号。
__attribute__((visibility("default")))
CFArrayRef SecTrustCopyCertificateChain(SecTrustRef trust) {
    if (trust == NULL) {
        return NULL;
    }
    CFIndex count = SecTrustGetCertificateCount(trust);
    if (count <= 0) {
        return NULL;
    }
    CFMutableArrayRef chain = CFArrayCreateMutable(
        kCFAllocatorDefault, count, &kCFTypeArrayCallBacks);
    if (chain == NULL) {
        return NULL;
    }
    for (CFIndex index = 0; index < count; index++) {
        SecCertificateRef certificate = SecTrustGetCertificateAtIndex(trust, index);
        if (certificate != NULL) {
            CFArrayAppendValue(chain, certificate);
        }
    }
    if (CFArrayGetCount(chain) == 0) {
        CFRelease(chain);
        return NULL;
    }
    return chain;
}
