# iOS 14.8 真机闪退取证指南（Windows）

> 适用对象：`Xanerix/guoapp`（小果影视）iOS 14.8 适配项目
> 目标：在**不装 Xcode、不装 Mac**的前提下，从 Windows 上定位 App「装得上、点开秒退」的根因

---

## 0. 先看这个：App 在手机上的身份信息

排查时要在手机和电脑两端对上号，先记住这几个值：

| 项目 | 值 | 用途 |
|---|---|---|
| **可执行文件名** | `Runner` | 手机「分析数据」里的崩溃文件名以它开头 |
| **Bundle ID** | `com.guoapp.app` | 电脑端查日志、定位进程 |
| **显示名** | 小果影视 | 手机桌面图标上的名字 |

> ⚠️ 关键提醒：崩溃日志文件名用的是**可执行文件名**，不是显示名。
> 你在手机「分析数据」里要找的是 `Runner-2026-12-02-093012.ips` 这种，
> **不是** `小果影视-xxx.ips`。找不到就搜 `Runner`。

---

## 1. 三条路径，按「省事程度」排序

```
路径 A  零安装   手机自带「分析数据」导出 .ips  →  电脑解析
   ↓     最快，5 分钟，不需要任何驱动
路径 B  轻量装   pymobiledevice3（纯 Python）  →  实时抓 dyld 报错
   ↓     决定性证据，能看到 dyld 原文
路径 C  图形化   iMazing / Apple Devices      →  不想碰命令行时用
```

**建议顺序**：先走 A 拿到 `.ips` 看看；如果 `.ips` 里信息不足（比如只有 `EXC_BREAKPOINT` 没有具体原因），
再走 B 抓实时日志——**dyld 的报错原文是最终裁决**。

---

## 2. 路径 A：零安装（推荐先做这个）

### 2.1 在手机上导出崩溃日志

iOS 自带这个功能，不需要电脑、不需要开发者账号：

1. 打开 **设置** → **隐私与安全性** → **分析与改进**
   （iOS 14.8 上可能显示为「隐私」→「分析与改进」）
2. 点 **分析数据**
3. 列表很长，按字母顺序找以 **`Runner`** 开头的条目
   - 形如 `Runner-2026-12-02-093012.ips`
   - 文件名里的日期时间 = 崩溃发生时间，和你点开 App 的时刻对上
4. 点进去，**右上角分享按钮** → 选 **存储到文件** / **邮件** / **微信**
5. 传到电脑（微信文件传输助手最省事）

### 2.2 在电脑上解析

项目里已经带了解析器，直接跑：

```bash
cd guoapp
python3 scripts/ios148_crash_hunt.py parse "C:\Users\admin\Desktop\Runner-2026-12-02-093012.ips"
```

输出会直接告诉你属于哪一类问题：

| 输出标签 | 含义 | 下一步 |
|---|---|---|
| `DYLD_LIBRARY_NOT_LOADED` | 缺动态库/framework | 检查 IPA 的 Frameworks/ 和 rpath |
| `DYLD_SYMBOL_NOT_FOUND` | 缺符号（最常见是 Swift 运行时） | 降 Xcode 版本 / 嵌入 Swift 标准库 |
| `DYLD_VERSION_MISMATCH` | 某个库是按更高 iOS 编译的 | 用 `audit_ipa.py` 找出并降级 |
| `EXC_BAD_ACCESS` | 内存错误（野指针/越界） | 业务代码问题，不是加载期问题 |
| `UNCAUGHT_EXCEPTION` | 未捕获的 ObjC 异常 | 看异常名称和 reason |
| **没匹配到任何模式** | 见下方「重要提示」 | 走路径 B |

### 2.3 ⚠️ 重要提示：「分析数据」里找不到 Runner 条目意味着什么

**这本身是一条关键证据。** 如果你反复点开 App 闪退，但系统日志里**完全没有** `Runner` 的崩溃记录，
那说明进程**根本没跑到能崩溃的那一步**——是系统在加载/校验阶段就把它毙了。

常见于：
- **代码签名/entitlement 不被接受**（TrollStore 装的包若使用了受限 entitlement 可能被拒）
- 设备策略 / MDM 限制
- 缺少必需的 `Info.plist` 键

这种情况下 `.ips` 抓不到任何东西，**必须走路径 B**（syslog 里有系统的拒绝原因）。

---

## 3. 路径 B：轻量安装，抓 dyld 实时报错

这条路径能拿到**决定性证据**：dyld 到底因为什么拒绝加载。

### 3.1 前置条件（Windows 必需）

Apple 的设备驱动服务必须先跑起来。检查：

```bash
python3 scripts/ios148_crash_hunt.py doctor
```

看 `[4] Apple 设备驱动` 这一段：

- 显示「运行中」→ 直接跳到 3.2
- 显示「未运行」→ 装 **iTunes（Microsoft Store 版）** 或 **Apple Devices**
  - 这两个会一并带上 `Apple Mobile Device Service`
  - 装完手机会弹「信任此电脑」→ 点 **信任**
  - iOS 14.8 若提示无法信任：手机 **设置 → 通用 → 还原 → 重置位置与隐私**，再重试

### 3.2 装 pymobiledevice3

纯 Python 实现，**不需要编译、不需要 Xcode**，Windows 直接可用：

```bash
pip install pymobiledevice3
```

> 体积小、无 C 扩展编译（依赖 cryptography / pyOpenSSL 等纯 wheel），符合「不在本机装重环境」的要求。

验证：

```bash
pymobiledevice3 usbmux list
```

能看到手机的 UDID 就说明通了。

### 3.3 抓实时日志（核心操作）

```bash
python3 scripts/ios148_crash_hunt.py watch 90
```

然后**在手机上手动点一下 App 图标**。

脚本会实时高亮关键行：

```
>>> dyld[4321]: Library not loaded: @rpath/libswiftCore.dylib
```

抓完自动给出诊断结论，日志同时存到 `guoapp/device-logs/syslog-<时间戳>.txt`。

**为什么 syslog 比 .ips 更关键**：`.ips` 只能告诉你「dyld abort 了」，
而 syslog 里有 dyld 亲手写下的那句话——缺哪个库、缺哪个符号，一目了然。

### 3.4 拉取历史崩溃报告

```bash
python3 scripts/ios148_crash_hunt.py pull
```

会把手机 `/Library/Logs/CrashReporter/` 里的报告全部拷到 `device-logs/`，
自动筛出 `Runner` 相关的并逐个解析。

> iOS 14.8 需要设备已「信任」且配对成功。若报权限错误，先在手机上信任电脑。

### 3.5 备选：libimobiledevice 预编译包

不想用 pip 就下免编译的 exe：

- https://github.com/jrjr/libimobiledevice-windows/releases
- 解压后把目录加进 `PATH`，工具会自动识别 `idevicesyslog` / `idevicecrashreport`

本项目的脚本对两套工具都兼容，会自动选可用的那个。

---

## 4. 路径 C：图形化工具

不想碰命令行的话：

| 工具 | 特点 | 注意 |
|---|---|---|
| **iMazing** | 界面友好，可导出崩溃报告、iOS 数据备份 | 付费 |
| **Apple Devices**（微软商店） | 官方，替代旧 iTunes | 主要做设备管理，崩溃日志能力一般 |
| **爱思助手 / 牛蛙** | 国内常用 | 私有化程度高，注意隐私 |

---

## 5. 拿到日志后，怎么判断是不是「加载期」问题

按这个顺序看，三步就能定性：

**第一步：看 syslog 里有没有 `dyld` 行**
- 有 `dyld[xxx]: Library not loaded: ...` → 加载期问题，属于**打包配置**层面，能改
- 有 `dyld[xxx]: Symbol not found: ...` → 缺符号，通常是 **Swift 运行时版本**问题
- 有 `dyld[xxx]: ... built for iOS 15.x but linked against ...` → 某个库版本过高
- 完全没有 dyld 行，但有 `Termination reason` → 进程被系统策略杀掉

**第二步：看 `.ips` 的 `exception` 字段**
```json
"exception": { "type": "EXC_BREAKPOINT (SIGTRAP)", "signal": 5 }
```
`EXC_BREAKPOINT` + `SIGTRAP` = dyld 主动 abort（对应第一步的加载失败）

**第三步：对照「上游可用产物」做二进制对照**

上游发布过一个可用版本（`app-v2.0.5-117`），它的 IPA 里**没有** ML Kit framework。
把我们的 IPA 和它逐个二进制比对，差异清单往往直接就是根因：

```bash
python3 scripts/audit_ipa.py <我们的.ipa>
python3 scripts/audit_ipa.py <上游.ipa>
```

`audit_ipa.py` 会输出：每个二进制的架构、最低系统版本、`@rpath` 依赖能否解析、
iOS 14.8 不存在的系统库黑名单命中情况。

---

## 6. 命令速查

```bash
# 环境体检（不装任何东西）
python3 scripts/ios148_crash_hunt.py doctor

# 零安装：解析手机导出的 .ips
python3 scripts/ios148_crash_hunt.py parse <文件.ips>

# 抓实时 dyld 报错（需先装 pymobiledevice3）
python3 scripts/ios148_crash_hunt.py watch 90

# 拉取手机里的所有崩溃报告并自动解析
python3 scripts/ios148_crash_hunt.py pull

# IPA 二进制体检（离线，Mac/Windows 都能跑）
python3 scripts/audit_ipa.py <文件.ipa>

# 只看最低系统版本
python3 scripts/macho_minos.py <二进制>
```

---

## 7. 排障时的常见坑

| 现象 | 原因 | 处理 |
|---|---|---|
| `pymobiledevice3 usbmux list` 空 | Apple 服务没起 / 手机没信任电脑 | 装 iTunes；重置位置与隐私后重试信任 |
| `device not found` 但手机在充电 | 用了充电线不带数据 | 换数据线 |
| iTunes 装完还是找不到设备 | 服务被占用（爱思/助手类软件常驻后台） | 退出这些软件再试 |
| `.ips` 里有记录但 syslog 里没有 | 崩溃发生在应用内部，不是加载期 | 转向业务逻辑排查 |
| 解析器报「未匹配到已知模式」 | 日志被截断 / 不是崩溃日志 | 重新完整导出 |

---

## 8. 本项目相关文件

| 文件 | 作用 |
|---|---|
| `scripts/ios148_crash_hunt.py` | 真机取证主入口（doctor / pull / watch / parse） |
| `scripts/parse_ips.py` | 崩溃报告与 syslog 解析器（纯标准库，可单独用） |
| `scripts/audit_ipa.py` | IPA 二进制体检（含 iOS 14.8 系统库黑名单） |
| `scripts/macho_minos.py` | 纯 Python Mach-O 解析器，查最低系统版本/架构/rpath |
| `scripts/smoke_test_ios.py` | 云端模拟器启动冒烟测试（在 Codemagic 上跑） |
| `codemagic.yaml` | CI 配置，含体检 + 冒烟 + 最小复现探针 |
