"""iOS 14.8 系统库兼容性清单。

背景
----
iOS 14.8 自带的 Swift 运行时是 Swift 5.3（ABI 稳定版自 iOS 12.2 起）。
比它更新的系统 Swift overlay / 系统框架在 14.8 上**根本不存在**，
dyld 在加载阶段就会报：

    dyld[123] <AppName>[123]: Symbol not found: ...
    dyld[123] <AppName>[123]: Library not loaded: @rpath/libswiftConcurrency.dylib

表现就是「TrollStore 装得上，点开秒退」。

本模块维护两类清单：
  * SYSTEM_LIBS_NOT_IN_148 —— iOS 14.8 上不存在的系统动态库 / Swift overlay
  * SYSTEM_FRAMEWORKS_NOT_IN_148 —— iOS 14.8 上不存在的系统 Framework

Swift 并发（async/await）所需的 libswift_Concurrency.dylib 在 iOS 13/14 上
需要由 Xcode 以「回溯部署库」的形式嵌入 App 的 Frameworks/ 目录；
只要 App 内存在该库文件，动态库本身就不算缺失。
"""

# /usr/lib/swift/*.dylib 与 /usr/lib/*.dylib 中，iOS 14.8 不存在的部分
SYSTEM_LIBS_NOT_IN_148 = {
    # --- Swift 并发运行时：iOS 15 才进系统，13/14 必须回溯嵌入 ---
    '/usr/lib/swift/libswift_Concurrency.dylib': 'iOS 15+；iOS 13/14 需回溯部署库嵌入 Frameworks/',
    # --- Swift 5.7 ~ 6.x 新增 overlay ---
    '/usr/lib/swift/libswift_StringProcessing.dylib': 'iOS 16+',
    '/usr/lib/swift/libswift_RegexBuilder.dylib': 'iOS 16+',
    '/usr/lib/swift/libswift_RegexBuilderTesting.dylib': 'iOS 16+',
    '/usr/lib/swift/libswift_RegexParser.dylib': 'iOS 16+',
    '/usr/lib/swift/libswift_math.dylib': 'iOS 16+',
    '/usr/lib/swift/libswift_DataProtocols.dylib': 'iOS 17+',
    '/usr/lib/swift/libswift_ProtectedData.dylib': 'iOS 15+',
    '/usr/lib/swift/libswift_StringCatalog.dylib': 'iOS 15+',
    '/usr/lib/swift/libswift_FoundationInternationalization.dylib': 'iOS 15+',
    '/usr/lib/swift/libswift_Synchronization.dylib': 'iOS 18+',
    '/usr/lib/swift/libswift_RegexSupport.dylib': 'iOS 16+',
}

# 这些库在 iOS 14.8 缺失时，可以由 App 自己回溯嵌入（Xcode 自动完成），
# 因此只要 Frameworks/ 里存在同名文件就不算问题。
BACKDEPLOYABLE = {
    '/usr/lib/swift/libswift_Concurrency.dylib',
}

# /System/Library/Frameworks 中，iOS 14.8 不存在的 Framework
SYSTEM_FRAMEWORKS_NOT_IN_148 = {
    'RegexBuilder.framework': 'iOS 16+',
    'Regex.framework': 'iOS 16+',
    'Observation.framework': 'iOS 17+',
    'Synchronization.framework': 'iOS 18+',
    'SwiftData.framework': 'iOS 17+',
    'Charts.framework': 'iOS 16+',
    'CoreTransferable.framework': 'iOS 17+',
    'AppIntents.framework': 'iOS 16+',
    'FoundationInternationalization.framework': 'iOS 15+',
    'FoundationModels.framework': 'iOS 26+',
    'FoundationEssentials.framework': 'iOS 17.4+',
    'DeviceDiscoveryUI.framework': 'iOS 15+',
    'RoomPlan.framework': 'iOS 16+',
    'VirtualKeyboard.framework': 'iOS 15+',
}


def missing_system_library(dep, embedded_names=()):
    """判断一个系统依赖在 iOS 14.8 上是否缺失。

    embedded_names —— App 的 Frameworks/ 下已有的文件（basename 集合），
    用来识别已经回溯嵌入的 Swift 运行时库。

    返回 (是否缺失, 说明)；不缺失时返回 (False, '')。
    """
    if dep in SYSTEM_LIBS_NOT_IN_148:
        if dep in BACKDEPLOYABLE:
            base = dep.rsplit('/', 1)[-1]
            if base in embedded_names:
                return False, ''
        return True, SYSTEM_LIBS_NOT_IN_148[dep]
    for fw, note in SYSTEM_FRAMEWORKS_NOT_IN_148.items():
        if dep.endswith('/' + fw) or dep == fw:
            return True, note
    return False, ''


def embedded_library_names(app_dir):
    """返回 Frameworks/ 目录下的文件 basename 集合（含回溯部署的 Swift 库）。"""
    import os
    names = set()
    fw = os.path.join(app_dir, 'Frameworks')
    if os.path.isdir(fw):
        for entry in os.listdir(fw):
            names.add(entry)
    return names
