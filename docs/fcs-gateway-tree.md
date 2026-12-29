# FCS 网关与设备树 / Gateway and device tree

**未发布开发预览。** FC 负责选择要订阅的信号。网关管理页负责找设备、检查状态和维护连接。单板通电即可在首配页短时试读，持续读取需要本地授权。下面用一块带 BH1750 的 C3 举例。

来源网关启用[父网关控制](fcs-mount-v2.md)后，可在本机网关详情中调整接替顺序、暂停和恢复父操作。其他父可继续独立订阅。

## 我需要常开的电脑吗？

| 目标 | 哪些设备需要通电 | 入口 |
| --- | --- | --- |
| 手机首次试读 | 带独立配对标签的空板 | 用系统相机扫机身 Wi-Fi 码，连接后打开 [C3 认领页](fcs-ownership.md#首次使用先选无线方式) |
| 手机持续查看本地光照 | C3、已获授权的 Gateway 和手机接入服务 | 手机应用扫网关的一次性邀请，核对校验码。节点健康在网关管理页查看 |
| 本地条件满足后唤醒电脑 | 独立供电的 C3，预先配置后台采样、规则和 WoL 目标 | 通过 Windows USB 配置[设备插件与规则](fcs-plugin-contract.md) |
| FC 根据光照调节屏幕 | 电脑、FC、本机 Gateway 和 C3 | FC 打开 FCS 设备管理，在自动调节页勾选光照来源 |
| 关掉桌面电脑后继续集中采集 | NAS、树莓派或其他支持的 Linux 主机及所需节点 | [Linux 或 Docker 宿主](fcs-gateway-host.md) |
| 汇总多处的已授权信号 | 两端 Gateway、导出和采集进程、可用的安全连接 | [只读挂载](fcs-gateway-mounts.md) |
| 在网站查看数据或请求动作 | 兼容网站和常在线的授权客户端，按操作准备 Gateway、USB 或局域网目标 | [网站配对与操作限制](fcs-cloud-link.md) |

### 单板使用

1. 空板接电后，连接机身标签对应的热点，再用浏览器访问 `http://192.168.4.1/`。确认板号、认领并保存机主文件。按[配对与交接指南](fcs-ownership.md)接入家庭 Wi-Fi。已有归属的板子请直接使用原授权，或由机主另行授予读取权限。
2. 在授权的 Gateway 选择这块 C3，试读光照，按需读取 `gateway.snapshot`。支持归属的固件在局域网端口 8766 根路径仅显示引导，实际数据需要授权读者签名。HTTP 内容没有传输加密，仅在可信网络使用，勿映射到公网。可选的[网关热点](fcs-ownership.md#区分三个热点)也要求读者凭据。
3. Windows FC 已内置本地 Gateway。当前测试版手机持续订阅还要单独启动手机接入服务，Windows 快速入口仅分享选中的一路光照。接入服务停止时手机订阅中断。查看[无线桥节点](fcs-wireless-bridge.md)或[设置本地规则](fcs-plugin-contract.md)请回到管理页。

首配预览不会写历史或触发规则。要在关机后唤醒电脑，需另行启用独立供电节点的后台采样和本地规则。完整的 Windows/Linux 服务、跨网关挂载、网站连接程序和主机脚本由电脑或常驻主机执行。

## 从管理页开始

1. 在 FC 点击 **打开 FCS 设备管理**。Windows 也可运行 `FluentControl.FcsGateway.exe --manage`。Linux/Docker 打开当前网关的根地址，输入该网关自己的 `manager.token`。远程管理使用 HTTPS 或 SSH 隧道。FC 和 HA 使用的 `gateway.token` 无权进入管理页。
2. 先选中**网关本身**。检查 CPU、内存、运行时长、订阅数和设备数。点击 **扫描 USB / 局域网**。Linux 只扫描局域网，无法广播发现时可手动添加设备 ID 和局域网 IPv4。
3. 点击设备名称，再点击 **读取传感器与能力**。展开传感器查看信号 ID、类型和单位。若兼容固件声明支持，可点 **读取节点健康**。网关仅在点击时发出该请求，页面标明读取时间。选中网关或“网关脚本”节点可按需读取脚本清单。
4. 用 **编辑名称和位置** 把网关命名为“家庭网关”，设备位置填“家 / 书房 / 书桌”。切到 **按位置**，再按名称、ID、位置或已读取的信号搜索。位置以 `/` 分层，留空归入“未分组”。切回 **接入树** 可检查实际上级网关。位置没有地理坐标，也不决定连接路径。
5. 需要配网、调整后台采样或安装插件时，接到 Windows 网关的 USB，点击本机设备旁的 **管理设备**。Linux 不提供 USB 管理。挂载节点只读，虚拟设备可在本机设置别名，无法借此改变来源授权。
6. 返回 FC 的自动调节页，勾选可用的 `illuminance / lx` 来源。订阅以设备、传感器和信号的 ID 定位。改别名、移动位置、取消勾选不会删除设备登记。网关脚本和其他订阅方可独立工作。

### 哪些信息可以分享？

本机的接入树和位置只用于管理。选择跨网关挂载时，来源方显式指定可读信号，接收方另行登记和命名。根以下最多四层，接收方必须逐一连接每个来源，不能把已挂载设备再共享给下一级。

配套网站仍在开发，尚未公开上线。网站连接默认关闭。所有者完成配对、核对公钥指纹并允许上传后，才会分享选定 C3 的光照。每条链接可向最多 32 个指定账号提供只读访问。接收人可见最近有效的光照、接收时间、网站中的别名与位置以及链接在线状态。分享前请检查别名和位置是否包含敏感信息。所有者可以撤销访问，已保存的数据无法收回。

网站数据可能延迟或缺失。需要新鲜读数的自动调节继续走本地订阅。分享不允许改采样或唤醒电脑。所有者也必须在本机单独允许相应动作，并逐次验证通行密钥。唤醒只面向本机预设目标，修改采样只适用于 Windows USB 直连的已绑定 C3。

### 读懂状态和资源

管理页在可见、无操作且没有打开对话框时，每 15 秒刷新目录。**刷新设备** 只更新目录，主动发现另用扫描。管理页不会因为刷新而逐个查询 C3 健康或传感器清单。

| 项目 | 怎么看 |
| --- | --- |
| 在线 | 网关或设备报告可用，具体信号仍应检查 `valid`、`fresh` 和年龄 |
| 待读数 / 离线 | 尚无有效读数或连接失败，检查供电、Wi-Fi、USB、登记地址和设备 ID |
| 状态未知 | 上级网关或挂载路径不可用，保留最近目录，但不把下级旧值作为实时值。恢复上级后再刷新 |
| CPU | 首次显示等待采样，之后按两次测量之间的 CPU 时间和可用逻辑处理器数折算 |
| 内存工作集、私有内存 | 网关主进程的两种内存指标，不应相加。浏览器、Python 适配器和其他独立进程须另测 |
| 活跃订阅 | 当前租期内的信号数和设备数。Linux 自有后台采集可在没有客户端订阅时继续工作 |

评估某台 NAS 能否常驻时，记录启动稳定后的空闲指标，再接入真实设备、打开 FC 订阅、启用需要的脚本或适配器。逐步比较网关、独立进程和主机总内存，记录 CPU 峰值、响应时延和断线恢复情况。尚无可通用于所有平台的实机资源或功耗结论。

## 开发接口

以下为管理端 `POST /rpc` 的 JSON 请求体。Linux 使用当前宿主的管理 Bearer 凭据，Windows 管理器使用自己的临时会话。凭据不得放在 URL、示例或日志中。先调用 `{"operation":"manager.capabilities"}`，检查 `capabilities.gatewayTree`。旧网关继续使用 `list`，不提供树形指标和标签能力。

### 读取宿主目录

```json
{"operation":"gateway.snapshot"}
```

返回 `protocol: "fcs-gateway/1"`，以及以下字段。此请求读取主机已有状态，不向各节点发起新一轮采集。

- `gateway` 含 `gatewayId`、`name`、`location`、`platform`、`status`、`version`、`uptimeSeconds`、`cpuPercent`、`workingSetBytes`、`privateBytes`、`subscriptionSignals`、`subscriptionDevices`、`onlineDevices` 和 `totalDevices`。首次 CPU 读数为 `null`。
- `devices` 在通常的设备清单上附加 `name`、`location`。挂载设备由 `adapterKind: "gateway"` 和 `adapterId` 关联来源。
- `mounts` 含已配置来源的 `gatewayId`、`parentId`、`adapterId`、名称、位置和状态。父节点不可达时下级状态未知。对于离线分支，即使本地还有设备缓存也应以上级可达性为准。
- `labelsAvailable` 为 `false` 表示标签文件异常，此时保留目录并停用编辑。常规 `list` 和 [`subscriptions.read`](fcs-subscriptions.md) 继续服务原有客户端。

### 保存本机别名和位置

```json
{
  "operation": "gateway.label",
  "arguments": {
    "kind": "device",
    "id": "c3-desk",
    "name": "书桌光照",
    "location": "家 / 书房 / 书桌"
  }
}
```

将 `id` 改为清单里的实际设备 ID。要改本机网关，用 `kind: "gateway"` 和本机 `gatewayId`。挂载根节点的位置由采集配置维护。`name`、`location` 必须同时提交，最多分别 64、128 个 UTF-16 代码单元，不接受控制字符，首尾空白会去除。两个值均为空字符串时清除记录。成功返回 `saved: true` 后再读目录。全机最多 256 条标签，标签不会随订阅、挂载或网站共享自动传递。

### 按需检查单块 C3

只有设备 `node.info` 中 `software.operations` 声明支持时才查询。Linux 还要求已登记、在线且该设备允许 LAN 读取。此请求和宿主目录请求在 Linux 上都要求管理凭据。

```json
{
  "operation": "node.request",
  "deviceId": "c3-desk",
  "command": "gateway.snapshot",
  "arguments": {}
}
```

检查 `result.ok` 和返回的 `deviceId`，再读取 `result.extensions["fcs.gateway"]` 中的 `health`、`sampling`、`services` 和 `bridge`。空值表示没有可用数据。节点命令沿用 `fcs-node/2`，不接受修改参数。设备忙、离线或不支持时保持此项不可用，其他设备可照常工作。

## 维护和验收

Windows 默认数据目录为 `%LOCALAPPDATA%\FluentControl\FcsGateway`，Linux 使用 `FCS_DATA` 指定的目录。Docker 部署需保留数据卷。

| 文件或现象 | 处理方式 |
| --- | --- |
| `gateway.id` | 初次启动生成，重启后应保持不变。损坏时不会自动换号，请停服务后检查权限、从本机可信备份恢复。不要将身份复制给另一台网关 |
| `labels.json` | 只存本地标签。编辑不可用时先备份原件，再检查权限、格式和是否有重复 ID，恢复备份后刷新 |
| `mounts-state.json` | 由采集进程生成，超过 15 秒未更新则状态未知。检查进程、隧道、独立凭据和时钟，授权只能在配置中修改 |
| 管理页无法更新 | 检查所选网关、服务地址、管理令牌和 HTTPS 来源。Linux `/healthz` 只表示进程存活。断开管理连接后重新登录 |
| 看不到“读取节点健康” | 先读取设备能力。核实板型、固件、接入方式及在线状态。旧固件可继续使用原有读取功能 |

建议首次接入时逐项验证。

1. 空网关也能选中根节点。刷新两次，检查内存、CPU 和运行时长。编辑名称与位置、重启后检查标签和 ID 保留，确认 FC 的原有订阅仍指向同一设备。
2. 遮挡和放开光照计，对比本板页面与 FC 读数趋势。关闭后台采样后检查本地预览不会触发规则或发出 WoL。断电后确认旧值失效。
3. 模拟一个来源失联，确认下级状态变为未知，其他分支继续刷新。复连后检查首个新鲜样本。按[挂载指南](fcs-gateway-mounts.md)核对独立授权及撤销。
4. 可选网站功能需另行启用。根据[配对指南](fcs-cloud-link.md)分别测试仅上传、所有者逐次验证和撤销。另一账号获得的只读分享只能查看该链接的光照、接收时间、别名、位置和在线状态。分享不授予动作权限，不能替代实时订阅。

这些步骤是实机验收计划。实体 C3、USB、无线桥、WoL、NAS/树莓派长期运行和真实网站端到端验证仍待完成。代码集成与本地自动化不能证明站点已上线或固件已经发行。

## English quick start

Open **FCS device management** for the selected Gateway. Select the Gateway itself for process CPU, working set, private memory and subscription counts. Scan devices, select one and read its sensors and capabilities. A compatible C3 exposes an on-demand health snapshot. Edit local names and slash-separated locations, then switch between connection and location views. Renaming never changes subscription IDs. A failed parent leaves descendants in an unknown state. FC continues to subscribe to the selected light signal.

For a new C3, join its private setup Wi-Fi and open `http://192.168.4.1/` to claim and preview it. Save the owner file locally. On ownership-enabled firmware, port 8766 shows a hint at the root and requires signed requests for readings. Use a trusted LAN because HTTP payloads are unencrypted. Keep this port private. Ongoing mobile subscriptions require a separate mobile access service alongside an authorized Gateway. Preview reads do not trigger rules or write history. USB configuration and recovery remain Windows-only. Host scripts, [read-only mounts](fcs-gateway-mounts.md) and the [optional website link](fcs-cloud-link.md) require separate host processes. Physical hardware, continuous operation and website acceptance are pending.
