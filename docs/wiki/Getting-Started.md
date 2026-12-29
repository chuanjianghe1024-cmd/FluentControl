# 安装与入门 · Getting started

[返回目录 / Home](Home.md)

## 中文

### 安装

正式版 v0.3.135 推荐使用 `FluentControl-<版本>-x64-Setup.exe`：Win11 风格、明暗主题、八种语言，完整离线安装包约 53.6 MB。前端复用 Windows 自带运行时。同版本打开可修复或卸载，单独 MSI 继续提供。

1. 在 [Releases](https://github.com/chuanjianghe1024-cmd/FluentControl/releases/latest) 下载最新正式版 `FluentControl-<版本>-x64-Setup.exe`，也可选择单独 MSI。主要面向 Windows 11 x64；安装包包含离线运行库。
2. 新安装可选择自己有写入权限的本地目录。默认位置是 `%LOCALAPPDATA%\Programs\FluentControl`，采用当前用户安装，无需管理员权限。
3. 按需勾选“随 Windows 启动”。新安装默认关闭；升级时参考实际启动项，不会因为以前安装过就强制开启。
4. Setup 成功后点击“启动 FluentControl”打开应用，或直接关闭。单独 MSI 使用完成页的启动选项；静默安装不会自动打开程序。

正式安装包目前未做代码签名，Windows 可能显示“发布者未知”。请从项目 Release 下载，可对照附件 `SHA256SUMS.txt` 核验文件；校验值不是发布者签名。

### 第一次调节

1. 在外接显示器的实体菜单中确认 **DDC/CI** 已开启；没有该选项时查看型号手册。先用正常的视频连接测试。
2. 打开 FC，等待设备读取。亮度、对比度可以先出现，高级项目随后补齐。
3. 用识别功能确认屏幕，再起“左屏”“右屏”等别名。M1/M2 是软件标签，不是型号。
4. 先单独调整一块屏幕，确认效果，再使用整体控制。读回失败或项目缺失时见[故障排查](Troubleshooting.md)。
5. 调整好后保存[总配置或型号预设](Profiles-and-Presets.md)。保存和启动本身不会自动应用其他配置。

### 界面主题（v0.3.135 已发布）

在 **设置 → 常规 → 应用主题** 选择“跟随系统 / 浅色 / 深色”。选择立即生效并保存，重新打开后继续使用；跟随系统时随 Windows 应用主题变化。桌面面板的“使用浅色文字”仍独立设置，方便匹配壁纸。

### 更新与退出

- **设置 → 关于与更新**：手动检查 GitHub 正式 Release，下载并校验后，由你选择退出并安装。启动时不自动检查或安装。
- 手动运行 Setup 或 MSI 前，从托盘彻底退出旧版；普通关闭窗口默认隐藏到托盘。新版内置更新优先使用 Setup，旧版可能仍下载 MSI。
- 升级沿用并锁定原安装目录；若要迁移目录，先卸载再安装。升级与卸载保留个人配置。
- 开机启动可在安装向导或应用设置里调整，登录后在托盘运行。
- GitHub Actions 的测试包可能包含尚未正式发布的变化，日常使用优先选择 Release。

## English

### Install and set up

Stable v0.3.135 recommends `FluentControl-<version>-x64-Setup.exe`: a Fluent offline per-user installer with themes and eight languages in about 53.6 MB. It uses the Windows-provided frontend runtime. Reopening the same version offers repair/uninstall; standalone MSI remains available.

1. Download `FluentControl-<version>-x64-Setup.exe` (recommended), or standalone MSI, from the [latest stable release](https://github.com/chuanjianghe1024-cmd/FluentControl/releases/latest). FC primarily targets Windows 11 x64 and includes runtimes for offline installation.
2. A fresh installation lets you select a writable local folder. The default is `%LOCALAPPDATA%\Programs\FluentControl`; installation is per user without administrator privileges.
3. Choose whether to start with Windows. This is off by default for a fresh installation. After successful Setup installation, explicitly click Launch FluentControl or close the wizard. Standalone MSI retains its completion-page launch option.
4. Enable DDC/CI in the external monitor's physical menu where available. Let FC read devices, identify and name each screen, then test an individual adjustment before using linked controls.
5. Save the result as a [global profile or monitor preset](Profiles-and-Presets.md). Startup does not automatically apply the last profile.

The installer is currently unsigned. Use the official Release and optionally verify `SHA256SUMS.txt`; checksums do not constitute a publisher signature.

### App theme (released in v0.3.135)

Use **Settings → General → App theme** to choose System default, Light or Dark. Changes apply immediately and persist across restarts; System default follows the Windows app theme. The desktop panel’s Light text option remains separate for wallpaper contrast.

### Update and exit

Use **Settings → About & updates** to check stable releases on demand. After download and verification, choose when to exit and install. This version prefers Setup; older updaters may still download MSI. There is no automatic startup update check or installation.

Close normally to keep FC in the tray; exit from the tray before manually installing an update. Upgrades keep the original installation folder and personal settings. Uninstalling also retains settings; uninstall and reinstall to change the installation folder. The startup option can be changed in the installer or application settings. Prefer stable Releases over Actions test packages for everyday use.

## 光照订阅与历史记录 / Light subscriptions and history

### 旧版 RP2040 / Legacy RP2040

v0.3.135 的 RP2040 仍按[旧版光照接入指南](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/adaptive-presets.md)使用。该版支持 USB 和 HTTP 来源、0.2 秒至 24 小时采样设置及 64 MiB 本地轮换历史。添加来源后，自动亮度默认关闭。C3 开发版使用下方的 USB 认领流程。

For RP2040 on v0.3.135, use the [legacy setup guide](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/adaptive-presets.md). This release supports USB and HTTP sources, 0.2-second to 24-hour sampling and 64 MiB of rolling history. Automatic brightness stays off by default. C3 preview builds follow the USB steps below.

### C3 首次使用与二手交接 / C3 setup and resale

[USB 认领与转交指南](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-ownership.md)适用于配套开发版。全程可离线，暂时需要 USB 命令行工具。发现设备不会自动认领。

1. 退出 Thonny 和占用串口的程序。连接 USB 数据线，用 `ownership_usb.py` 的 `status` 查询实际串口上的完整设备编号和归属。
2. 自己的新板显示 `unclaimed` 时，核对编号后执行 `claim`。二手板先不要接入自己的 Wi-Fi。显示 `owned` 或 `clear required` 时，如果确定要转手，核对实物和完整编号，按指南确认 `clear`。**此操作会删除板上用户数据**。等待重启并确认 `unclaimed` 后再认领。自己已认领的板使用原凭据即可。
3. 在同一用户的 [Windows Gateway 管理页](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-gateway.md)配置 Wi-Fi、检查模块，回到 FC 自动调节页勾选光照信号。更换归属或读者授权后，取消旧订阅并重新勾选。其他网关由所有者单独授权，默认只看实时值，不要复制所有者文件。

The matching preview uses an offline [USB ownership tool](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-ownership.md). Finding a device does not claim it.

1. Close Thonny and other serial tools. Connect a USB data cable and run `ownership_usb.py` with `status` to read the full device ID and ownership state on the actual port.
2. For a new `unclaimed` board, verify the ID and run `claim`. Keep a used board off your Wi-Fi. If it reports `owned` or `clear required` and you intend to transfer it, check the physical board and full ID before confirming `clear`. **This erases user data on the board.** Wait for reboot, confirm `unclaimed` and claim it. If the board is already yours, use the existing credential.
3. Open the [Windows Gateway manager](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-gateway.md) under the same Windows account to set up Wi-Fi and check modules. Select light readings under automatic adjustment in FC. After replacing ownership or reader credentials, deselect and reselect the signal. Issue separate grants for additional Gateways. They default to live reads only. Keep the owner file private.


### 离线历史 / Offline history

[离线历史与可选同步](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-history.md)支持 C3 采样时间、Windows / Linux / NAS 本地记录，以及手机和 S3 分别授权直传。默认不上传，网站未部署。

[Offline history and optional sync](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-history.md) adds C3 observation time, a local Windows, Linux or NAS journal and individual direct upload grants for phones and S3. Uploads are off by default. The site has not been deployed.

### 神牛 LE300Bi / Godox LE300Bi

配套 C3 或 S3-BOX-3 预览固件通过 USB 提供蓝牙。先使用本机适配器扫描和预览照度联动，保留原有 App 绑定。见[验证步骤](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-godox.md)。

Use the local [USB adapter](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-godox.md) to scan and preview lighting changes. Keep existing app bindings. Physical testing is pending.

### S3 桌面助手 / S3 desktop assistant

ESP32-S3-BOX-3 开发预览可以独立查看 C3 读数，也可以挂载到上级网关。在 FC 中勾选上级提供的光照信号。见[模块、USB 工具和挂载步骤](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-terminal.md)。

The BOX-3 preview reads C3 sensors locally or connects to a parent Gateway. Select the published light signal in FC. See the [setup and validation guide](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-terminal.md).

### C3 硬件模块 / C3 hardware modules

开发预览。完成认领后，用 USB 接入配套 C3，在 Windows Gateway 选择设备 → 硬件模块 → 安装或试读。光照预设保留 ambient-01。见[接线与示例](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-hardware-modules.md)。

Preview builds support USB module installation and diagnostics in Windows Gateway. Claim a compatible C3, open 硬件模块 and follow the [wiring and validation guide](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-hardware-modules.md).

### 可选常驻网关 / Optional always-on Gateway

开发版 FC 默认使用自带的本机 Gateway，无需其他设备或 Docker。NAS / 树莓派上的 Linux 网关可选；[部署与功能边界](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-gateway-host.md)。

The FC preview defaults to its bundled local Gateway. An optional Linux/Docker Gateway can collect continuously on a compatible NAS or Raspberry Pi. This is development work pending release and physical acceptance; see the deployment guide above.

### 网关管理页 / Gateway manager

开发版中，“打开 FCS 设备管理”会打开当前选中的本机或远程网关。Windows/Linux 共用设备目录和详情；Linux 使用独立的 `manager.token` 登录，可扫描或手动登记局域网设备。FC/HA 的 `gateway.token` 保持只读。Linux 仍不支持 USB 配网、设备插件安装和重装；这些操作使用 Windows 网关。详见[管理与部署](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-gateway-host.md)。

Development builds open the selected local or remote Gateway manager. Windows/Linux share the device UI; Linux uses a separate management token for LAN discovery and registration. FC/HA reader credentials remain read-only, and USB management/recovery remain Windows-only.

### 设备树与授权访问 / Device tree and authorized access

以下操作需要兼容的开发版和配套固件，尚未完成实机验收。

1. **只有一块 C3** 时，可在授权的本机 Gateway 中离线查看读数，无需部署网站。新固件不再提供匿名读数网页。检测到 Wi-Fi 断开或重连时，板上读数会清空，归属保持不变。原主机和云端的已有记录需要原用户另行管理。
2. **使用 FC** 时，打开 FCS 设备管理，选择网关本身查看 CPU、内存和订阅数量。扫描设备，点选设备名称，再点“读取传感器与能力”。支持时可按需读取节点健康。通过“编辑名称和位置”填入“家 / 书房”，切换到“按位置”即可找到设备。返回 FC 自动调节页勾选光照信号。详见[网关与设备树](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-gateway-tree.md)。
3. **多处设备**可通过[只读挂载](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-gateway-mounts.md)接入。每个来源独立授权。上级离线时下级状态未知，请先检查上级。位置分组不会改变权限。需要操作时另行配置[父网关控制与接替顺序](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-mount-v2.md)。
4. **网站配对**默认关闭，需要常开的授权客户端和配套网站，公共站点尚未上线。上传可能延迟。分享光照仅提供只读访问。唤醒电脑、修改采样需在本机分别允许，并由所有者逐次验证。详见[可选网站连接](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-cloud-link.md)。

These steps require matching preview builds and firmware. Hardware acceptance is pending.

1. **One C3**. Use an authorized local Gateway to read it offline without a website. Current firmware has no anonymous readings page. Detected Wi-Fi disconnects and reconnects clear on-board readings and keep ownership intact. Existing host and cloud records remain with the original user.
2. **With FC** — open FCS device management. Select the Gateway for process CPU, memory and subscription counts. Scan, select a device, then read sensors and capabilities. Read node health if available. Save a location such as `Home / Study` and switch to the location view. In FC, select the light signal for adaptive brightness. See the [device tree guide](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-gateway-tree.md).
3. **Multiple sites** — use [read-only mounts](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-gateway-mounts.md) with separate grants per source. If descendants show unknown status, check the parent first. Moving a device between locations does not change permissions. [Single-controller grants](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-mount-v2.md) are optional.
4. **Optional website** — the [website link](https://github.com/chuanjianghe1024-cmd/FluentControl/blob/main/docs/fcs-cloud-link.md) is off by default. It needs an always-on client and a compatible account site, which has not launched publicly. Uploads may lag. Sharing light readings gives read access only. Each wake or sampling command requires local permission and fresh owner verification.
