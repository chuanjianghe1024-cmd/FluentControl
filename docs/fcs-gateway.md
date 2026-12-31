# FCS Gateway 开发预览 / FCS Gateway preview

自制设备、驱动和插件从[接入指南与可运行示例](fcs-integration.md)开始。已有 FCS 板子的用户按下方步骤认领。

For custom devices and plugins, start with the [integration labs](fcs-integration.md#english-quick-start). For an existing FCS board, follow the pairing steps below.

**配套新板通电后可无线认领，在本机 Gateway 导入授权，回到 FC 勾选订阅。** 设备出现在列表中只代表已发现。电脑、NAS 或手机接入同一个 Wi-Fi 也要单独获得授权。请先看[认领、增加读者与二手交接](fcs-ownership.md)。以下步骤需要配套的开发版固件和 Gateway，实机验收尚未完成。

**Claim a provisioned C3 wirelessly, import its grant in Gateway and select a subscription in FC.** Discovery alone gives no access. Each computer, NAS or phone needs its own grant, even on the same Wi-Fi network. Start with [ownership and transfer](fcs-ownership.md). These instructions require matching preview builds and await physical testing.

**接入其他设备 / Other devices** — 自制设备或驱动可以通过[通用网络节点接口](fcs-network-nodes.md)上报读数、接收操作，各自独立授权。Devices and drivers can publish readings and accept explicitly granted actions over a single TLS connection.

## 首次接入

1. 带独立标签的新板通电后，用系统相机扫机身 Wi-Fi 码或手动连接标签上的配对热点（示例 `FC-WU-DRW-NA`，兼容旧 `FCS-xxxxxx`），打开 `http://192.168.4.1`。核对板号，确认认领，保存私有机主 JSON 后配网。无需账户或 USB。
2. 电脑和板子接入同一局域网。在 FC 打开本机 FCS 设备管理 → C3 快速配对，选择文件并点“验证并导入本机”。若改用 USB，核对空板和端口后点“USB 确认认领到本机”。
3. 用同一个 Windows 用户启动 `FluentControl.FcsGateway.exe --manage`，或在 FC 打开“FCS 设备管理”。选择本机 Gateway 和对应设备，读取传感器清单，按需配置 Wi-Fi 或安装模块。回到 FC 自动调节页勾选可读的光照信号 `illuminance`（`lx`）。取消勾选只停止该订阅。
4. 使用另一台 Gateway 时，由所有者经 USB 单独签发读者文件。只把该文件交给获准的主机。不要复制所有者文件或整个数据目录。默认读者只看实时值，不能管理设备、持久化或上传。明确允许上传的读者仍没有 USB 控制权。

**可选网关热点。** 机主通过“C3 快速配对 → 网关热点”分别查看、启用或关闭本次归属专用的热点。默认关闭，最多 4 台，`192.168.8.1:8766` 只支持发现和授权读取。若与家庭网段冲突会暂停。详见[区分三个热点](fcs-ownership.md#区分三个热点)。

## First connection

1. Power on a new labelled board. Scan its Wi-Fi code or use its unique password to join the labelled network (e.g. `FC-WU-DRW-NA`, previously `FCS-xxxxxx`). Visit `http://192.168.4.1`, verify the ID, claim it, save the private owner JSON and set up Wi-Fi.
2. Connect the PC and board to the same LAN. Open FC’s local FCS manager, choose the owner file and select “验证并导入本机” under C3 quick pairing. Alternatively, verify the empty board and COM port and use the USB claim button.
3. Start `FluentControl.FcsGateway.exe --manage` under the same Windows account or open FCS device management in FC. Select the local Gateway and the device. Inspect sensors, configure Wi-Fi or install modules there. In FC, select a readable `illuminance` signal in `lx` under automatic adjustment. Clearing the checkbox only ends the subscription.
4. Issue a separate reader grant over USB for each additional Gateway. Transfer only that grant, keeping the owner file and data directory private. A default reader gets live values only. An upload-enabled reader can store and forward readings but still cannot control the board over USB.

**Optional gateway hotspot.** The owner may inspect, enable or disable a separate per-ownership network from the local Windows USB manager. Disabled by default, it supports up to four clients, discovery and signed reads on `192.168.8.1:8766`. There is no setup page or Internet sharing. A conflicting home subnet takes precedence and pauses the hotspot. The password is only displayed on request.

备用命令行方式需要 Python 和 `pyserial`。先关闭串口工具、FC 和 Gateway，替换实际端口和板号。仅在 `unclaimed` 时执行第二条。

For the optional Python and `pyserial` workflow, close other serial tools, FC and Gateway first. Replace the port and board ID. Only run the second command for an unclaimed board.

```powershell
python tools/gateway-adapters/ownership_usb.py --port COM7 status
python tools/gateway-adapters/ownership_usb.py --port COM7 --device c3-bh1750-0123456789ab claim
```

| 状态 / Status | 处理方式 / What to do |
| --- | --- |
| `unclaimed` | 核对实物后认领。Check the board and claim it. |
| `owned` | 自己的设备使用原凭据或让所有者签发读者授权。Use the existing credentials or request a new reader grant. |
| `clear required` | 旧配置缺少归属证明，须确认清空后再认领。Legacy settings require a confirmed wipe before a new claim. |

Windows 默认在 `%LOCALAPPDATA%\FluentControl\FcsGateway\access\<deviceId>.json` 读取凭据。设置 `FCS_DATA` 后，Gateway 使用该目录下的 `access`。Linux 宿主默认使用工作目录中的 `data/access`，部署时请显式指定同一 `FCS_DATA`，目录用 `0700`、文件用 `0600`。Linux USB 工具未设置环境变量时默认写到 `~/.fcs/access`，与宿主默认路径不同。不要把凭据粘贴到日志、工单或脚本。

Windows reads credentials from `%LOCALAPPDATA%\FluentControl\FcsGateway\access\<deviceId>.json` by default. Set `FCS_DATA` to use its `access` subdirectory instead. On Linux, configure the same explicit `FCS_DATA` for the host and tools. Their defaults differ (`data/access` under the host working directory and `~/.fcs/access` for the USB tool). Use directory mode `0700` and file mode `0600`. Keep credentials out of logs, issues and scripts.

## 重连与转手 / Reconnection and resale

- 固件检测到断网、重连或 IP 变化时清理板上采样与运行缓存，保留现有归属。切换 Wi-Fi、从 Gateway 移除设备或在 FC 取消订阅都不会转移所有权。
- 收到未清空的二手板时，**先不要配置新 Wi-Fi**。按[交接指南](fcs-ownership.md)在 USB 上核对实物和完整 ID，确认清空。无需旧账户，操作会删除板上用户数据。等待重启并再次确认 `unclaimed`，再认领和配网。新版保留每板固定热点名称和密码，清除家庭 Wi-Fi 和机主密钥。请在空板配对窗口内立即完成认领。旧机主知道热点密码时请在可信环境操作或使用 USB 配网。
- 旧主机或云端已保存的数据需要原用户另行管理。新用户不要继承旧主机目录、历史库或云链接。更换凭据后，在 FC 取消旧订阅并重新勾选，脚本和导出配置也要重新绑定。

- When firmware detects a disconnect, reconnect or IP change, it clears on-board readings and runtime caches while retaining ownership. Wi-Fi changes, removing a Gateway entry or unsubscribing in FC do not transfer ownership.
- **Keep a used board off your Wi-Fi until cleared.** Follow the [transfer guide](fcs-ownership.md) to verify the physical board and full ID over USB, then confirm erasure. This deletes user data on the board without requiring the previous account. Wait for reboot, verify `unclaimed`, claim and provision Wi-Fi. The board keeps its own setup network and password. The home Wi-Fi credentials and previous owner keys are erased. Claim the board immediately while its setup window is open. If a previous owner knows the hotspot password, use a trusted location or USB for setup.
- Existing host and cloud copies remain separate. Keep old data directories, history databases and cloud links with their original owner. After replacing a grant, deselect and reselect the signal in FC and rebind scripts and exports.

## 运行与管理 / Running Gateway

| 功能 / Feature | Windows x64 | Linux / NAS / Docker |
| --- | --- | --- |
| 进程 / Runtime | `src/FluentControl.FcsGateway`, .NET 8 | `src/FluentControl.FcsHost`, .NET 10 |
| 管理 / Manager | `FluentControl.FcsGateway.exe --manage` | [宿主说明 / Host setup](fcs-gateway-host.md), `manager.token` |
| 客户端 / Clients | 同用户命名管道 / same-user pipe `FluentControl.FcsGateway.v1` | FC / HA 使用只读 `gateway.token` / read-only token |
| 设备操作 / Devices | 授权 USB 管理、恢复及 LAN 读取 / authorized USB management, recovery and LAN reads | LAN 读取、登记和发现 / LAN reads, registration and discovery |

FC 预览安装包默认捆绑本机 Gateway，按需启动。Windows 便携构建 `FCS-Gateway-x64` 也可单独运行 `--serve`，无需网站账户。同一用户只能运行一个实例。关闭 FC 或管理页不会停止后台进程。切换版本、升级、卸载或使用独占串口工具前，先退出 FC，再运行 `--stop`。电脑休眠会暂停采集。独立 MSI 和常驻系统服务尚未提供。

Windows 管理页绑定临时回环端口，使用有时限的会话凭据并检查 Host 和 Origin。不要分享管理页链接。Linux 使用独立管理凭据登记设备，未开放远程 USB 写入或刷写。两端共用设备树与位置分组。网络设备访问使用经认证的 HTTP，读数仍以明文传输。仅用于可信网络，不要向公网开放 `8766`。

The Windows preview bundles Gateway and starts it on demand. The `FCS-Gateway-x64` portable build can also run with `--serve` without a website account. Only one instance runs per user. Closing FC or the dashboard leaves Gateway running. Exit FC and use `--stop` before switching versions, upgrading, uninstalling or using a separate serial tool. Sleep pauses collection. A standalone MSI and system service remain pending.

The Windows manager uses a temporary loopback port, an expiring session credential and Host/Origin checks. Keep the management link private. Linux uses separate management credentials for registration and has no remote USB writes or flashing. Both hosts share the device tree and location groups. Authenticated HTTP still carries cleartext readings. Restrict it to trusted networks and keep port `8766` off the internet.

## 开发接口 / Developer interfaces

- `list`、`discover` 和 `usb.discover` 根据硬件 ID 合并 USB 与 LAN。UDP `42735` 广播和自动候选串口的 `PING` 只用于发现。新版 C3 不提供匿名读数网页。`subscriptions.read` 返回有效性、时效、`ownershipId`、`readerId` 及 `storageAllowed`、`uploadAllowed`、`controlAllowed`。读取失败时不要把缓存当成实时值。
- `node.request` 在真实 C3 上可同时指定顶层 `expectedOwnershipId`、`expectedReaderId`，使过期控制请求在执行前失败。USB 管理要求所有者凭据。LAN 每次签名请求并校验响应，授权失败不会降级到匿名读取。USB 与 LAN 可分别用于同一台已授权设备。
- [插件与脚本](fcs-plugin-contract.md)由 Gateway 管理。脚本的 C3 输入须固定 `ownershipId` 和 `readerId`，WoL 要求控制权限，HTTPS 动作要求上传权限。Windows 脚本另需 Python 3.10+。可选 [OPC UA](fcs-opcua.md) 适配器未捆绑，C3 导出和挂载都要固定这两个 ID 并允许持久化和上传。

- `list`, `discover` and `usb.discover` merge USB and LAN by hardware ID. UDP port `42735` and USB `PING` only discover devices. Current C3 firmware has no anonymous readings page. `subscriptions.read` reports validity, freshness, `ownershipId`, `readerId`, `storageAllowed`, `uploadAllowed` and `controlAllowed`. Never present a failed read as a fresh cached value.
- A physical C3 `node.request` can supply both top-level fields `expectedOwnershipId` and `expectedReaderId` to reject a stale command before execution. USB management needs owner credentials. LAN requests and replies are authenticated with no fallback to anonymous reads.
- Gateway manages [plugins and scripts](fcs-plugin-contract.md). Pin C3 inputs to `ownershipId` and `readerId`. WoL requires control permission and HTTPS actions require upload permission. Windows scripts also need Python 3.10+. The optional [OPC UA adapter](fcs-opcua.md) requires both IDs and storage and upload permission for C3 exports and mounts.

## 固件损坏时恢复 / Firmware recovery

日常转手使用清空流程。固件损坏时，在 Windows 管理页选定实际 COM 口，先“验证 FCS 设备”，再确认清空和重装。只接受可信的 `fcs.recovery/2` ZIP。工具核对板型、4 MB 容量、芯片 MAC、`FCSID001` 制造标记及包摘要，在同一连接上擦除、写入、读回并保留 4 KiB 身份区。包摘要用于检查完整性。未知设备拒绝重装，不能仅凭 USB 型号或 ESP32-C3 型号判断。程序无法启动可按板型进入 BOOT。首次制作或制造标记丢失需要维护者使用指定 Thonny 流程。重装后重新认领。

Use the normal wipe for transfers. For damaged firmware, select the exact COM port in the Windows manager, verify the FCS board and confirm erasure before reinstalling. Use a trusted `fcs.recovery/2` ZIP. The bundled tool checks the board, 4 MB flash, factory MAC, `FCSID001` manufacturing marker and package digest. It erases, writes and reads back on one connection, preserving the 4 KiB identity sector. Unknown boards are refused. Use BOOT mode if needed. First enrollment or a lost marker requires a maintainer's Thonny workflow. Claim the board again after recovery.

## 验证范围 / Validation

`--self-test` 和 CI 不能代替实体 C3、Windows 串口、断网重连、二手交接、真实唤醒与 NAS / 树莓派常驻验证。

Hardware testing is still required for USB, reconnects, resale, real wake-ups and always-on NAS or Raspberry Pi operation.
