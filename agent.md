# FluentControl 项目结构、开发规范与计划

## 通用网络节点（未发布）

Windows Gateway 与独立 Host 共用 `FcsNetworkListener.cs` 和 `FcsNetworkNodes.cs`。[接入规范和示例](docs/fcs-network-nodes.md)允许设备或外部驱动通过一条 TLS 连接声明任意合规信号和操作。配置只登记节点身份及是否允许操作。读数沿用 `ext-net-<id>/main/<signal>` 和现有订阅。管理页通过 `network.controls` 和 `network.invoke` 发起操作。保留原有 C3 授权、只读适配器和 FC/HA 读取权限。回执与读数分开，断线或超时不重试。新增能力不自动进入云端、脚本或 MCP。

回归入口为 `tests/FluentControl.FcsAdapters.Tests`、`tests/fcs-manager/ui.cjs` 与 `tests/fcs-adapters/network_integration.py`。实机验收需在真实局域网验证证书、断线、操作回执和设备实际状态。

面向开发者的[接入指南](docs/fcs-integration.md)串联设备、适配器、订阅和动作插件。构建 Release 版 FcsHost 后分别运行 `python -B examples/network-nodes/demo.py`、`python -B examples/gateway-plugins/verify.py`。设备插件用 `python -B examples/c3-plugins/verify.py`，可加 `--firmware` 指向可信的配套固件源码。协议或样例变更时同步更新命令、能力声明和验收读数。

## Windows 账户和配置分享（未发布）

入口在 `MainWindow.Community.cs` 和「设置 → 常规」。`DesktopSession` 处理默认浏览器登录、本机回调和 30 天滚动续期。`DesktopCredentialStore` 按 Windows 当前用户加密保存续期凭据，`DesktopExchange` 处理社区、个人配置和私有适配报告。登录不自动同步，只有确认选中的内容才会上传。自填下载地址不附带账号凭据。

配套 FCW 需先依次应用迁移 009 和 010，再发布网站和桌面版。[离线检查](docs/development.md#桌面登录与配置分享验证)和隔离库联调已覆盖回调、预览与取消、草稿隔离、公开下载、重启恢复、并发续期和网站远程退出。仍需正式环境验证登录提供方、默认浏览器唤回以及已安装的 Windows 包。

## C3 无线首次使用与本机快速配对（2026-12-29，未发布）

先读 [认领与交接](docs/fcs-ownership.md)。带独立热点密码的空板可通电无线认领。Windows 本机管理页通过 `access.import` 向已发现设备核验签名的 `/v2/node`，只接受本机机主文件、禁止上传、不覆盖不同授权。USB 备用认领和交接走 FcsPairing、FcsUsb 与同一串口锁。不得自动认领、清空或通过网络重置。USB 清空保留每板独立的热点名称和密码，清除家庭 Wi-Fi 和机主密钥，空板配对密码为 10 位随机字符或兼容旧 32 位小写 hex。每次认领另生成网关热点和 20 位随机小写 hex 密码，默认关闭。签名 USB `ownership.gateway` 只由本机管理页显式触发，启停不回显密码，查看限时清除。新版 SSID 按完整板号校验，兼容旧 FCS-xxxxxx。手机配对配置不含设备密钥，FCW 接入工具另行启动。Linux Host、MCP、FC 订阅与刷写权限维持原边界。

同机 USB 清空或重装后，原机主文件仅允许通过空板的显式“USB 重新认领”替换。usb.probe 返回进程内绑定该旧文件的 reclaimPin，usb.claim 另需 RECLAIM 和完整板号。再次校验板号、空板、凭据一致性及新归属。仅读文件、自动扫描、普通认领、清空和 LAN 导入均不能替换旧授权。交接后重选订阅。实机验证待完成。

批量标签支持可选 `nameIndex`（0–65535，省略为 0），只参与首配名称，网关中段仍绑定实际归属。检查 `tests/FluentControl.FcsSubscriptions.Tests`、`node tests/fcs-manager/ui.cjs` 及 Windows 构建。真实出厂标签、USB 换板及清空、重启、撤权、多主机和手机扫码待实测。

## C3 归属隔离（2026-12-29，未发布）

以[认领与交接指南](docs/fcs-ownership.md)和[Gateway 说明](docs/fcs-gateway.md)为准。旧版本的 USB 免绑定、直接打开板上网页、FC 配网向导和匿名获取光照均不适用于当前 C3 预览。

- `tools/gateway-adapters/ownership_usb.py` 在明确选定的 USB 端口查询、认领、签发或撤销读者及确认清空。设备发现不能触发认领、重置或恢复。硬件编号、制造标记、归属 ID 与读者凭据分开处理。Wi-Fi 重连清板上缓存，转手须另行清空并重新认领。清空不影响旧主机数据库或已上传记录。
- Windows 与 Linux 复用 `FcsAccess.cs` 和 `FcsSubscriptions.cs`。物理 C3 使用 `access/<deviceId>.json`，必须校验设备回复中的归属、读者及权限。禁止认证失败后降级匿名读取。`storageAllowed` 允许持有所有者凭据或获准上传的读者落盘，`uploadAllowed` 控制导出，`controlAllowed` 仅属于所有者。旧订阅、历史、脚本、导出与共享不得仅按硬件编号继承。
- 跨进程控制物理 C3 时，`node.request` 同时传 `expectedOwnershipId` 和 `expectedReaderId`。Windows 在 USB 队列内及签名前再次核对，Linux 节点仍只读。OPC UA 的 C3 本地与挂载信号均按 `ownershipId`、`readerId` 绑定，NodeId 追加 `/scope/{ownershipId}/{readerId}`。脚本输入须显式绑定，WoL 要求控制权，HTTPS 要求上传许可。
- 维护检查包括 `dotnet run --project src/FluentControl.FcsHost -- --self-test`、`tests/FluentControl.FcsSubscriptions.Tests`、`tests/FluentControl.FcsOpcUa.Tests`、`python -m unittest discover -s tests/fcs-adapters -v` 及 Windows 构建。实机另验断网重连、读者撤销、离线转手、同 ID 更换归属后拒绝旧凭据和历史、USB 操作中途换授权。未部署网站。

## 离线历史（2026-12-29）

[离线历史与可选同步](docs/fcs-history.md)支持 C3 采样时间、Windows / Linux / NAS 本地记录，以及手机和 S3 分别授权直传。默认不上传，网站未部署。 校时用 clock_usb.py。独立进程 history_agent.py 维护 SQLite 与可选断点补传。配套 FCW 迁移 005，S3 为单路整分钟，手机只在前台传。继续验证断网、重启、校时、三端去重与配对撤销。

## 神牛 LE300Bi USB 桥（2026-12-29）

参见 [Gateway 实测指南](docs/fcs-godox.md)。板端固件由 FCS 仓库维护。主机在 tools/gateway-adapters 下复用 terminal_usb.UsbLink，godox_bridge 负责 USB 会话，godox_driver 对接固定版本的可选 Mesh 库，godox_usb 负责显式配网、预览和执行照度预设以及发布回读值。USB 独占，FC 只订阅，禁止把密钥、通用 BLE 写入或未确认的请求值加入订阅。安装 requirements-godox.txt 后运行 python -m unittest discover -s tests/fcs-adapters -v 可额外覆盖真实依赖的离线传输测试。尚需两种板型的配网、照度联动、面板对照和 Wi-Fi 共存实测。不要在已绑定的灯上自动重置或重新配网。

## 硬件路线调整（2026-10-29）

传感器节点与通用采集模块继续面向 ESP32-C3。2026-12-28 增加 ESP32-S3-BOX-3 桌面交互终端，使用单独的固件、I/O 清单与刷写流程。CH552 停止新增功能，仅保留已有源码、HEX、接线、测试资料与既有 USB 读取实现；不删除历史版本或旧设备配置。

CH552 不再安排 fcs-node/2、新版勾选订阅适配、插件、规则、Wi-Fi、HA 或 Gateway 恢复支持；旧固件配合原有兼容版本/工具使用，不承诺新版节点管理支持。此前审视清单中的“CH552 新订阅兼容适配”任务取消，不再作为 C3 发布阻塞项。保留已有检查用于防止误删或破坏，不新增 CH552 功能验收。C3 仍须完成恢复、长期运行、WoL 与联动的实机验收。

旧协议清理不得顺带删除保留的 CH552 实现、资料或现有读取路径。RP2040 既有内容也保留，新传感器主板选型以 C3 为准。

本文件是桌面仓库统一维护的工程与 AI 协作指南，适用于整个仓库。`AGENTS.md` 是自动发现入口；修改规则时只维护本文件。

先理解用户本次目标，检查工作区已有修改，再做必要的局部变更；保留用户工作。按当前用户授权范围提交或发布，不把此前的测试结论套用到新改动上。

## 项目边界

- C# / .NET 8 / WinUI 3 的 Windows x64 桌面程序，使用 Win32 DDC/CI、WASAPI 和系统设置接口。
- 桌面应用不依赖 Node.js。Actions 的 JavaScript action 运行时与应用技术栈无关。
- 分享网站位于独立的 `chuanjianghe1024-cmd/FluentControl-Web`；不要在这里重新引入 `web/`、前端依赖或网站构建。品牌域名为 `fctrl.app`。 网站源码仓库继续私有，本次不更改其可见性。
- FC 当前分支自许可切换提交起采用 PolyForm Noncommercial 1.0.0；这是 source-available 非商业许可，不是 OSI 批准的传统开源许可。历史 MIT 版本按原许可处理。
- 当前行为以代码与 CHANGELOG 为准。README 面向用户介绍产品；`docs/profile-library-design.md` 是后续设计备忘录，不代表其中所有内容已实现。

## 社区协作与 CI

- 按用户本次要求保留维护者直接推送 main 的能力；社区贡献走 PR。`CONTRIBUTING.md` 负责贡献入口，`docs/maintaining.md` 维护角色、CI 与未来规则切换步骤。
- `.github/rulesets/community-main.json` 仅为禁用的严格规则模板，不能自动应用或开启。未来经用户明确决定后，启用 PR、独立批准、讨论解决、必需检查；当前不得宣称分支保护已生效。CODEOWNERS 不等于强制审批，不授予访问权。
- 稳定必需检查候选名为 `Repository checks`、`Windows validation`。工作流保持每个 PR 都触发，文档跳过只在 job 内处理；最终门禁必须拒绝失败/取消，未知变更和比较失败走完整 Windows。
- PR CI 使用只读 token、不保留 checkout 凭据、不用 pull_request_target 执行贡献者代码；发布只在官方仓库 main 的独立流程进行。未来修改 job 名称须同步规则模板和验证器。
- Dependabot 仅提交依赖更新 PR，不自动合并或发布。不要为 fork CI 授予写 token、生产凭据或管理员令牌。

## 文档职责

- `README.md`：同页中英文产品简介、使用价值、主要功能、下载、兼容性、参考项目及产品方向；两种语言同步维护。
- `agent.md`：项目结构、开发约束、当前工程状态、详细任务和验收条件，是开发计划的统一入口。
- `AGENTS.md`：指向本文件，供 Codex 等工具自动发现，避免重复维护规则。
- `CHANGELOG.md` 与 `docs/releases/`：分别记录未发布变更和已发布版本，不把开发构建写成正式发布。
- `LICENSE`：当前分支自许可切换提交起采用 PolyForm Noncommercial 1.0.0；历史 MIT 授权不追溯撤销，详见 `docs/licensing-policy.md` 与 `LICENSE-MIT-LEGACY.md`。第三方依赖保留原许可，许可不适用于独立网站仓库。
- `docs/wiki/`：中英文用户手册及 Wiki 导航的维护源；同步流程、首次初始化和验证方法见 `docs/wiki-maintenance.md`。修改对应功能时同步用户说明，不能将已提交源文件等同于线上 Wiki 已发布。
- `docs/development.md`：完整构建、测试、安装与发布操作手册。
- `docs/monitor-profiles.md`、`docs/monitor-adapters.md`：文件格式、接口与型号适配协议；计划不能覆盖现行协议。
- `docs/profile-library-design.md`：配置组织与迁移的详细设计备忘录，实施状态以本文件和代码为准。
- `docs/fcs-platform-plan.md`：FCS 多传感器平台、Gateway、设备端代码插件、规则/事件、恢复策略、FC 集成与插件社区规划；规划不代表功能已实现。
- `docs/fcs-gateway.md`：已实现 Gateway 进程、USB/LAN IPC 的操作说明与未完成的独立安装边界。
- `docs/fcs-plugin-contract.md`：当前插件/规则/脚本首版的协议、权限、安装、恢复与执行限制。
- `docs/licensing-policy.md`：非商业许可迁移边界、历史 MIT 版本，以及软件许可与社区插件内容许可的分离。
- `docs/code-signing.md`：签名方案与实际执行条件。

README 保留产品层面的计划，详细实现步骤、模块路径和验收清单放在本文件或链接的工程文档。宣传文字不得把未上线服务、未经实机验证的型号或设计稿写成已可用功能。

## 仓库结构

| 路径 | 职责 |
| --- | --- |
| `src/FluentControl/` | WinUI 主窗口、桌面面板、每屏软件菜单及其他窗口 |
| `src/FluentControl.DdcHost/` | 每个逻辑显示连接的独立原生 DDC 通信进程，与主程序共用离线 .NET 运行时 |
| `src/FluentControl/Services/` | 硬件通信、能力解析、配置存储、分享、适配及本地化 |
| `src/FluentControl/Assets/` | 应用图标与品牌资源 |
| `src/FluentControl/Properties/PublishProfiles/` | 离线安装包的发布配置 |
| `tests/FluentControl.Tests/` | 控制逻辑、配置、适配与可选原生接口回归 |
| `tests/release/` | 发布脚本的离线验证 |
| `tests/ci/` | 变更分类、必需检查接线和社区资料验证 |
| `tests/wiki/` | Wiki 链接校验、同步及页面保留验证 |
| `scripts/` | 启动、MSI、发布与签名辅助脚本 |
| `installer/` | MSI 与 Burn 定义；`FluentControl.Setup/` 为独立 WPF UI 安装前端 |
| `.github/workflows/` | Windows 构建验收、独立正式发布及 Wiki 同步流程 |
| `.github/release.json` | 正式发布的确切构建、附件及校验信息 |
| `docs/` | 协议、操作手册、设计备忘录与发布说明 |

## 修改入口

以下应用路径均相对 `src/FluentControl/`。

| 范围 | 入口 |
| --- | --- |
| 启动、日志、单实例 | `App.xaml.cs`、`StartupLog.cs` |
| 主界面与初始化 | `MainWindow.xaml`、`MainWindow.xaml.cs` |
| 显示器界面、软件 OSD | `MainWindow.Monitors.cs`、`MainWindow.Osd.cs` |
| 型号配置库 | `MainWindow.Library.cs`、`Services/MonitorPresetLibrary.cs` |
| DPI 与识别提示 | `WindowPlacement.cs`、`MonitorIdentificationWindow.cs`、`Services/WindowGeometry.cs` |
| 场景、导入导出 | `MainWindow.Profiles.cs`、`MainWindow.Exchange.cs` |
| 设置、托盘、快捷键、主题 | `MainWindow.Features.cs`、`MainWindow.Theme.cs` |
| 设置导航、手动更新 | `MainWindow.Settings.cs`、`MainWindow.Updates.cs`、`Services/ReleaseUpdates.cs`；界面回归 `MainWindow.SettingsChecks.cs` |
| 桌面面板 | `DesktopPanelWindow.cs`、`Services/DesktopLayer.cs`、`TransparentBackdrop.cs` |
| 本地 OSD 配对 | `MainWindow.OsdPairing.cs`、`Services/OsdPairing.cs`、`Services/OsdCandidateDiscovery.cs`；界面回归 `MainWindow.OsdPairingChecks.cs` |
| 型号适配、只读采集 | `MainWindow.Adapters.cs`、`MainWindow.Adaptation.cs`、`Services/MonitorAdapters.cs`、`Services/MonitorDiagnostics.cs` |
| DDC/CI 与能力 | `Services/MonitorService.cs`、`Services/MonitorReadBatch.cs`、`Services/MonitorCapabilityCache.cs`、`Services/VcpCatalog.cs`、`Services/VcpDiscovery.cs` |
| 控制及联动 | `Services/ControlChannel.cs`、`Services/MonitorLinking.cs`、`Services/BrightnessMapping.cs` |
| 数据与分享 | `Services/UserState.cs`、`Services/ProfileUpdates.cs`、`Services/ProfileGroups.cs`、`Services/ProfileBundles.cs`、`Services/ProfileExchange.cs` |
| 名称、音频、鼠标、自启动 | `Services/MonitorNames.cs`、`Services/AudioService.cs`、`Services/MouseService.cs`、`Services/StartupService.cs` |
| 系统音量与输入 | `MainWindow.Audio.cs`、`Services/SystemAudioControls.cs`；原生后端为 `Services/AudioService.cs` |
| 本地化 | `Services/Strings.cs`、`Services/Locales.json` |
| 模拟设备与原生界面回归 | `Services/UiTestData.cs`、`MainWindow.Regression.cs`、`MainWindow.Features.cs` |

验证与打包位于仓库根目录的 `tests/FluentControl.Tests/`、`scripts/`、`installer/` 和 `.github/workflows/`。

## 硬件控制约束

1. 常规功能发现只能读取，不以写入、重置或电源切换探测支持情况。按用户 2026-10-12 明确要求，本地 OSD 配对会从本次有效能力声明自动列出未知代码（包括 E0 以下未定义代码）：声明了值则列出这些值；未声明值则提供明确标为试验值的 0–5 及用户自填值。必须逐次由用户点击试发，再按实际效果绑定；生成列表、选择代码、导入和打开窗口都不写入。已知标准功能、重置和信息项单独分类，不能当作未知导航候选。手工具体指令及来源入口保留；禁止自动扫描、穷举或把事件读值转换成写命令。
2. 同一物理屏幕的读取保持顺序，当前最多两台不同屏幕并行。所有任务结束后才能释放物理句柄；主程序不持有物理句柄；DDC 辅助进程拥有并顺序使用句柄。通信超时中止该进程并永久失效旧客户端，不能用超时返回后任由原生调用继续运行并从别的线程销毁其句柄。
3. 能力缓存仅保存经过校验的能力元数据，不保存句柄或当前控制值。键包含设备实例/连接身份，不能仅按型号复用；保留失效回退和强制重新检测。
4. 保留刷新与写入的生命周期保护，旧队列不能写入已替换或已释放的设备。某台失败不能阻止其他设备；准确报告部分完成、跳过和失败。
5. 联动取已连接设备能力的并集，不因型号不同拆成多个整体滑块。每个值只写到支持它的目标，UI 标明部分支持。
6. 连续值按真实范围转换，离散值必须校验允许选项，读取到的值不一定可重放。`0x72` 是 Gamma，`0x8A` 是饱和度；Gamma 不能当普通百分比，静音/OSD 操作保留其他字节。
7. 输入、电源、重置和按键锁保留确认。场景不存重置、电源和按键锁；输入切换最后执行。不宣称 VCP 支持等于厂商所有模式可控。
8. 色温预设 `0x14` 和场景模式 `0xDC` 保留有限次数的写后回读。只重读、不重复写入；不一致时显示原始请求值和实际值，保留硬件回读结果，不伪造成功或按猜测交换编码。
9. FC 软件菜单、原厂 OSD 启用状态和原厂菜单导航是三种不同能力。未声明但可读的 `0xCA` 仅展示只读状态，不授予写入权限；无已验证的型号指令时仍显示适配状态。Windows 音频端点音量与显示器 DDC/CI 音量分别处理，不按设备名称猜测绑定。
10. OSD `0xCA` 的选择器是可重复发送的指令入口，不能用上次读数选中当前指令；完成、失败或取消后清空选择。写成功后读回失败须说明“已发送，状态未确认”，不伪造硬件状态，也不自动重复写入；常规入口写前读取失败仍阻止覆盖其他按键字段。独立配对窗口可由用户明确选择沿用当前会话已经成功读取的高字节；不从磁盘或其他屏幕继承，关闭窗口即失效，并记录这一选择。启用 OSD 是否弹出原厂菜单由型号固件决定，不能据此推断完整导航能力。
11. 色温、颜色预设及场景模式也采用独立的重复选择入口，真实读回值单独展示。写入后读回失败将该通道标为未确认；不保存旧值到新的总配置快照或型号预设，合并更新保留已有配置字段。成功读回后解除未确认；不一致仍保留真实值，不猜测编码。

## 数据和界面约束

- 系统色温见 `Services/SystemColor.cs` / `MainWindow.SystemColor.cs` / `docs/system-color-temperature.md`：SDR 兼容接口，不能与 DDC 色温、实测 CCT 或 ICC 校色混同。HDR/ACM/复制输出/未知状态禁写；每次写前重定位、捕获原曲线、先落盘恢复记录，再单次写和回读。外部曲线变化不得抢写或被旧恢复覆盖。正常退出在关窗前等待恢复；崩溃恢复由用户显式触发。仅本机总配置保存独立 `display-color/` 键，不进入型号预设和分享。无启动自动应用、定时写入或私有 Night Light 注册表操作。
- Windows HDR 通过 `Services/DisplayHdr.cs` 和 `MainWindow.Hdr.cs` 独立控制，与 DDC 能力分离。以精确目标接口路径匹配，写前重解析；Windows 11 24H2 使用 HDR 专用请求，不能把广色域/ACM 当 HDR。切换走 `gate` / `generation`，单次写入和有限只读回读，随后刷新重建 DDC 连接；不自动重放旧参数，不加入场景、预设或启动动作。详见 `docs/windows-hdr.md`。

- 保存场景按字段合并：离线屏幕、暂不可读/不可写项、别名和亮度映射不能因为本次枚举缺失而丢失。涉及结构迁移时保留旧格式读取并设计备份/恢复。
- 分享协议见 `docs/monitor-profiles.md`：v1 兼容、v2 批量、UTF-8 可读 Unicode、严格大小及数量限制。公共配置不含本机路径、序列号、设备实例、音频/鼠标身份、命令或动态脚本；导入不直接操作硬件。
- 应用/型号/品牌筛选组合必须匹配同一场景，型号与品牌匹配同一屏幕，避免跨目标拼接结果。
- 保持 WinUI/Windows 11 风格、主题一致性及紧凑布局。用户可见文字经 `Strings.T/F` 本地化，维护八种语言相同键和占位符；不要翻译用户名称或硬件名称。
- 桌面面板锁定时不激活或升层、不写入设备；双击必须立即解锁并激活到普通窗口前台，不能依赖第三次点击或永久置顶；失焦/Esc 锁定。桌面恢复任务不得覆盖更晚的解锁操作，Win+D 后解锁也必须保持前台。原生测试检查真实点击、前台句柄、Z 序及恢复定时器；拖动、缩放、透明度与最小尺寸提示布局同样需要验证。
- 不修改系统默认音频路由，不为自启动索取管理员权限，不关闭系统防护。凭据、私钥和用户数据不能提交仓库。
- 更新仅由用户点击触发，固定官方仓库的最新正式 Release；数字版本比较，不能降级或采用草稿/预发布。Setup EXE / MSI 必须匹配官方附件 URL、大小和 SHA-256，下载与安装前分别验证；失败/取消清理临时文件，不自动安装或关闭应用。安装调用优先使用经过验证的官方离线 Setup EXE，旧 Release 兼容 MSI；Setup 存在但资料无效时不得静默降级，先保存状态并等待待写入操作，关闭时取消网络任务。
- 设置子菜单独立滚动、保留当前分类。刷新、切语言或切分类不能丢失更新请求状态，不重复发请求；更新文案同步八种语言。网络回归使用可注入的 HttpClient，不执行模拟安装包。

## 构建与验证

在 Windows 上使用 .NET 8 SDK、Windows SDK 和 WinUI 构建组件。完整命令及测试副作用见 `docs/development.md`。

```powershell
dotnet build src/FluentControl/FluentControl.csproj -c Debug -p:Platform=x64
dotnet run --project src/FluentControl/FluentControl.csproj -p:Platform=x64
dotnet run --project tests/FluentControl.Tests -c Release
dotnet build src/FluentControl/FluentControl.csproj -c Release -p:Platform=x64
```

- 按变更选择有意义的回归：硬件逻辑用模拟读写验证真实边界，UI 用 `Test-Startup.ps1 -UiTest`，安装变更用 `Test-Msi.ps1`。
- `--native` 会短暂修改并恢复鼠标设置；MSI 测试会实际安装、升级、卸载程序，只在可丢弃的 Windows 测试环境运行。不要在用户日常系统上顺手执行安装测试。
- Linux 或无显示器环境可做静态/纯逻辑验证，但不能声称通过 WinUI、MSI 或实体 DDC/CI 验证。记录实际运行的检查及未覆盖项。
- 文档修改不必增加镜像实现的测试；发布自动化需验证来源、摘要、不覆盖既有发布与重试行为。

## 打包与发布

- 2026-12-31 的通用节点预览是最后一次直接上线。后续先定[版本计划](docs/release-plan.md)，功能在分支开发，跨仓库每自然月合计最多集中上线两批。每个候选功能先在本地验真，记录实际结果并取得负责人确认。缺少验收、确认、更新日志或特性说明的功能顺延。不要把推送源码、CI 通过或网站自动构建当作发布许可。

- 保留 WinUI XAML/PRI、嵌入本地化资源和必要反射支持；不能为缩包随意删除 DLL 或启用未经验证的裁剪。更改依赖后使用干净 publish 目录。
- MSI 使用 WiX 7（所有者已于 2026-10-13 接受对应 OSMF EULA；未来主版本需重新审查）、当前用户安装、稳定 UpgradeCode/组件身份和既有数据目录。publish 与 MSI 使用同一个版本号；不要破坏升级或删除用户配置。
- 安装向导允许新安装选择目录；升级从 HKCU 登记恢复并锁定原目录，不能移动共享的稳定组件。开机启动复用应用的当前用户 `FluentControl.lnk` 与 `--background`，以实际启动项预选，不按旧安装标记恢复；新安装默认关闭。MSI 完成页的立即启动只由成功后的“完成”按钮触发，Setup 由独立“启动”按钮触发，静默、修复、卸载、取消及需要重启时不能启动。回归入口 `tests/installer/InstallerWizardFixture.cs` / `scripts/Test-Msi.ps1`。
- 现代安装前端见 `docs/modern-installer.md`：独立 .NET Framework 4.8 WPF UI + WiX 7 Burn，使用 Windows 自带 Framework，离线包含原 MSI，主应用仍为自包含 .NET 8。前端禁止重复打包运行时，未压缩前端上限 20 MiB、EXE 相对 MSI 的额外体积上限 12 MiB；Burn high 压缩，记录逐文件体积。保留当前用户范围、MSI 组件身份和原目录；不将 WPF 依赖加入主程序。UI 文字使用安装器自己的 `Strings.T/F` 与八语言资源；目录选择使用系统 Common Item Dialog。取消等待 Burn 回滚，关闭不强杀进程，3010 不启动应用或自动重启。Windows 验收包含真实 CLR、目录选择/取消及固定旧 .NET 8 Bundle 跨运行时升级。
- `.github/workflows/build.yml` 先完成全部 Windows、MSI 与 Setup 检查再分别上传 MSI/EXE；版本为 `0.3.<run_number>`。
- 正式发布通过 `.github/release.json` 指定成功构建及确切安装包，可选 setup 对象必须与 MSI 来自同一个 main 构建，工作流校验来源和 SHA-256 后发布。标签指向该安装包的源码提交，不因文档更新改指向其他构建。
- Snap 预览使用独立 `.github/preview-release.json`（`prerelease: true`）及 `docs/releases/previews/v<版本>-snap.md`，标签为 `v<版本>-snap`；同样只提升完整成功 main 构建的确切附件，不设为 Latest，不改变正式版更新通道。
- 已发布标签和附件不能移动或替换；修复用新版本。签名状态如实记录，域名、Manufacturer 和文件摘要不等于 Authenticode 签名。
- `docs/releases/v<版本>.md` 是对应 Release 正文的维护入口，采用同页中英文，突出用户收益、功能变化、升级和实际限制；不要把后续开发构建的修复追记为旧安装包的能力。标题首行为 `# FluentControl v<版本>`，链接使用绝对地址。
- 修改发布说明会触发发布工作流：先验证既有发布，再用 `scripts/publish-release.py --sync-notes` 同步已发布正式版本的正文。同步只发送 `body`，核对前后标签、标题、发布状态、附件身份与摘要；未发布版本跳过，不因补写说明创建新 Release。

交付说明清楚写出改了什么、验证结果、提交/Release 链接和实际限制；尚未通过的 CI 或未部署的服务不能写成完成。


## 型号适配包

协议与操作流程见 `docs/monitor-adapters.md`。适配包与用户分享配置分离，固定官方 HTTPS 源、严格纯数据结构、完整型号和固件版本匹配；读取失败不授予写权限。只有显式安装的已审核包可提供已验证的私有原厂菜单指令，执行保留确认，不参与总配置、分享或聚合。不从未知私有码探测或采集差异猜测可写指令。报告仅供研究，不能自动发布为适配包。

## 本地 OSD 配对实验

用户授权范围：离线测试、确认、映射、遥控与本地文件交换。上传不是前置条件，不自动访问网站。协议见 `docs/osd-pairing.md`。新的 `fluentcontrol.osd-pairing` 格式与场景、型号适配包独立，不修改既有数据兼容约束。

- 默认三条 `0xCA` 候选；第三条按 MCCS 版本或明确能力值开放，每次二次确认。原厂菜单是否弹出由用户观察；传输成功和回读成功分别记录。
- 候选优先来自本次有效能力声明中的未知代码；代码和值的声明与用户选择的试验值必须区分并随记录保存。每次发送与遥控重放校验当前会话声明，不能用旧文件代替。也支持明确安装的型号适配包、精确匹配的本地文件或手工输入。远程操作只使用本机用户确认产生的绑定，不与总配置、聚合或快捷键混用。
- 导入不下发指令、不导入可执行绑定，保留来源试验记录并要求当前屏幕重新验证；相同型号的两台连接不自动共享本机绑定。
- `0x02 / 0x52 / 0x03` 采集仅在用户点击后短时运行，不写应答；`0x03` 是事件报告，不能当作通用按键注入。没有取值列表的已声明未知代码提供单次试验入口，来源自动记为当前能力声明，参数标为用户选择的试验值；不宣称是已支持的方向键。
- 操作共用生命周期 gate；关闭/刷新取消排队操作并等待在途原生调用完成；保存已完成写入的证据。单个文件限 4 MiB；512 条候选、512 次试验、64 个会话、32 次事件采集，重新配对前本地归档。
- 本机记录默认不含原始能力串与设备实例；导出原始串需要显式勾选。连接/HDR/环境说明为用户填写；不能宣称已在实体 HKC 或 HWV 显示器上验证。

## 当前交互与持久化约定

- 显示器、音频、鼠标并行初始化；显示器读取按前述同屏顺序和最多两屏并发执行。先发布仅含亮度/对比度的实时结果，再逐屏补齐高级功能，每屏之间释放 gate；能力缓存有效期 7 天、最多 32 个条目；“重新检测”绕过缓存。当前值始终从设备读取。
- 总配置保存全部设备快照；型号预设用于单屏复用。总配置保留来源引用和独立参数副本，不能因预设后续编辑或删除而改变。库视图合并已连接型号与已有预设型号，不为展示空分组创建伪预设。
- 声音页面只显示「音量」「输入」两个逻辑控制，不显示或选择具体音频设备，不合并默认通话设备。原生后端每次操作解析 `Role.Console` 的 Render/Capture 默认端点；同等处理物理和虚拟端点，不修改系统路由。设备及音量通知只排队，200ms 合并后在生命周期门控内读取，禁止在 COM 回调中读写、注销或释放端点。
- 音频配置键固定为 `audio/system-output/volume`、`audio/system-input/volume`，保存前刷新真实音量与静音；不可用项不写入快照，更新总配置时保留已存值。旧端点音量数据留存但不执行，缺少系统控制快照时提示更新配置。旧桌面音频选项备份到 `.before-system-audio-v1.bak` 后迁移为两个系统项，不能从不透明端点 ID 猜测方向。
- 启动不自动应用上次配置。导入仅保存，用户选择应用时才写入设备；应用标签目前用于筛选，不自动监控进程或切换场景。
- 桌面面板不透明度为 10%–85%，默认 30%；整体与单独模式各自保留控制项，离线选择不丢失。自动尺寸的可见行数上限为 1–16，更多内容滚动查看。
- 关闭主窗口默认隐藏到托盘；彻底退出在托盘菜单中。单实例重复启动唤起已有窗口。自启动默认关闭，使用当前用户启动目录快捷方式；便携版迁移后需更新路径。
- 默认快捷键：`Ctrl+Alt+Shift+Space` 打开主面板，`Ctrl+Alt+Shift+←/→` 跨组切换配置，`Ctrl+Alt+Shift+↓` 隐藏主面板。可以整体关闭，冲突需要反馈。
- 窗口按目标屏幕 DPI 换算逻辑尺寸；识别提示长名称换行并增高。普通状态提示约 4 秒、警告约 8 秒后消失，切页清除。

| 数据 | 当前路径 |
| --- | --- |
| 程序安装 | 默认 `%LOCALAPPDATA%\Programs\FluentControl`，新安装可自定义；升级使用 HKCU 记录的原目录 |
| 设置和总配置、型号预设 | `%LOCALAPPDATA%\FluentControl\user-state.json` |
| 屏幕名称 | `%LOCALAPPDATA%\FluentControl\monitor-names.json` |
| 能力缓存 | `%LOCALAPPDATA%\FluentControl\monitor-capabilities.json` |
| DDC 中断恢复标记 | `%LOCALAPPDATA%\FluentControl\DdcRecovery\`，仅连接哈希与高级探测状态 |
| 本地 OSD 配对 | `%LOCALAPPDATA%\FluentControl\OsdPairings\`，型号/固件/能力指纹与连接身份的哈希文件名；重新配对时保留 archive 文件 |
| 诊断日志 | `%LOCALAPPDATA%\FluentControl\Logs\startup.log` |
| 型号库首次迁移备份 | `%LOCALAPPDATA%\FluentControl\user-state.json.before-model-library-v1.bak` |

升级与卸载保留个人数据。连接或驱动变化可能改变设备身份，不应据此静默丢弃旧配置。公开诊断与分享仍遵守隐私边界；用户实际上传的诊断文件不提交仓库。

## 开发状态与详细计划

状态基线：**2026-10-18**。这里只列工程进度与后续验收；不因条目写入计划就宣称已完成或已发布。

### 托盘菜单

- `TrayMenuWindow.cs` 使用 WinUI MenuFlyout 和独立透明工具窗口；主窗隐藏时也能显示，菜单关闭隐藏宿主、退出销毁。`ShellIntegration` 只负责通知与托盘坐标，命令仍走 ShellCommand。主题同步覆盖浅色、深色和自动主题，沿用现有八语言文案；回归入口 `MainWindow.TrayChecks.cs`。此变更及透明背景主题回调修复收入 v0.3.135，通过原生托盘明暗主题回归；不在 v0.3.129-snap 安装包中。

### 既有正式版 v0.3.135

- 本地光照订阅：`Services/LocalLightSensor.cs` 与自动调节设置支持 RP2040 VID 限定的串口发现、READ/PING 身份握手、持久设备绑定及 0.2 秒至 24 小时输入/滑块/预设。`LightHistory.cs` 保存本地 64 MiB 分段历史，按来源分页查看；记录开关与自动亮度独立。固件在 `tools/light-source/rp2040/main.py`，配套私有仓库 `FluentControl-Sensors`；不依赖运行中的 Python 桥接。v0.3.135 来源主干构建 #135 / `d7221cdfbca31a6a584da58aef250cb24d649021`，通过 Windows、MSI 与 Setup 自动化验收；实体传感器联动未验收，C3/CH552 固件和 FC 刷写未完成。

- Snap 预览 `v0.3.129-snap` 使用主干构建 #129 / `dece26a38d476a28b109f74f18146a2ef31da2fd`。Windows、模拟自动调节界面、MSI 与 Setup 验收通过；当时正式通道为 v0.3.118，现由 v0.3.135 收入上述功能；实体硬件未验收。

- 自动亮度与光照订阅：`AdaptivePresets.cs` 保存独立 lux/clock 曲线；`AdaptiveAutomation.cs` 提供统一 `fluentcontrol.light-sample` JSON、过滤和平滑及 NOAA 本地太阳公式。`MainWindow.Automation*.cs` 提供运行时和设置，默认关闭；用户明确启用后允许定时亮度及 FC 主题（不修改系统主题/Gamma），持久启用可在下次运行继续。共用 gate/generation，手动保持 10 分钟，网络失败暂停、屏幕写入失败需重新开启，HDR/未知状态不自动写。订阅是动态数据源，不是远程预设安装器；导入曲线不自动开启；用户配置的源码不执行。`tools/light-source/server.py` 是独立本机模拟接口。原生 RP2040 USB 订阅已接入；实体硬件联动、BLE 接入及学习未完成。详见 `docs/adaptive-presets.md`。

- `Services/SystemBrightness.cs` 通过系统 WMI COM 自动化提供内屏亮度，不增加运行时依赖；只读发现 `WmiMonitorBrightness` 与 `WmiMonitorBrightnessMethods`，按完整 PnP 路径与 WMI 实例后缀匹配，歧义/无有效档位不开放写入。刷新销毁控制器，旧闭包拒绝写入；操作共用现有 gate，写前确认活动连接并重读，选最近支持档位，单次写入后由通用通道回读。Windows 亮度 `VcpCode` 为空；复用 `brightness` 通道接入现有界面/联动/桌面/场景/预设，匹配成功的屏幕不启动 DDC 探测。原生 WMI 查询失败不影响其他 DDC 显示器。WinUI 模拟回归位于 `MainWindow.SystemBrightnessChecks.cs`。尚未实机验证，不新增传感器采集、自动亮度或低蓝光自动化。
- 用户计划：传感器组装后增加环境光自适应与本地偏好学习，参考追光护眼使用教程的交互，独立实现；具体边界见 [docs/adaptive-brightness-plan.md](docs/adaptive-brightness-plan.md)。已增加通用 HTTP 光照来源、模拟器与显式启用的自动调节；原生 RP2040 USB 订阅已接入；BLE、学习和实物联动验证仍待完成。

- 应用主题保存于 `AppSettings.Theme`（`system/light/dark`，旧设置和未知值回退到 `system`）；设置 → 常规可立即切换。将 `RequestedTheme` 设置在 `ShellRoot`，覆盖导航及启动界面，窗口标题和已打开的 FC 菜单同步；桌面面板保留独立文字偏好。
- 动态卡片、型号标记和识别背景经 `App.xaml` 的样式使用 `ThemeResource`；不要通过 `Application.Current.Resources` 一次性取出主题画刷并赋给动态控件。对话框显式继承宿主主题。原生主题回归在 `MainWindow.ThemeChecks.cs`，包含同一组设置卡片连续切换、文字对比度、已打开的 FC 菜单、持久化及恢复跟随系统。

### 已完成的基础

- `v0.3.118` 发布来源为主干构建 #118 / `1688c9aaeec388c363548316c5276aa1ce5c043e`；同一构建的 Setup（53,475,263 字节）与 MSI（50,696,405 字节）通过来源及摘要校验后发布。包含现代安装向导、前端运行时缩包、优先 Setup 的手动更新、v0.3.92 之后的显示控制修复与社区文档。完整 Windows/MSI/Setup 回归通过，实体显示器和混合 DPI 验收边界不变。详见 `docs/releases/v0.3.118.md`。

- `v0.3.92` 发布来源为主分支构建 #92 / `b9785f4766c254cd8d138ff17687e4bf29678303` 的确切 MSI，正式标签固定指向该源码。增加按屏 HDR 常驻限制提示；切换关闭并刷新后移除。完整产品变化见 `docs/releases/v0.3.92.md`。
- 正式版本 `v0.3.92`：每屏系统色温软件调整、原曲线恢复、本机总配置保存、持久恢复记录与外部曲线变更处理；仅已确认 SDR 独立输出，HDR/ACM 不走 legacy gamma。ICC/MHC2 未接入，实体 GPU/显示器效果待本机验证。
- 正式版本 `v0.3.92`：每屏 Windows HDR 开关及切换后重新检测，内外屏均按 Windows 能力报告；区分 HDR/WCG、策略限制与状态未确认。WMI 内屏亮度和 OEM 专有接口未接入，实体 HDR 切换待本机验证。另含分阶段显示基础控制与高级功能；按逻辑显示连接隔离的 DDC 辅助进程、8 秒 IPC 限时、高级扫描恢复标记和普通只读传输重试。机制与验证边界见 `docs/windows-hdr.md`、`docs/ddc-reliability.md`；USB/HID 仍仅在 `docs/usb-hid-adaptation.md` 中记录研究及实机步骤。
- 正式版本 `v0.3.92` 配对 v3：用户确认后可绑定自定义按钮/选项组；0–2000ms 发送等待、可关闭写后回读，试验保存实际策略；视频接口为用户手动记录。旧 v1/v2 可读，导入不激活任何自定义控件、不覆盖本机兼容设置；失败观察撤销该命令全部绑定。没有自动生成未知连续范围的滑块。

- 正式版本 `v0.3.75`：离线 OSD 配对、已声明未知指令自动候选与单次试发、用户观察绑定和本机遥控、完整 JSON 记录；包含 OSD、色温和场景模式重复选择及失败读回处理。发布复用构建 #75 / `cf780020086231155e1150987c6c3b845cb85d16` 的 MSI，配对界面用模拟显示器验证，不宣称已完成实体型号导航适配。
- 正式版本 `v0.3.67`：安装目录选择、开机启动选项、完成后立即启动；Windows 实际向导覆盖中文/空格目录与返回导航，升级保留目录/自启动并支持取消，修复尊重应用关闭自启动，卸载保留配置。测试使用 Unicode Shell Link API，不能用 WScript.Shell 的 ANSI 路径结果判定中文快捷方式损坏。
- 正式版本 `v0.3.60`：六个设置子菜单、手动检查官方 GitHub 正式版本、校验下载与用户选择后启动 MSI；README 品牌图、下载状态及问题反馈模板已完善。仓库 About / Social preview 设置需单独应用，不能与已提交素材混淆。
- 正式版本 `v0.3.57`：在 v0.3.50 的多屏控制、总配置、型号预设库、软件 OSD、适配框架及桌面快捷操作基础上，加入两个系统音频控制、通知同步与旧配置迁移，以及桌面双击立即前置。
- v0.3.50 之后的 OSD 状态展示、色温/场景模式回读校验和日志、无预设的已连接型号分组，以及 DDC/CI 音量说明也收入 v0.3.57；旧 Release 的附件和功能说明保持原版本边界。
- Windows CI 覆盖控制逻辑、原生接口、模拟设备界面、Win+D、托盘、MSI 安装/升级/卸载和配置保留。不能将这些结果写成真实 HKC、实体 4K / 150% 或混合 DPI 多屏已经验证。
- 在线型号查询与报告提交的客户端入口、配套网站的报告审核代码已开发；网站尚未部署，生产登录、数据库和域名接入仍未完成。本地导入导出不依赖它们。

### 下一步：硬件兼容性与实际体验

| 任务 | 相关入口 | 完成条件 |
| --- | --- | --- |
| HKC 色温和场景模式排查 | `Services/VcpDiscovery.cs`、`Services/ControlChannel.cs`、`Services/MonitorService.cs`、采集助手 | 对 P272U PRO / HKC2752 与 PG271U / HKC2701 分别记录固件、连接、HDR/节能状态、请求原始码、回读原始码和实体 OSD 结果；区分延迟、未接受与编码差异，再决定是否发布适配 |
| 原厂 OSD 遥控适配 | `Services/MonitorAdapters.cs`、`MainWindow.Adapters.cs`、`MainWindow.Osd.cs` | 先取得型号及固件的协议或实机证据；逐项确认打开、关闭、方向及确认动作，未验证的动作保持不可用；不能用其他品牌命令试写 HKC |
| USB/HID 通道研究 | 现有适配与设备识别边界；尚无通用 HID 适配实现 | 确认目标提供可用的 USB 控制接口、身份和协议后再设计传输层；保持 DDC 与 USB 能力独立，扩展协议前同步桌面、网站校验和测试 |
| 系统音量与虚拟线路实测 | `MainWindow.Audio.cs`、`Services/SystemAudioControls.cs`、`Services/AudioService.cs` | 验证切换默认输出/输入、Voicemeeter/NVIDIA Broadcast 等虚拟端点、外部静音、设备断开恢复和总配置重放；保持仅两个系统控制，不绑定显示器、不干预用户路由；真实虚拟音频驱动仍需本机验证 |
| 4K / 150% 与混合 DPI 实测 | `WindowPlacement.cs`、`MonitorIdentificationWindow.cs`、`DesktopPanelWindow.cs` | 在实体多屏验证主窗、软件 OSD、识别提示与桌面面板的换屏、文字、缩放和可点击区域；记录实测环境 |
| 安装占用问题复测 | `installer/`、`scripts/Test-Msi.ps1` | 用用户实际日志确认占用来源；保持当前用户安装、稳定组件、事务回滚及不关闭无关程序的行为 |

### 之后：上线分享与适配服务

工作在独立的 `FluentControl-Web` 仓库进行，桌面仓库只做必要的协议和入口接入。

1. 配置数据库、迁移、Hyperdrive、登录和 `fctrl.app` 域名，验证生产环境可访问后再更改 README 的上线状态。
2. 完成配置查询、认证提交、作者归属、适配报告私有队列、维护者审核及撤回的端到端验证。
3. 验证精确型号/固件匹配、无匹配项、网络失败、损坏包、撤回和离线已安装适配的行为；公共配置不能携带本机身份或可执行内容。
4. 实机验证过的适配才进入审核发布流程；报告数量、参数相似度或读取成功均不能替代写入证据。
5. 桌面端与网站分别报告构建、部署和可用状态；网站代码合并不等于服务上线。

### 后续迭代：设备、配置与自动化

| 方向 | 实施要点 | 验收重点 |
| --- | --- | --- |
| 热插拔与状态同步 | 增加设备变化处理与适度的读取刷新；使用现有生命周期门控 | 不释放仍在使用的句柄，不让旧请求覆盖新设备/新场景，不持续高频轮询 |
| 持久设备档案与离线绑定 | 参考配置库设计备忘录；先验证身份和离线合并，再考虑收藏夹与延后绑定 | 同型号换接口不能误换左右参数；模糊身份显式待认领；迁移有备份、失败回退及旧格式兼容 |
| 导入导出与社区更新 | 统一预览、批量操作、来源和版本差异处理 | 离线可保存；本地修改不被上游更新覆盖；下载不自动操作硬件 |
| 应用联动 | 明确前台应用规则、进入前快照和手动修改优先级 | 当前仅为计划；退出恢复与新场景不冲突，敏感指令不参与自动操作 |
| 定时调节与快捷操作 | 共用受控执行队列；考虑时区、工作日、睡眠恢复与节流 | 不与手动操作或应用规则相互覆盖，允许关闭并说明当前生效规则 |
| 内屏及更多硬件 | 评估 WMI 亮度和厂商 SDK，逐项验证能力 | 许可、实际接口和设备行为确认后再承诺支持，不从外接 DDC 能力推断内屏能力 |
| 代码签名 | 按 `docs/code-signing.md` 落实真实签名与验证 | 对已签名产物做验证；在此之前保持“未签名”的准确说明，不覆盖已发布附件 |

配置组织的详细数据设计见 [docs/profile-library-design.md](docs/profile-library-design.md)。其中的收藏夹、持久档案、统一绑定和桌面内嵌社区等属于后续设计；已实现的型号预设库与总配置快照按当前代码维护，不重复重做。

## 外部参考的使用方式

| 项目 | 适用参考 | 使用边界 |
| --- | --- | --- |
| [Twinkle Tray](https://github.com/xanderfrangos/twinkle-tray) | 分阶段检测、隔离进程、异常探测恢复和错误分类 | 独立 C# 实现，不引入 Electron；禁止照搬写入重试或将旧值缓存当成当前状态 |
| [ddcutil](https://github.com/rockowitz/ddcutil) / [UDF 文档](https://www.ddcutil.com/udf/) | 能力解析、用户定义功能、按型号覆盖选项 | 自定义定义不自动证明硬件支持写入 |
| [ddccontrol-db](https://github.com/ddccontrol/ddccontrol-db) | 独立型号描述库、贡献与校验流程 | 跨型号和跨固件不能直接继承写入权限 |
| [msigd](https://github.com/couriersud/msigd) | MSI USB/HID 协议、设备识别和型号差异 | MSI 协议不视为 HKC 协议，也不等同于通用原厂菜单导航 |
| [ddc-mode-switcher](https://github.com/Gunther-Schulz/ddc-mode-switcher) | ASUS XG27JCG 的 OSD 动作序列和执行后状态检查 | 项目记录的 `0x03` 行为属于该型号证据，不能把它推广成所有显示器的模拟按键接口 |
| [ddc-toolkit](https://github.com/andres-valencia/ddc-toolkit) | Lenovo R45w-30 的映射记录、单项实体调整前后对比方法 | 仅借鉴有证据的研究流程；常规发现保持只读；未知代码只能在用户明确点击的本地实验入口试发，不能自动生成已验证绑定 |

引用外部实现时记录来源、适用型号、固件和验证状态；引入代码或数据前核对对应版本的许可证。工程文档中的参考列表不代表运行时依赖或已经集成的功能。

## 仓库展示

仓库简介、主页、Topics 的期望值在 `.github/repository-metadata.json`；分享图与可编辑源在 `docs/assets/`，操作与实际应用边界见 `docs/repository-presentation.md`。提交素材不等于 GitHub About 或 Social preview 已生效，必须读取页面核验；网站未部署前下载主页使用正式 Release 链接，当前许可为 PolyForm Noncommercial 1.0.0；历史 MIT/PolyForm 授权保留；变更许可仍需用户授权，不承诺搜索排名。

### 旧版设备信号接入（v0.3.140 历史记录）

`MainWindow.SensorDevices.cs` / `DeviceSignals.cs` / `DeviceKeyStore.cs` / `DeviceLinkActivation.cs` 提供 USB 权限、设备能力、配网、签名 LAN 光照和链接激活。参考固件在 `tools/light-source/device-v1/`。该版本允许无绑定 USB 管理，LAN 只读。当前 C3 开发版改用 USB 认领和独立读者授权。状态机、凭据隔离、UI 与发布边界见 [设备规范](docs/device-signals.md)。BLE、热点配网、自动传输切换和实机验证未完成，不可宣传为完整无线接入。

### v0.3.140 发布记录

设备管理与认证局域网读取使用 Windows build #140 / `768fd670aab805833da8c28d9ee1a31bf3327e31`。Repository CI、Windows 编译、控制逻辑、现有 WinUI 回归及 MSI/Setup 验收通过；13 项固件状态机模拟测试通过。C3/RP2040 实体联调、BLE、SoftAP、OTA/FC 刷写、自动连接切换及多信号通用界面仍未完成，详见 docs/device-signals.md。该版本的 USB 管理无绑定要求，网络接口仅支持认证读取。

## 2026-10-26 插件与脚本开发版

C3 runtime 与容量/USB 安装/回滚/规则在 FCS 仓库；FC 新增 `MainWindow.NodePlugins.cs` 与 `FcsPluginClient.cs`。Gateway 的 `FcsScripts.cs` 与受限 AST worker 共用于 Windows/.NET 10 host，用户源码不可任意导入或访问 I/O；动作由宿主校验。代码插件不开放到 MCP，HTTP host 仍只读。Windows 脚本另需 Python 3.10+，发布目录必须带 `fcs-script-runner.py`。具体格式与验收边界见 docs/fcs-plugin-contract.md；实机 WoL 待验收。

## 2026-10-27 FCS 管理职责拆分（开发版）

Gateway `--manage` 自带本机浏览器管理页面（tools/fcs-manager），关闭 FC 后仍可运行。FC 自动调节页只读取 Gateway 清单、勾选订阅、选择信号和管理客户端历史，不做物理发现/配网/插件安装。FC 的 FCS 页面提供启动入口及远端网关设置。旧 Wi-Fi 向导保留测试代码，生产入口已迁出。

FcsRecovery 接受完整 frozen-mpy 恢复 ZIP，明确 COM + 清空确认，先校验包及实际 ESP32-C3/4MB，再独占 USB 擦除、写入、验证；不自动重试、不改 eFuse。发布构建通过固定上游 SHA 下载独立 esptool，用户不需安装 Python/Thonny。FCS 新固件将核心模块冻结，非加密/非插件沙箱；真实硬件验收尚需用户完成。Linux/Docker 只读 host 不开放这些本机管理接口。完整操作与限制见 docs/fcs-gateway.md。


### 身份验证恢复更新

FcsRecovery/worker.py 改为 fcs.recovery/2 + FCSID001 固定扇区验证，UI 先 inspect 再 start；实际读标识/擦除/写入保持同一串口连接。擦除范围不含身份区，无未知设备强刷入口；首装由 FCS Thonny 自定义 bin 与显式初始化脚本完成。75 项固件模拟测试和恢复拒绝/保留测试已有本地验证，新 Windows/固件构建与实机需分别验收。

## 2026-10-29：统一 Windows/Linux 管理体验（开发版）

两端嵌入同一份 manager.html/js，通过共享 FcsManagement 的 manager.capabilities 与脚本清单报告实际能力。Linux 新增带独立 manager.token 的管理登录、主动 LAN 发现、设备登记增改/移除；配置原子保存并即时生效。既有 gateway.token 保持 FC/HA 只读；Linux 不开放 USB、设备写入或刷写。FC 管理入口跟随当前网关，远程只打开验证后的根 URL，不传递读取令牌。操作与反向代理 Origin 设置见 [宿主说明](docs/fcs-gateway-host.md)。

验证包括宿主自检、真实 HTTP 权限/来源/配置持久化边界和两端共用页面回归；Windows 安装包与 Linux x64/arm64 CI 单独核对，实体 C3/NAS/Pi 仍须实测。CH552 保留旧内容，不扩展能力。


## 2026-11-02：OPC UA 开发预览

独立 `FluentControl.FcsOpcUa` 适配进程连接现有 Gateway，C3 继续 fcs-node/2。按配置只读导出有稳定 origin ID 的 Signal，支持 Browse/Read/Subscription 和一级挂载。仅 Basic256Sha256 SignAndEncrypt，应用证书须显式信任，无自动接受/USB 权限继承/递归共享。SourceTimestamp 为源 Gateway 接收时间，过期/断线保留 Bad 质量。

配置、跨平台构建与验收见 docs/fcs-opcua.md，回归项目 tests/FluentControl.FcsOpcUa.Tests。首版没有地图、多级路由、服务目录、逐用户 ACL、历史 UA、复杂类型或管理页入口，尚未捆绑 FC 安装包；第三方 SDK MIT 许可保留，正式发布仍需独立打包及硬件验证。


## 2026-11-05：Gateway 外部协议适配器预览

共享 FcsAdapters 管理显式虚拟资源（ext- 前缀，physical=false），Windows pipe/Linux HTTP 只读清单与 node.request 一致。loopback 生产者入口使用独立 token、固定授权目录、RAM 缓存、年龄/序号/进程重放检查；不向 LAN 开放写接口。Python worker 是可信进程，不属于受限脚本沙箱。SocketCAN 只监听，ROS 2 显式输入与遥测输出，C3 物理声明/协议不变。

配置、准备资料、权限分层和限制见 docs/fcs-adapters.md。CI 覆盖 Windows pipe、Linux vcan、ROS Jazzy 与 OPC UA 回归；实体 CAN、机器人、NAS/Pi 与 FC 联调仍待验收，不把开发预览宣传成稳定发行或硬实时控制。

## 2026-11-05：统一订阅与以太网 ROS 2

FcsSubscriptions 是 Windows/Linux 共用实时值入口；FC、脚本、ROS 导出、OPC UA 本地导出使用 subscriptions.read。每请求最多 16 信号/2 秒等待，10 秒租期；每进程 128 信号/32 设备/32 并发订阅；按设备复用读取、冻结序号不续鲜、质量变化唤醒、慢 USB 不阻塞缓存适配器。Linux 既有后台采集/历史独立，不能宣称无人订阅即停止全部采集。

协议边界和有线部署见 docs/fcs-subscriptions.md；ROS/DDS 与 OPC UA 保留独立适配，不引入 C3/FC 运行时依赖。需要配套升级客户端与 Gateway，无旧独立采集回退。CI 增加统一核心、HTTP/pipe 并发及跨容器以太网 DDS；实体网卡、交换机、SROS2/QoS、FC 联动与长期运行仍待用户验收。


## 2026-11-24 C3 无线接入桥预览

FCS 私有固件增加默认关闭的 bridge.configure/status/read 与 ESP-NOW/BTHome 接收。FC 仓库仅增加管理页 USB 配置与可信 Python c3_bridge_adapter，复用 kind=custom、固定 grant、RAM 新鲜度与 subscriptions.read；不改物理清单、不增加 FC 第二个设备管理入口。操作与限额见 docs/fcs-wireless-bridge.md；BTHome 明文来源不是认证身份，管理页暂为 JSON 配置，worker 不自动启停/打包，射频/恢复/持续运行待实测。

## 2026-12-28 S3 桌面助手预览

见 [S3 输入输出和接入协议](docs/fcs-terminal.md)。`terminal_usb.py` 仅对显式选择并通过能力检查的 BOX-3 配置。`terminal_gateway.py` 通过既有挂载采集器和订阅读取桥接，`terminal_assist.py` 只访问已配置的本机语音服务。避免向终端下发管理凭据、开放远程解除静音、自动转发回传读数或授予模型写权限。C3 恢复程序不处理 S3。运行 `python -m unittest discover -s tests/fcs-adapters -v`，另测真实硬件。

## 2026-12-28 C3 通用硬件模块开发预览

见 docs/fcs-hardware-modules.md、examples/fcs-modules。通过 Windows Gateway 显式 USB node.request 核对设备、操作目录和清单。安装只绑定板载驱动，禁止透传脚本或任意 GPIO。LAN 和 Linux 禁止 module.*，继续使用 sensors.list / data.read。FC 只消费光照订阅，不增加设备管理入口。修改预设时同步 FcsNode、管理页、tests/fcs-manager/modules.cjs 和固件契约。实机待验证。

## 2026-12-26 FCS 设备树与可选网站连接（未发布）

1. **网关目录。** Windows、Linux 共用 `FcsGatewayTree` 和 `tools/fcs-manager`。`gateway.snapshot` 读取已有主机缓存和进程指标，`gateway.label` 只修改本机标签。保持 `list`、`subscriptions.read` 和 FC 的勾选入口不变。Linux 管理请求须用独立管理凭据。接口与维护见[设备树](docs/fcs-gateway-tree.md)。
2. **C3 单板。** 最新配套固件关闭匿名读数入口，由获授权的客户端查询。FC 仓库只在节点声明支持时按需读取 `node.request` 的 `gateway.snapshot`，不将其加入定时采集。两种同名快照必须按操作层区分。USB 配网、插件与重装仍在 Windows。CH552 不新增能力。
3. **只读挂载。** `gateway_mount.py` 的导出与接收端分别授权，复用适配器 `kind=gateway` 与原有订阅。禁止再次导出 `ext-` 设备。[部署和撤销示例](docs/fcs-gateway-mounts.md)与 OPC UA 的独立挂载机制分开维护。
4. **配对与远程动作。** [网站连接程序](docs/fcs-cloud-link.md)由用户在主机上单独运行，绑定一个物理设备和一位所有者。上传和动作默认关闭。每次动作需本地允许并验证所有者的通行密钥断言。唤醒限定预设的本地目标，采样写入仅 Windows USB。配套账户网站独立维护，未上线。本仓库不包含网站代码、账户数据库或凭据。
5. **共享与分组。** 管理页支持接入树、多级挂载和位置分组，每个来源独立授权，根以下最多四层。网站预览按链接向指定账户只读分享最新有效光照、接收时间、别名、位置和在线状态。撤销由所有者执行。共享、位置与树的层级均不转授控制权限，云端读数允许延迟。

回归检查包括 `scripts/test-fcs-host.py`、`scripts/test-fcs-manager.py`、`tests/fcs-manager/`、`tests/fcs-adapters/test_gateway_mount.py` 和 `tests/fcs-adapters/test_cloud_link.py`。实机和发布验收须分别记录 C3 内存与采样、USB 修改与断连、WoL 是否真实开机、跨主机断网和撤权、NAS/Pi 常驻资源、真实浏览器所有者配对及跨账户拒绝。不要以 HTTP 环回、模拟凭据、构建或 CI 通过代替验收。

## 2026-12-26 直连父网关控制（开发预览）

[挂载与控制协议](docs/fcs-mount-v2.md)沿用只读数据通道。gateway_mount.py 可选加载 mount_control.py 和 mount_authority.py。每父控制密钥独立，子端使用一个本地 SQLite 仲裁实例，未授予动作时无控制接口。管理页只重排已获准父或暂停，策略文件由导出进程确认。动作 CLI 仅支持预设 WoL 和 Windows 直连 USB 采样，无递归授权、任意下发或自动部署。变更后运行 tests/fcs-adapters 全部单测、FluentControl.FcsAdapters.Tests、宿主权限及管理页树回归。跨主机、USB 及实际开机另验。
