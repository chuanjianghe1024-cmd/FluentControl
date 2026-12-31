# 开发、验证与发布

社区贡献入口见 [CONTRIBUTING.md](../CONTRIBUTING.md)，Actions 分层、稳定检查名称、act 用法和未来强制评审切换见[维护手册](maintaining.md)。

## 开发环境

Windows x64、.NET 8 SDK、Windows SDK、WinUI 构建组件（可通过 Visual Studio 2022 安装）。安装器工具通过仓库 `.config/dotnet-tools.json` 恢复，使用 WiX 7.0.0，并恢复/加载同一精确版本的 UI 扩展。所有者已于 2026-10-13 明确接受 WiX 7 OSMF EULA；构建脚本会执行接受命令。详见 [WiX 工具链策略](wix-toolchain.md)。项目结构、开发规范、当前进度与详细计划统一见 [agent.md](../agent.md)；[AGENTS.md](../AGENTS.md) 保留为自动发现入口。本页维护完整操作命令与测试副作用。

```powershell
dotnet build src/FluentControl/FluentControl.csproj -c Debug -p:Platform=x64
dotnet run --project src/FluentControl/FluentControl.csproj -p:Platform=x64
dotnet run --project tests/FluentControl.Tests -c Release
```

桌面应用和 MSI 不使用 Node.js。Actions 官方组件自身使用的 Node 运行时不属于应用依赖。网站在独立的 FluentControl-Web 仓库构建。

### 桌面登录与配置分享验证

下列检查使用模拟设备和测试数据。第一条测试登录回调、30 天无活动过期、临时目录中的凭据加密和重启恢复、并发续期、撤销与配置交换。编译 Release x64 后，第二条检查常规设置、社区浏览、取消导入、选择上传内容和默认私有草稿，不访问正式账户或写入显示器。

```powershell
dotnet run --project tests/FluentControl.Tests -c Release -- --desktop-only
.\src\FluentControl\bin\x64\Release\net8.0-windows10.0.19041.0\win-x64\FluentControl.exe --ui-test --community-only
```

配套网站更新后，用测试账户分别验证浏览器允许和取消、切回窗口、私有草稿隔离与退出。在网页「登录设备」中撤销测试桌面登录，确认原凭据不能访问或续期。确认导入只更新本机配置库。用不含个人信息的预设验证公开分享链接。

## 本地生成 MSI 与现代 Setup

现代 Win11 风格入口、运行时边界与双包发布规则见[现代安装器](modern-installer.md)。独立 Setup 前端目标为 .NET Framework 4.8，构建机器需具备 4.8 targeting pack（Visual Studio 安装器可添加；Windows CI 已提供）。最终用户使用 Windows 自带 Framework，主应用仍自包含 .NET 8。以下 MSI 向导描述仍适用于单独运行 MSI；Setup 使用显式“启动”按钮、独立主题和八语言界面。

选择未发布的新版本号；下面以首发版本展示命令，不能用重新编译的文件覆盖已发布附件。更换依赖后先清理专用 `publish` 输出目录，避免旧依赖残留。

```powershell
$releaseVersion = '0.3.33'
dotnet publish src/FluentControl/FluentControl.csproj -c Release -p:PublishProfile=Installer -p:Platform=x64 -p:Version=$releaseVersion -o publish
./scripts/Build-Msi.ps1 -Version $releaseVersion
./scripts/Build-Setup.ps1 -Version $releaseVersion
```

输出为 `artifacts/installer/FluentControl-<版本>-x64.msi`，内部包含压缩 CAB 和离线运行库。保留 PRI/XAML，不做未经验证的 DLL 删除或反射裁剪。真实签名流程见 [code-signing.md](code-signing.md)。

安装向导的“安装选项”页支持输入或浏览本地安装目录，以及“随 Windows 启动”；新安装默认不启用自启动，已有启动项在升级时预选。完成页默认勾选“立即启动”，仅在安装成功且点击“完成”后执行；取消勾选、静默安装、修复、卸载或需要重启时均不启动。自启动复用应用设置里的当前用户 `FluentControl.lnk`，参数为 `--background`；应用关闭自启动后，修复或升级不能按过期安装标记重新开启。

默认目录仍为 `%LOCALAPPDATA%\Programs\FluentControl`。升级从 HKCU 安装登记读取原目录并锁定，静默命令也不能迁移已有组件；需要换目录时先卸载再重新安装，个人配置保留。新安装可使用 `msiexec /i FluentControl-<版本>-x64.msi INSTALLFOLDER="D:\Apps\FluentControl" START_WITH_WINDOWS=1`；`START_WITH_WINDOWS=0` 表示明确关闭，省略则沿用实际启动项状态。目录须可由当前用户写入，不因此要求管理员权限。

安装、升级或卸载前，请从托盘菜单退出 FluentControl；关闭主窗口仅会隐藏到托盘。安装包设置 `MSIRESTARTMANAGERCONTROL=Disable`，不使用 Restart Manager 关闭或重启其他程序；保留标准 `FilesInUse` 对话框、真实文件锁与必要的重启提示。这是包级设置，不修改 Windows 策略，也不跳过 `InstallValidate`。收到真实文件占用提示时，退出对应程序后重试；静默部署方必须处理返回码 3010，不能视为所有文件都已立即替换。

## 验证范围

```powershell
./scripts/Test-Startup.ps1
./scripts/Test-Startup.ps1 -UiTest
```

启动测试针对 `publish` 目录；`-UiTest` 使用模拟设备进行界面回归。真实显示器测试应记录型号、固件、线缆/转接方式、DDC/CI/HDR/ECO 状态，并对照 OSD 核验。能力和当前值的缓存行为、异常屏幕隔离、同屏请求顺序属于读取优化的关键回归。

窗口尺寸使用 XAML 逻辑像素，经目标窗口 DPI 换算后调用 `ResizeClient`；跨屏弹窗先定位到目标显示器，再读取该窗口 DPI，工作区使用 Win32 的绝对坐标。纯逻辑测试覆盖 4K 的 100%–200% 缩放、负坐标副屏及受限工作区；WinUI 回归检查当前测试屏幕 DPI 下的原生客户区尺寸、长识别名称换行和文字边界。虚拟运行器不能代替实体 4K / 150% 及混合 DPI 双屏拖动验证，不能把计算测试描述成这些硬件场景已实测。

以下命令只用于可丢弃的 Windows 测试环境：

```powershell
dotnet run --project tests/FluentControl.Tests -c Release -- --native
./scripts/Test-Msi.ps1 -Version $releaseVersion
```

`--native` 短暂修改并恢复鼠标设置。MSI 测试会实际安装、升级、启动、检查托盘和单实例、卸载并核对个人数据保留。安装向导回归通过 UI Automation 操作实际 MSI，覆盖浏览中文/空格目录、返回导航、升级锁定目录与自启动预选/取消、完成后启动及取消启动，并保存选项页和完成页截图；还覆盖静默安装不启动和应用关闭自启动后修复不重开。Windows build 工作流完成这些检查后才上传安装包。无 Windows/实体设备环境的检查不能替代这些验证。

安装回归还会保持一个独立测试窗口运行：它加载安装目录外的同名运行库，安装、升级和卸载不能关闭它。另一个测试窗口加载安装目录内的运行库：升级时未变更的运行库应保留，不能先由旧 MSI 删除后重装；卸载确实需要删除该文件时，必须产生标准占用提示，取消后产品、文件和进程完整保留，释放文件后再继续验证。旧版测试 MSI 移除新属性，以覆盖从仍启用 Restart Manager 的旧安装包升级。测试夹具只在 CI 临时目录编译，不随产品发布；它不能代替用户机器上 PowerToys、输入法等具体进程的复现日志。

主要升级安排在 `afterInstallExecute`：先注册新版本对稳定组件的引用，再在同一个可回滚事务中移除旧产品。严格保留每个安装路径对应的组件 GUID、HKCU keypath 和目录，不能为新版本重生成组件身份。这样旧 MSI 不会再次删除仍被新版使用的未变更运行库；真实被更新或删除的文件仍受 Windows Installer 占用规则约束。

## 发布已通过的构建

正式 Release 复用已通过验收的 MSI 和可选 Setup EXE，不为发布再编译一次。两者必须来自同一个成功构建，详见[双包清单](modern-installer.md#正式发布)。发布工作流为 `Publish release`，仅在主分支发布清单或发布脚本发生变化、或手动运行时执行。

1. 在 `Windows build` 选择已成功完成的主分支构建，读取版本、提交 SHA、run ID、artifact ID、ZIP 摘要和 MSI 摘要/大小。
2. 写好 `docs/releases/v<版本>.md`，更新 CHANGELOG 与 README 下载入口。
3. 更新 `.github/release.json`，填写确切构建及文件信息。提交清单就是请求发布该版本，不能填写尚未验证的产物。
4. 工作流校验构建来源、成功状态、产物归属、ZIP 和 MSI 摘要，创建草稿并上传 MSI 与 `SHA256SUMS.txt`；核对附件后转为正式 Latest Release。
5. 检查 Release、标签目标与下载附件。标签指向原构建源码，主分支随后更新的文档不改变安装包来源。

工作流只在官方仓库 main 执行，fork 中跳过发布。工作流仅使用本仓库 `GITHUB_TOKEN` 的 `actions: read` 与 `contents: write` 权限，无需个人访问令牌。已发布版本只验证、不改写；失败草稿可重试，但已有同名不同内容的附件会阻止发布。不要移动发布标签、覆盖附件或把哈希校验描述为代码签名。

发布脚本的本地验证不访问 GitHub、不发布内容：

```bash
python3 scripts/publish-release.py --validate-only
python3 -m unittest discover -s tests/release -v
```


## DDC 通信辅助进程

`FluentControl.DdcHost` 是独立 .NET 8 x64 控制台项目，构建/发布由主项目引用并复制到同一目录。发布包括它的 exe、dll、deps.json 和 runtimeconfig.json，复用安装包中已有的自包含 .NET 运行时。`Build-Msi.ps1` 检查这些文件；配置代码签名时辅助 exe/dll 同样签名。

Windows 发布目录验证：`./scripts/Test-DdcHost.ps1`。它只发送一个未打开句柄的读取请求，验证离线启动、IPC 和退出，不改动显示器。逻辑测试中的 `--ddc-fixture` 是隔离进程故障注入入口，仅在测试可执行文件中存在，不随应用发布。实机 USB/HID 调试参考 [usb-hid-adaptation.md](usb-hid-adaptation.md)。


### Snap 预览发布

预览和正式版本共用[版本计划](release-plan.md)及[批次记录](release-batches.json)。本地验收后取得负责人确认，并在更新日志、计划和双语特性说明中填写完整标签。清单的离线检查只核对格式，实际发布时还要与当月已发布的 GitHub 版本核对。

预览使用 `.github/preview-release.json`，结构与正式版清单相同，但必须有 `"prerelease": true`。
版本仍填写安装包的数字版本 `0.3.<run_number>`；标签自动追加 `-snap`，说明放在
`docs/releases/previews/v<版本>-snap.md`。只有完整通过 main Windows 构建、UI、MSI、Setup
检查的确切附件才能发布。来源提交、run/artifact ID、ZIP 与文件摘要和大小均需填写并核验。

```sh
python3 scripts/publish-release.py --manifest .github/preview-release.json --validate-only
```

提交此清单后由 `Publish release` 工作流发布，标记 Pre-release 且不设置 Latest。
正式版 `.github/release.json` 和软件内稳定更新入口保持独立。重跑只验证已有发布，
不会替换附件、移动标签或将预览升级成正式版；下一次预览用新的构建版本。
此处 Snap 表示 Windows 快照预览，并非 Linux Snap 软件包。


### SDK 更新与 MSI 文件版本 / SDK upgrades and MSI file versions

WinUI 2.6.5 的 Microsoft.InteractiveExperiences.Projection.dll 和 Microsoft.WinUI.dll 文件版本低于已装正式版的同名文件；仅更新 NuGet 包会被 MSI 的较高文件版本规则跳过，造成混合 payload。Build-Msi 仅为这两个已确认发生版本回退的 DLL 设置 CompanionFile=ApplicationExe，使其随经过验证的应用版本更新。其余文件保留普通 MSI 版本规则，避免强制替换正被映射且内容未变的运行时。组件 GUID、HKCU keypath、升级顺序和用户配置位置不变。

验证保留 Test-Msi.ps1 的不可变正式版升级、全文件 SHA-256 对比、无关应用存活和卸载检查，不能放宽哈希断言。依据：[Windows Installer companion files](https://learn.microsoft.com/en-us/windows/win32/msi/companion-files) 与 [WiX File schema](https://docs.firegiant.com/wix/schema/wxs/file/)。

Only the two WinUI DLLs with confirmed version resets follow the versioned application EXE through MSI companion-file semantics. Other files retain normal MSI versioning, including mapped, unchanged runtimes. This avoids retaining older SDK-family DLLs whose numeric file versions happen to be higher. Stable component identities and HKCU keypaths remain unchanged. The immutable-release upgrade test still checks every installed payload hash, unrelated applications, personal configuration and uninstall behavior.
