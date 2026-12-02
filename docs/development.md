# 开发与测试

当前用户行为见[使用说明](usage.md)，运行配置见[部署文档](deployment.md)，文档分类见[文档目录](README.md)。历史记录用于解释设计过程，不替代当前代码。

独立官网位于 `website/`，本地预览、截图、SEO、统计与 GitHub Pages 发布见[官网维护](website.md)。官网可以独立发布，产品标签发布成功后也会自动构建并更新官网的正式版下载。

## 架构与源码入口

```text
Linux 本地目录 → inotify 变化通知 → plocate 索引
                                     ↓
                             查询快照与 HTTP API
                              ↙             ↘
                          网页界面      Windows / macOS 客户端 → SMB / 系统应用
```

| 目录 / 文件 | 职责 |
|---|---|
| `version.json`、`scripts/version.mjs` | 统一产品版本、Android 升级序号与各平台字段同步 |
| `nasfind/config.py` | 服务配置、索引范围和文件访问边界 |
| `nasfind/watcher.py` | inotify 监听、目录变化与恢复 |
| `nasfind/sources.py` | 多索引源组合、稳定路径前缀、文件访问路由和查询索引固定 |
| `nasfind/engine.py` | 索引调度、发布和旧快照保护 |
| `nasfind/queries.py` | 分类筛选、临时 SQLite 查询快照和批量路径读取 |
| `nasfind/web.py` | HTTP、登录、文件预览、下载和查询接口 |
| `nasfind/media.py`、`nasfind/static/audio-compat.js` | 可选音轨处理、进程限额及取消回收、保留原视频的分段 MP4 流和播放时间线 |
| `nasfind/static/` | 网页入口及两端共用的列表、选择逻辑和样式 |
| `nasfind/static/preview.js`、`vendor/` | 网页预览生命周期、原生媒体播放与按需加载的 FLV / MPEG-TS 封装适配 |
| `desktop/src/` | 桌面页面与 Tauri 适配层 |
| `desktop/src-tauri/src/` | 连接、平台路径、系统操作和批量导出 |
| `desktop/src/file-menu.js`、`desktop/src-tauri/src/system_menu_macos.rs`、`file_menu_macos.m` | macOS 文件菜单适配、SMB 校验及 AppKit 原生菜单与系统服务 |
| `desktop/src/connection-share.js`、`desktop/src-tauri/src/connection_share.rs` | 已保存连接的二维码生成与安全凭据读取 |
| `android/app/src/main/` | Android 原生界面、会话存储、查询、预览和文件操作 |
| `android/app/src/test/`、`android/app/src/androidTest/` | Android 协议/模型测试、设备界面测试与显式真实服务检查 |
| `desktop/sync.mjs` | 构建前同步共用前端文件 |
| `tests/`、`desktop/tests/` | 服务端集成测试和前端逻辑测试 |

共用实现是 `nasfind/static/explorer.js`、`selection.js` 和 `explorer.css`。不要直接修改生成的 `desktop/src/shared/` 副本。

## 需要保持的行为

- 搜索和选择只读取索引，不为每一行访问源文件、读取缩略图或检查文件是否存在。
- 索引更新失败或数据盘不可用时保留旧索引，新版本校验完成后原子发布。
- 查询固定索引版本，分类与目录过滤在分页之前完成。全选包括未加载结果；分页不能改变选择含义。
- 导出使用同一份完整的查询快照。读取失败或用户取消时终止导出，清理临时文件。
- 桌面路径从已验证的配置与相对路径构造；macOS 打开前检查实际 SMB 挂载来源与文件边界。系统操作使用结构化参数，不能拼接任意命令。
- 原生打开、批量文本复制和文件复制是不同操作，不能静默相互替代。

查询快照使用系统 SSD 上的临时 SQLite 文件。快照可闲置保留，服务重启时清空。数量或磁盘容量触及上限时，按最近访问时间回收已结束且未被导出占用的快照。网页已生成但尚未下载的导出文件有独立的回收时限。缓存、页大小和任务额度以 `queries.py` 为准；更改这些额度时同步更新相关文档。

## Docker 构建与发布验证

Docker 部署步骤见[部署文档](deployment.md)。镜像以 Ubuntu 24.04 为基础，包含服务端、容器入口和许可证；构建上下文由 `.dockerignore` 的允许列表控制。

在原生 Linux Docker 主机上执行：

```sh
docker build -t nas-find:local .
docker run --rm --user 1000:1000 --entrypoint python3 \
  -e PLOCATE_BIN=/usr/bin/plocate -e UPDATEDB_BIN=/usr/sbin/updatedb.plocate \
  --mount type=bind,src="$PWD",dst=/workspace,readonly -w /workspace \
  nas-find:local -m unittest discover -s tests -v
python3 docker/smoke.py nas-find:local
docker compose --env-file examples/docker.env config --quiet
```

集成测试使用真实 plocate / inotify。容器验收脚本使用临时合成数据，覆盖登录、搜索、排除项、非 root 进程、只读源目录、创建/改名/删除通知、空闲不更新、重启后的密码与索引保留、健康检查和优雅停止。脚本要求原生 Linux Docker 主机，以测试本地目录的 inotify 事件。

GitHub 的 `Docker` 工作流在相关 PR/main 改动或手动运行时构建并验证 AMD64 镜像。正式镜像由统一 `Release` 工作流调用发布，规则见下方；建议部署固定版本。

## 统一版本与 Release

从 0.5.0 起，服务端、网页、Windows、macOS 和 Android 共用产品版本。根目录 `version.json` 是唯一权威入口，包含 `version` 和独立递增的 `androidVersionCode`。平台要求的版本字段仍提交到仓库，通过脚本同步并由 CI 校验，不逐个手工修改。

```sh
# 下一次功能发布的预发布版本；同时增加 Android 升级序号。
node scripts/version.mjs bump 0.6.0-rc.1
# 确认测试完成后转正式版，Android 序号再次增加。
node scripts/version.mjs bump 0.6.0
# 修复镜像字段不同步，不改变产品版本或 Android 序号。
node scripts/version.mjs sync
node scripts/version.mjs check
node --test scripts/release.test.mjs
```

可供用户安装验证的未发布构建使用 `-rc.N` 预发布版本号；新增功能后，不复用已经发布的版本号。功能变化和兼容性要求统一维护在根目录 `CHANGELOG.md`，发版时将“未发布”条目归入对应版本。使用和部署文档维护当前行为与操作步骤。

版本支持 `major.minor.patch` 和 `major.minor.patch-rc.N`。新增功能增加次版本，兼容修复增加修订号；破坏兼容的变更需明确说明迁移要求。`bump` 拒绝降级或重复版本，RC 转正式版的 Android 序号也递增。标签发布会进一步检查历史标签，版本与 Android 序号必须高于旧发布。

产品版本与接口协议分开维护：`/api/status` 返回 `version`、`api_version`、`min_client_api_version` 和 `capabilities`。协议常量位于 `nasfind/protocol.py`，新增兼容功能通过能力标记声明，不随产品版本自动升级协议。客户端允许兼容的不同产品版本；旧服务未提供协议字段时按现有协议 1 处理。服务器要求更高客户端协议时提示更新客户端。网页随服务端一起交付，Android 和桌面设置中可查看服务器版本；命令行可执行 `python -m nasfind --version`。

`Release` 工作流仍位于 `.github/workflows/client-release.yml`，统一构建以下产物：

| 系统 | 产物 |
|---|---|
| Windows 64 位（Intel / AMD） | `NAS-Find_<版本>_windows-x64-setup.exe` |
| macOS（Apple M 系列） | `NAS-Find_<版本>_macos-arm64.dmg` |
| Android 8.0 及以上 | `NAS-Find_<版本>_android.apk`，固定签名的通用 APK |
| Linux / NAS | `ghcr.io/<owner>/<repository>:v<版本>`，AMD64 / ARM64 镜像 |

在 Actions 中手动运行 **Release** 会构建和验证桌面安装包、正式签名 APK 及多架构镜像，安装包位于 `client-*` Artifacts；手动分支构建不公开 GitHub Release，也不推送 Docker 镜像。日常 Android 工作流继续产出 `.debug` 调试包，普通 Docker 工作流只检查代码和容器。

正式发版时，完成版本更新、测试与提交，再推送对应标签，例如统一版本已经是 `0.5.0` 时：

```sh
git push origin main
git tag -a v0.5.0 -m "NAS Find 0.5.0"
git push origin v0.5.0
```

标签发布先检查版本一致性、历史版本及签名配置。桌面与 Android 构建成功后，由同一总流程调用 Docker 检查和镜像发布；全部成功后汇总三个安装包、`LICENSE`、`SHA256SUMS.txt` 和下载表，公开 GitHub Release。稳定标签更新镜像 `latest`；RC 只发布对应版本镜像并标记 GitHub Prerelease。

标签发布成功后，`Website` 工作流自动从 main 构建官网，读取 GitHub Latest 正式 Release 并校验下载文件，统一生成版本号、安装包链接、对应版本文档与结构化数据。RC 不替换稳定下载，官网维护也不会提前展示尚未发布的源码版本。无需另行填写官网版本；官网失败可单独重跑，不影响已公开的产品发布，详见[官网维护](website.md#自动发布)。

任一检查失败均不会公开 GitHub Release。已公开版本在构建前拒绝重发；失败留下的草稿可重跑。GitHub Release 和镜像仓库是独立服务：若镜像已推送、后续 Release 上传失败，修复后重跑同一未公开版本完成发布，不宣称跨服务原子发布。

### Android 正式签名

发布包名为 `net.chess99.nasfind`；调试包为 `net.chess99.nasfind.debug`，两者可并存，首次使用正式包需导入连接。后续正式包使用相同证书和更大的 `versionCode` 覆盖升级。

仓库需要以下 GitHub Actions Secrets：

| Secret | 内容 |
|---|---|
| `ANDROID_KEYSTORE_BASE64` | 固定发布 keystore 的 Base64 内容 |
| `ANDROID_KEYSTORE_PASSWORD` | keystore 密码 |
| `ANDROID_KEY_ALIAS` | 发布密钥别名 |
| `ANDROID_KEY_PASSWORD` | 发布密钥密码 |

密钥及恢复信息保存在维护者的私有资料库，不进入公开源码仓库。公开的 `android/signing-certificate.sha256` 固定签名证书 SHA-256。构建时临时恢复 keystore，结束后清理；缺少签名配置时正式构建失败，不回退为调试或未签名 APK。

本地构建从私有签名资料注入 `ANDROID_KEYSTORE_FILE`、`ANDROID_KEYSTORE_PASSWORD`、`ANDROID_KEY_ALIAS`、`ANDROID_KEY_PASSWORD` 环境变量，再执行：

```sh
cd android
./gradlew assembleRelease
cd ..
python scripts/android_release.py --apk android/app/build/outputs/apk/release/app-release.apk
node scripts/release.mjs stage android
```

Windows 使用 `gradlew.bat`。验证工具要求 Android SDK Build Tools 34.0.0，通过真实 `apksigner` 验证签名完整性，并校验签名指纹、正式包名、产品版本、升级序号和不可调试属性。恢复 Secrets 应复用现有密钥，不重新生成；更换签名会影响已安装应用的覆盖升级。

## Windows 构建

准备 Node.js LTS、Rust stable、Microsoft C++ 构建工具和 Windows SDK。最终用户运行客户端需要 WebView2，不需要开发工具链。

从仓库根目录进入桌面工程：

```powershell
cd desktop
npm ci
npm test
.\build.ps1 test
.\build.ps1 build
```

`build.ps1` 可使用已安装的 Microsoft 工具链，也支持被忽略的 `.local/msvc` 私有工具目录；私有目录不是仓库的一部分。构建产物在 `desktop/src-tauri/target/release/`，NSIS 安装包在其中的 `bundle/nsis/`。

构建后可运行 `install.ps1` 按当前用户安装；可用 `-InstallDirectory` 指定自己的目录。更新正在运行的客户端前先退出旧实例。安装脚本的 `-ImportExistingConnection` 仅用于显式导入已有本地凭据文件，不是新用户必须执行的步骤。

## Android 构建与安装

准备 JDK 17、Android SDK Platform 34 和 Build Tools 34.0.0。Android 工程独立位于 `android/`，使用 Kotlin、Jetpack Compose 和 Gradle Wrapper；可直接在 Android Studio 打开该目录。最低支持 Android 8.0（API 26）。

CI 的 SDK 安装步骤明确选择 `platform-tools`，随后安装上述固定平台和构建工具版本，不请求已废弃的旧 `tools` 组件。

将 `JAVA_HOME` 指向自己的 JDK，将 `ANDROID_HOME` 指向自己的 SDK；也可在被忽略的 `android/local.properties` 中设置 `sdk.dir`。不要把机器路径或签名密码写入提交的文件。

Windows 从仓库根目录执行：

```powershell
cd android
.\gradlew.bat testDebugUnitTest lintDebug assembleDebug assembleDebugAndroidTest
adb devices -l
# 替换为明确选择的真机或模拟器序列号。
adb -s <设备序列号> install -r app/build/outputs/apk/debug/app-debug.apk
```

Linux / macOS 使用 `./gradlew`。调试 APK 在 `android/app/build/outputs/apk/debug/app-debug.apk`，包名 `net.chess99.nasfind.debug`，可与将来的正式包并存。部分厂商手机会要求在手机上确认 USB 安装；拒绝时不能当作安装成功，也不应关闭安装安全检查来绕过。

执行合成数据设备测试：

```powershell
cd android
$env:ANDROID_SERIAL = '<设备序列号>'
.\gradlew.bat connectedDebugAndroidTest
```

设备测试会使用测试 NAS 配置，改变调试包的本地会话、历史和临时文件。请使用测试设备或可重置的调试安装；它不修改 NAS 服务。默认真实 NAS 用例因没有显式提供连接文件而跳过。报告在 `android/app/build/reports/`。如需保留安装，可先安装两个 APK，再直接运行：

```powershell
adb -s <设备序列号> install -r android/app/build/outputs/apk/debug/app-debug.apk
adb -s <设备序列号> install -r android/app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk
adb -s <设备序列号> shell am instrument -w -r -e class net.chess99.nasfind.ClientFlowTest net.chess99.nasfind.debug.test/androidx.test.runner.AndroidJUnitRunner
```

上面直接安装命令从仓库根目录执行。用例通过手机上的合成 HTTP 服务验证查询竞态、分页、多选、文本/图片、目录浏览、外部打开、可寻址媒体读取与拖动、旋转恢复、登录过期、加密会话、CSV 准备和系统保存/取消；测试 APK 内的独立接收应用还会验证 FileProvider 读取授权。测试数据和接收应用不进入客户端 APK。测试完成后可用 `adb -s <设备序列号> uninstall net.chess99.nasfind.debug.test` 移除测试包。

已有 NAS 的只读检查需显式提供被忽略的 JSON 文件，包含 `url` 和 `password`。先安装调试 APK 及测试 APK，再从仓库根目录运行：

```powershell
python scripts/android-smoke.py --serial <设备序列号> --access .local/<连接文件>.json
```

脚本通过 adb 标准输入把连接信息送入调试包私有目录，检查后删除输入文件，不把密码放进构建参数或输出。检查登录、索引、PDF 查询与适用的分页/选择后，会将会话加密保存在该调试客户端并打开应用。检查不刷新索引、不下载真实文件，也不更改 NAS 配置。

`Android` 工作流在相关 PR/main 改动时运行单元测试、Lint、构建调试 APK 和设备测试 APK；调试包通过 Actions 的 `nas-find-android-debug` artifact 下载。CI 不自动执行真机/模拟器测试，设备测试结果须单独记录。调试包使用调试签名。正式 APK 由统一 `Release` 工作流构建、签名和发布，配置见上方“Android 正式签名”；未配置签名时 `assembleRelease` 会明确失败。

Android 的登录会话由 Android Keystore 的 AES-GCM 密钥加密，且与服务地址绑定；密码不落盘，关闭云备份和设备迁移。应用只通过配置的服务根地址请求，认证 HTTP 客户端不跟随重定向、不使用系统代理。外部打开通过 FileProvider 仅暴露 `cache/outgoing/` 中的临时副本；保存通过系统文档选择器，不申请广泛文件访问权限。

### 连接二维码互通

二维码是配置传递，不需要修改 NAS 服务。格式固定为 `nasfind://connection/v1?data=<base64url>`，内容是 UTF-8 JSON，仅含 `server`、`password`。原始 JSON 上限 1500 字节，Android 同时限制二维码文本长度为 2048 字符。Base64url 只是编码，不是加密；解析失败不能将原始二维码或密码放进错误提示、日志或历史。

桌面端只在用户打开分享弹窗时读取已有安全凭据，前端本地生成二维码；关闭时清空画布和显示地址。不存在凭据时不提供补输分支。Android 对版本、字段类型及服务根地址进行校验，先在内存保留候选配置，用户确认并成功登录后再保存。服务地址、显示名和加密会话在同一次设置写入中发布，避免导入流程预先清除旧连接。

桌面使用 MIT 许可的 `qrcode-generator` 1.4.4，源码及许可在 `desktop/src/vendor/`；Android 使用 ZXing Android Embedded 4.3.0 和 ZXing Core 3.5.3（Apache-2.0），仅本地识别。当前只嵌入相机预览组件，没有新增外部深链接入口，也没有把二维码内容作为 Intent 参数传给其他应用。

`node desktop/tests/generate-share-fixture.mjs` 用桌面的实际编码器和生码库生成 Android 设备测试所用的合成 JSON/GIF 样例；样例只打入测试 APK。桌面 `npm test` 检查编码一致性和分享条件，Android 单元测试检查输入边界，`ConnectionImportTest` 覆盖图片互通、系统选图结果、导入确认/取消/失败、独立登录及相机生命周期。常规设备回归仍包含原有 `ClientFlowTest`。

比较包大小时必须使用同配置的干净构建；Android 的增量 APK 打包可能保留空洞，不能直接把多轮增量构建的文件差值当作依赖成本。Windows 安装包和 Android 调试 APK 分别比较，不将调试包大小等同于未来经过裁剪的正式发行包。

## macOS 构建

准备 Node.js LTS（包含 npm）、Rust stable 和 Xcode Command Line Tools（`xcode-select --install`）。

```sh
cd desktop
npm ci
npm test
./build.sh test
./build.sh build
```

Tauri 自动合并 `src-tauri/tauri.macos.conf.json`。产物为 `src-tauri/target/release/bundle/macos/NAS Find.app` 和 `bundle/dmg/` 中的安装镜像；只构建应用可用 `npm run build -- --bundles app`。默认构建当前 CPU 架构；其他架构需对应 Rust target，本文不将本机验证视为 Intel 验证。

macOS 使用 `native_macos.rs`，Windows 原生模块和依赖按平台编译。Mac 以 POSIX 挂载路径打开文件，打开前用 `statfs` 校验 SMB 服务器、共享名和挂载位置；服务器别名需与挂载时一致。查询、复制路径和导出不探测源文件。虚拟列表将 WebKit 弹性滚动产生的越界 scrollTop 限制在有效范围，避免向 NAS 请求负数页。客户端直连搜索服务，不通过系统 HTTP/SOCKS 代理，避免局域网地址被代理转发。密码放在当前用户的 Keychain，设置文件只保存凭据引用；退出登录时删除对应凭据。

单选文件菜单先按文件所属索引源选择共享和挂载配置，在后台校验对应共享，再由 `system_menu_macos.rs` 调度到窗口主线程。`file_menu_macos.m` 由 `cc` 使用 Xcode 工具链编译，调用 AppKit、Quick Look 和 Uniform Type Identifiers；无额外运行时脚本。macOS 12 及以上使用 `NSWorkspace.URLsForApplicationsToOpenURL` 获取类型匹配的应用，macOS 11 使用 Launch Services 兼容接口。应用按 bundle ID 去重，默认副本优先，再优先系统应用目录中的副本。用户选择后再次校验共享，通过结构化参数调用指定应用，不修改默认文件关联。

系统服务通过临时文件选择 responder 和独立的服务剪贴板传递文件 URL / 兼容文件清单，不改写用户的通用剪贴板。菜单结束后恢复原 responder 和 Services 菜单；Quick Look 的 responder 保留到预览结束，共享对象保留到系统共享操作结束。Finder Sync 等 Finder 宿主扩展不属于本菜单的加载范围。离线时前端退回常规菜单，路径复制和导出仍只依赖索引。

`./build.sh test` 同时运行 Rust 测试和 `tests/file-menu-macos.sh`。后者直接编译生产 Objective-C 实现，用临时中文及特殊字符文件、文本/视频类型差异和私有剪贴板验证应用筛选、默认排序、去重、图标、目录限制、操作返回值和服务输入；不修改系统默认应用，也不访问真实 NAS。界面检查可用同一 `tests/file-menu-macos.m` 的 `--ui` 模式，验证预览、共享选择/取消、其他应用选择/取消及系统服务执行；实际发送共享内容需另行明确授权。

本地构建默认使用 ad-hoc 签名，没有 Apple 开发者签名与公证。公开分发前需配置签名及公证。直接在本机构建运行不需要开发者账号。需要 Finder 显示简介时，系统可能请求自动化权限。

本地更新应先退出客户端并备份旧应用，再将新构建替换到固定的安装位置（例如 `~/Applications/NAS Find.app`），从安装位置重新启动。构建目录与安装目录中的副本使用相同 bundle ID，共用设置和钥匙串凭据，不应交替运行来验证连接。ad-hoc 重建会改变代码签名哈希；macOS 可能残留旧进程的局域网授权或应用注册信息，出现“权限开关已开启、浏览器能访问 NAS，但客户端仍连接失败”的情况。先确认地址和端口确实可达，检查“系统设置 → 隐私与安全性 → 局域网”中的客户端授权，再退出所有客户端副本，更新安装版并重新注册、启动。不要为此清除连接设置、钥匙串或 NAS 索引。

需要刷新应用注册时，使用实际安装路径；以下示例适用于安装在当前用户 Applications 目录的应用：

```sh
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$HOME/Applications/NAS Find.app"
open "$HOME/Applications/NAS Find.app"
```

在退出客户端后，可显式导入被忽略的连接文件：

```sh
"src-tauri/target/release/bundle/macos/NAS Find.app/Contents/MacOS/nas-find-desktop" --import-connection /absolute/path/to/access.json
```

连接文件的 `client_config` 在原有 `server`、`share` 字段外增加 `mount_path`（例如 `/Volumes/files`）；不要将实际账号、密码或地址打包到应用。

## 验证

在 Linux 仓库根目录，用实际安装的 plocate 和 updatedb 路径运行：

```sh
PLOCATE_BIN=/path/to/plocate \
UPDATEDB_BIN=/path/to/updatedb.plocate \
python3 -m unittest discover -s tests -v
```

两端前端测试执行 `npm test`，Windows Rust 测试执行 `build.ps1 test`，macOS 执行 `./build.sh test`。Mac 的忽略测试可用明确的 `NAS_FIND_ACCESS_FILE` 加 `cargo test --manifest-path src-tauri/Cargo.toml -- --ignored` 执行，包含真实 NAS/SMB 检查与可删除的钥匙串测试凭据。没有 Linux 工具环境时，Python 集成测试会跳过。

网页播放的独立 HTTP 测试位于 `tests/test_media.py`，不依赖 plocate。浏览器测试使用 Python 3、Node.js 22 及以上和测试机上的 FFmpeg 生成合成媒体，运行真实 HTTP 登录、文件读取和播放器；测试机的 FFmpeg 仅用于生成样本，产品运行不需要安装。执行：

```sh
npm ci --prefix tests/browser
cd tests/browser
npx playwright install chromium
npm test
# 使用本机已安装的 Chrome：
BROWSER_CHANNEL=chrome npm test
```

浏览器测试覆盖原生播放、画面与声音解码、FLV 跨缓冲区跳转和 Range 请求、188/192 字节 TS 封装、缓冲片段内跳转、加载适配库失败后的重试、超时与登录失效、关闭释放，以及手机横竖屏操作区。截图输出到被忽略的 `.local/media-preview/`。Docker 工作流同时运行网页播放检查；第三方播放脚本及许可说明见 `nasfind/static/vendor/README.md`。

音轨兼容的 HTTP 与进程测试位于 `tests/test_audio_compat.py`，需要 FFmpeg / ffprobe；缺少时明确跳过。覆盖真实 AAC 输出、转换前后视频帧一致、跳转后的片段时间戳、并发限制、取消回收及文件访问边界。浏览器测试还覆盖 AC-3 / E-AC-3 / DTS / TrueHD、双向跳转与暂停恢复。处理通过已验证的文件描述符读取原文件，源文件和源目录保持只读，不把用户路径拼入命令。

| 改动 | 重点验证 |
|---|---|
| 索引与监听 | 创建、移动、删除、无变化时不更新、溢出恢复、失败保留旧索引 |
| 查询与列表 | 名称 / 路径区别、分类、超过一页、末页、跨页选择、闲置保留、容量回收和会话隔离 |
| 批量操作 | 数量与顺序完整、特殊名称、大小上限、取消后没有半成品 |
| 原生操作 | 中文及空格路径、UNC / 映射盘 / SMB 挂载、挂载来源不匹配、单选与多选边界、错误提示 |
| 网页预览 | 原生与封装适配播放、画面和声音、缓冲内外跳转、关闭请求、下载、失败恢复、手机横竖屏 |
| 文档 | 相对链接、命令与当前代码是否一致、是否残留真实环境信息 |

真实部署验证使用明确授权的目标与自有测试数据。NAS 冒烟测试通过 `NAS_FIND_ACCESS_FILE` 读取私有连接文件中的 `client_config`；也可通过 `NAS_FIND_CLIENT_CONFIG` 指向独立的[客户端配置](../examples/client-config.json)。系统菜单测试另需 `NAS_MENU_TEST_PATH`，可用 `NAS_MENU_EXPECT_LABEL` 指定预期应用菜单文字，不假设已安装某个播放器。

## 配置与发布约定

各组件的环境配置入口：

| 位置 | 当前行为 |
|---|---|
| `nasfind/config.py` | 索引根目录与 UNC 根路径必填；默认只允许回环网段，特定目录排除默认为空，程序可按配置路径或 PATH 查找 |
| `desktop/src-tauri/src/config.rs` | 首次连接信息为空；已有保存配置照常读取，导入同一共享时保留映射盘偏好 |
| `deploy.py`、`scripts/deploy_remote.py` | SSH 目标与配置必填，检查已准备的依赖，执行测试和版本切换；默认保留现有有效配置，激活失败回滚 |
| 真实连接测试 | 从测试连接文件读取目标信息，可指定应出现的系统菜单 |

部署检查、首次配置、配置继承、显式更新和失败回滚由本地隔离测试覆盖。普通测试不连接真实 NAS，也不调用 systemd 修改宿主服务。

仓库内容按下面的边界维护：

| 进入公开仓库 | 只留在本地 |
|---|---|
| 程序源码、通用脚本、配置示例、服务模板 | 自己机器的实际部署配置、SSH 别名组合、一次性部署脚本 |
| 合成测试数据、经过整理的调研与验证记录 | 密码、私钥、访问令牌、私人文件清单与原始截图 |
| 确实需要维护的第三方源码补丁及原许可证 | 下载的软件包、编译工具、索引数据库、缓存、构建产物 |

配置示例放在 `examples/`，实际配置、个人脚本和下载的工具缓存放在被忽略的 `.local/`。需要随项目维护的第三方源码补丁放在 `vendor/`，并保留原许可证。

项目原创代码采用 [AGPL-3.0-only](../LICENSE)，第三方代码保留各自许可。发布构建产物时应附带许可说明并按要求提供对应源码；对外运行修改版网络服务时，应按 AGPL 提供源码获取入口。

发布前检查历史中的凭据和私人文件清单，公开示例使用通用路径和主机名。

不要提交 `.local/`、凭据、真实文件清单、日志、`node_modules/`、`target/` 或生成的共用前端副本。提交前检查暂存区，只包含本次修改；并行任务的改动保留原状。

## Android 文件访问与兼容性验证

Android 0.2 使用 `FileKind` 统一默认打开与文件图标分类。图片和文本在客户端查看；文档准备本地副本后直接发出 `ACTION_VIEW`，只有“打开方式”显式使用选择器。保存文件的系统选址在下载之前完成，路径清单仍须完整生成后选址，防止发布不完整清单。

`RemoteFileProvider` 通过 Android 8.0 起的 `StorageManager.openProxyFileDescriptor` 提供只读、可随机读取的媒体入口。授权只包含随机 URI，原始地址和登录会话保留在应用进程；`RangeReader` 以 256 KiB 块请求 HTTP Range，每个描述符最多保留 8 块；一次回调必须跨块循环，直到填满请求或遇到真实 EOF，不能把单个缓存块尾部当成短读返回。打开前验证一个小片段，服务忽略 Range、鉴权失败或网络故障会显示可重试的错误。入口元数据写入应用私有目录，使用当前登录会话指纹校验，记录不包含明文 Cookie。退出或更换登录会话清除入口；客户端重启后可恢复 7 天内且仍属于原会话的 URI。正在读取的描述符不因新建入口的内存缓存淘汰而被撤销；进程死亡造成的旧描述符中断仍需接收应用重开。

`/api/status` 的 `capabilities` 包含 `directory-browse` 时，Android 才启用逐级浏览。查询新增 `recursive` 布尔值，默认 `true` 保持旧客户端行为；`false` 在分页和选择之前限定直接子项。`/api/directories?scope=<相对目录>&offset=0` 从目录索引返回直接子文件夹，每页 200 项，不触碰源文件。文件信息的 `version` 用于区分本地缓存副本。

设备回归覆盖 `ClientFlowTest` 和 `RemoteFileTest`。后者通过真实文件描述符检查跳读、缓存上界、只读授权与撤销，并让 Android 播放器准备、播放和拖动合成 MP4。合成视频只在测试 APK 中，生成方式为 FFmpeg `testsrc2`（320×180、10 fps、30 秒、H.264、无音轨）。

另有显式真实媒体检查 `MediaHandoffProbe`，不会在默认测试中使用真实 NAS。先按照上面的只读 NAS 检查保存登录，再指定 `mediaExtension`（mp4/flv/avi）及实际已安装的 `mediaPackage` 运行该测试类。它打开该类型的第一个搜索结果，保留 45 秒供人工观察播放与拖动，截图仅存于设备私有的测试输出目录。该检查的“应用已打开”断言不能代替人工确认画面和进度；不要将截图、真实文件名或连接信息提交仓库。

原生 SSH 部署包包含 `docker/`，以便临时部署目录中的完整服务端测试可导入容器入口；这不会将原生部署切换为 Docker。

### 文件打开兼容性与选择入口

Android 官方 `ProxyFileDescriptorCallback.onRead` 要求：到达文件结尾之前返回完整请求长度。回归测试覆盖非对齐偏移、跨 256 KiB 缓存边界及真实系统文件描述符的字节一致性，也覆盖中途断流重试、取消、登录撤销及入口元数据恢复。`FileMime` 统一 Android 常见 MIME，`LocalCopies` 按 UTF-8 字节限制物理缓存文件名，避免中文长文件名叠加哈希后超过文件系统限制。

`FilePickerActivity` 单独处理 `GET_CONTENT` / `PICK`，复用搜索和连接 UI，但文件点击准备完整副本并返回 `RESULT_OK`。返回真实 MIME、`ClipData` 和只读授权，不授予写入或持久化权限；遵守调用方 MIME 列表与 `EXTRA_LOCAL_ONLY`。当前单选，也不把普通 ContentProvider 冒充 SAF DocumentsProvider。设备测试中的 `TestPickActivity` 使用独立 APK/UID 调用选择器并读取返回文件，验证授权跨越 Activity 结束仍有效。

实现参考与取舍：

- [Android onRead 契约](https://developer.android.com/reference/android/os/ProxyFileDescriptorCallback#onRead(long,int,byte[]))：完整读取是接口要求。
- [Material Files 的 FileProvider](https://github.com/zhanghai/MaterialFiles/blob/fc1250038496ebf4d4c139f62d16f0071f2c995a/app/src/main/java/me/zhanghai/android/files/file/FileProvider.kt)：可寻址字节通道与完整回调读取；远程文件同样可以通过代理文件描述符提供。
- [Amaze 的文件打开实现](https://github.com/TeamAmaze/AmazeFileManager/blob/77afe92d0b6d0deeaddaf9b9cb63efce75c218c9/app/src/main/java/com/amaze/filemanager/filesystem/files/FileUtils.java)：SMB 媒体使用本地 HTTP Streamer，说明文件管理器可能采用不同的数据通路，不能仅凭播放器名称判断兼容性。
- [Fossify File Manager 的入口声明](https://github.com/FossifyOrg/File-Manager/blob/f79e8b5ebd1b6d7fcc6ad130b6e3410e0bc90efd/app/src/main/AndroidManifest.xml)：用选择 Activity 接入 `GET_CONTENT`；出现于选择来源列表并不必然意味着实现了 DocumentsProvider。

NAS Find 保留受控只读文件入口，修正其读取与生命周期行为，并提供显式完整副本备用操作；没有在本轮新增本地 HTTP 服务，也未修改 NAS 的文件访问协议。

针对具体用户样本，`MediaHandoffProbe` 还接受 `-e mediaSample file`：测试启动前将 `{"path":"media/sample.mkv","player":"org.videolan.vlc","holdSeconds":60}` 通过 adb stdin 写入调试包私有 `files/media-probe.json`。用例读取后删除输入文件，逐字节比较非对齐跨块读取，再交给指定播放器观察。音频允许退回调用方后后台播放，以实际 MediaSession 播放状态确认持续播放；视频则同时检查播放器仍在前台。所有真实路径、截图和播放会话输出只保留在忽略的本地验证目录，不提交仓库。

### 多共享索引与协议

单共享保留原来的 `Engine`、状态目录与相对路径。配置 `sources` 后使用 `Sources` 组合多个独立引擎，各自监听、发布索引和保留失败前快照；公共查询仅消费索引，结果路径增加稳定的 `<id>/` 前缀。文件访问在去掉来源前缀后交给原有 `Scope.open`，继续使用目录描述符和符号链接边界检查。

查询开始先固定所有所选源的数据库硬链接，再写入同一个 SQLite 查询快照。任一所选源缺少首次索引或查询失败时，查询不能标记完整，也不能复制或导出。查询结束、取消或失败均关闭进程、SQLite 连接并释放硬链接。`tests/test_sources.py` 覆盖跨源同名文件、分页、CSV、来源范围、安全边界、索引缺失及 Linux 独立更新/失败保留；不具备 plocate 环境时，真实索引测试跳过，合成索引字节测试仍运行真实 SQLite、分页与导出流程。

多共享状态声明协议 2、最低客户端协议 2 与 `multiple-sources` 能力；单共享继续声明协议 1。桌面和 Android 支持协议 1/2，旧客户端连接多共享时提示升级，防止桌面沿用单共享前缀打开错误路径。网页/桌面按共享筛选；Android 复用目录浏览协议，将来源前缀作为顶层目录。
