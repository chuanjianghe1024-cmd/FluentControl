# 把设备接入 FluentControl Gateway / Connect a device

想把自己的传感器、灯或风扇接进来，先问两个问题。**它能自己建立网络连接吗？它需要接收操作吗？** 如果都能，用一条加密连接就可以完成读写，无需改 FC，也无需把设备改成 ESP32。设备不能改固件时，可以让现有驱动代它连接。

本文针对**当前仓库的开发预览**。请用同一版本的 Gateway、客户端和示例。下面三个本地实验都不需要硬件、账户、配网或云服务。

## 选一条路径

| 我的需求 | 写什么，在哪里运行 | 从哪里开始 |
| --- | --- | --- |
| 自制网络设备，或能双向操作现有设备的桥接程序 | 设备或驱动实现 `fcs-network/1`。只上报、只接收操作或两者兼有 | [先跑模拟灯](#先跑模拟灯)，再看[网络帧和 RPC](fcs-network-nodes.md) |
| 已有串口、厂商 SDK 或命令行输出，只想发布读数 | 本机独立运行 `fcs-adapter/1` 适配器。它没有设备写权限 | [键盘模拟照度](fcs-plugin-cookbook.md) · [有线与 ROS 2](fcs-adapters.md) |
| C3 加接一颗硬件传感器 | 在 Windows 上经 USB 安装 `.fcsmodule` 绑定。驱动随固件提供 | [硬件模块、引脚和试读](fcs-hardware-modules.md) · [模块清单](../examples/fcs-modules/) |
| 即使电脑关机，仍需 C3 根据本地读数执行动作 | 受信任的 `micropython-v1` 设备插件和本地规则，C3 保持供电 | [从零写光照事件插件](fcs-c3-plugin-guide.md) |
| 几路信号一起判断，再发 HTTPS 通知或 WoL | 在常驻 Gateway 上运行 `fcs.gateway-script/1` 受限脚本 | [脚本编写、预演和启停](fcs-plugin-cookbook.md#用脚本判断亮度变化) · [限制与授权](fcs-plugin-contract.md) |
| 给自己的面板、服务或自动化读取数据 | 应用作为订阅者调用 `subscriptions.read`，不用实现设备协议 | [订阅 API](fcs-subscriptions.md) · [Home Assistant 等集成](fcs-ecosystem-integrations.md) |

**例子**　给已有温湿度计加一个室温面板，只需发布温度、湿度两个信号。要再控制一台能开关的风扇，可以另接一个只声明开关操作的网络节点。若风扇能反馈实际转速，再发布转速信号。不要把下发的转速当作测到的转速。现有受限脚本未提供任意网络节点控制动作，手动控制走管理页，写控制应用走管理 RPC。

### 一次调光经过哪些程序

```mermaid
sequenceDiagram
    participant D as 灯或设备驱动
    participant G as Gateway
    participant R as 只读面板
    participant A as 管理页
    D->>G: TLS 连接，hello 声明信号和操作
    G-->>D: ready 分配设备标识
    D->>G: data 实测亮度和照度
    R->>G: subscriptions.read 订阅信号
    G-->>R: 当前读数、有效性和游标
    A->>G: network.controls 查询当前操作目录
    G-->>A: 操作范围、授权状态和 revision
    A->>G: network.invoke 确认调光
    G->>D: invoke 携带 requestId
    D-->>G: result 返回同一 requestId
    G-->>A: 返回操作结果
    D->>G: data 重新采样
    R->>G: subscriptions.read 带上次游标
    G-->>R: 新的实际读数
```

灯只保存自己的节点令牌。读取面板无须知道管理令牌，管理页也不直接连接灯。图中最后三步用来检查操作是否生效。

## 先跑模拟灯

在 FluentControl 完整源码的根目录打开终端，应能看到 `src`、`tools` 和 `examples` 三个目录。用 Python 3.10+ 和 .NET 10 SDK。Windows 版实验使用 Windows PowerShell 生成临时证书，Linux 需要带 `req -addext` 的 OpenSSL。系统命令名为 `python3` 时替换下文的 `python`。

```sh
python -B tools/gateway-adapters/network_node.py --self-test
dotnet build src/FluentControl.FcsHost -c Release
python -B examples/network-nodes/demo.py
```

第一条仅测试节点逻辑。最后一条启动真实的独立 Host、模拟灯和订阅客户端。两端使用回环地址、随机端口和临时凭据，不接管正在使用的 Windows Gateway。正常退出会清除本次测试目录。关键输出如下，灯的日志可能穿插出现。

```text
Ready: ext-net-desk (simulated)
Readback: 40% / 120 lx
Action: confirmed
Readback: 65% / 182.5 lx
PASS: isolated network node demo
```

灯初始亮度为 40%，模拟照度为 `20 + 2.5 × 亮度百分数`。客户端用读取令牌订阅两路信号，再用管理令牌发送一次 65%，最后用原订阅检查两路读数。这个换算只用于示例。

### 在管理页面自己调

```sh
python -B examples/network-nodes/demo.py --interactive
```

1. 保持终端运行，打开输出中 `Manager` 后的本机地址。仅在本机打开终端提示的临时 `manager.token` 文件，把内容填入该页的「管理令牌」，点「连接」。不要将令牌发到聊天、截图或提交到仓库。
2. 选 `ext-net-desk` →「信号与操作」。把亮度设为 20%，点「确认并发送」。收到确认后点「刷新读数与操作」，应看到 20% 和 70 lx。
3. 继续下一节时保留当前终端。只想试管理页时，回终端按回车结束。若想验证只读效果，重新执行 `python -B examples/network-nodes/demo.py --read-only --interactive`，使用新的地址和令牌连接。仍能查看 120 lx，此时即使管理端也无权调灯。

### 从第二个程序只读照度

保持上面的实验运行。在第二个 PowerShell 窗口执行下列命令。按提示粘贴本机地址和 **文件路径**。命令只允许回环地址，并从同目录的 `gateway.token` 读取只读凭据。无需复制管理令牌内容。

```powershell
$base = (Read-Host 'Manager 地址').Trim().TrimEnd('/')
if ($base -notmatch '^http://127\.0\.0\.1:[0-9]+$') { throw '请使用实验的本机地址' }
$dir = Split-Path -Parent (Read-Host '临时 manager.token 文件路径')
$readToken = (Get-Content -LiteralPath (Join-Path $dir 'gateway.token') -Raw).Trim()
$request = @{
  operation = 'subscriptions.read'
  arguments = @{
    signals = @(@{deviceId='ext-net-desk'; sensorId='main'; signalId='illuminance'})
    waitMilliseconds = 1000
  }
} | ConvertTo-Json -Depth 5
$reply = Invoke-RestMethod -Uri "$base/rpc" -Method Post -ContentType 'application/json' -MaximumRedirection 0 -Headers @{Authorization="Bearer $readToken"} -Body $request
$reply.samples | Select-Object signalId,value,unit,status,valid,fresh,sequence
```

上一步若已把亮度设到 20%，这里应看到 `illuminance`、`70`、`lx`、`ready` 和两个 `True`。改动亮度，重跑最后两行，检查数值和序号。实验结束后关闭第二个终端，再回第一个终端按回车。

也可用 `--level 0` 验证零值有效，或用 `--level 100` 检查上限。无窗口的 Linux 主机可直接运行默认实验，无需开放管理端口。要接到常用网关并持久配置，请看[网络节点配置](fcs-network-nodes.md)和[Windows / Linux / Docker 部署](fcs-gateway-host.md)。

## 从灯改成自己的设备

以[模拟灯源码](../tools/gateway-adapters/network_node.py)为起点。节点只依赖 Python 标准库，换成其他语言时遵守相同的[连接和消息约定](fcs-network-nodes.md)。先做读数，确认单位、更新频率与断线行为，再打开控制权限。

| 修改位置 | 换成温控风扇时怎么做 |
| --- | --- |
| Gateway 的 [network-nodes.json](../examples/network-nodes/network-nodes.json) | 登记独立 ID，例如 `fan-01`，初次设置 `allowControl:false`。重启相应实例。只把该节点自己的令牌和服务器证书信任材料发给它。 |
| `hello()` | 用下面的能力声明替换示例的 `signals` 和 `controls`，保留 `type`、`protocol`、`id` 和 `token`。声明在本次连接内固定。 |
| `Lamp.sample()` | 从设备独立读取温度和开关状态。每帧递增 `sequence`，拿不到读数的信号传 `null`。不要用 0 代替故障。 |
| `Lamp.invoke()` | 核对请求 ID、操作名、布尔类型和设备当前是否允许启动。操作失败时回相同 `requestId` 和 `ok:false`。有反馈时另发实际状态。替换灯特有的日志与测试断言。 |
| `run()` 和启动参数 | 保留 TLS 校验、换行分帧和收发逻辑。传自己的 `--id`、`--host`、`--port`、`--ca`、`--token-file`。实用驱动还应设定硬件 I/O 超时和退避重连，避免阻塞命令处理。 |

以下只列出 `hello` 中的两个能力字段。只读设备可去掉操作，只接收命令的设备可去掉读数，两类能力至少提供一项。

```json
{
  "signals": [
    {"id":"temperature","label":"室温","unit":"Cel","valueType":"number"},
    {"id":"running","label":"实际运行","valueType":"boolean"}
  ],
  "controls": [
    {"id":"power","label":"电源","valueType":"boolean"}
  ]
}
```

当 `ready` 返回 `ext-net-fan-01`，可以发送 `{"type":"data","sequence":1,"values":{"temperature":26.4,"running":false}}`。读数稳定后再针对该节点启用 `allowControl`、重启并重连。管理端用 `network.controls` 取得当前 `revision`，再以布尔值 `true` 调用 `network.invoke`。重连后重新取得操作目录。若 2 秒内未确认，先读实际状态，避免重复执行。

## 读取与订阅

要在其他程序里用这个风扇，按设备、传感器、信号三个 ID 选取读数。网络节点统一使用 `main`。C3 和本地适配器要查各自的 `sensors.list`。下面是发给 Gateway 的 RPC 请求体，不能发到节点 TLS 端口。在模拟灯实验中试读时，把 `ext-net-fan-01` 换成 `ext-net-desk`，把 `temperature` 换成 `illuminance`。

```json
{
  "operation":"subscriptions.read",
  "arguments":{
    "signals":[{"deviceId":"ext-net-fan-01","sensorId":"main","signalId":"temperature"}],
    "cursor":null,
    "waitMilliseconds":1000
  }
}
```

Linux / Docker Host 用 `gateway.token` 请求 `POST /rpc`，Windows 内置 Gateway 使用同一用户的命名管道。可直接参考 [demo.py 的 rpc 和 observations](../examples/network-nodes/demo.py)。实现面板时注意三件事。

- 首次传 `cursor:null`。下次用相同信号列表和上次返回的游标。`changed:false` 表示等待结束且没有新变化。`reset:true` 时丢弃旧状态，重新核对设备。按三个 ID 匹配结果，不依赖数组顺序。
- 仅采用 `status:ready` 且 `valid`、`fresh` 都为真的实时值。离线显示「暂无数据」，停止依赖它的动作。若本机不再收到响应，也要按有效期使显示值过期。缓存、历史或操作回执都不能代替实时采样。
- 接入 FC 自动调节时，到「设置 → 自动调节 → 设备与接入」选择 Gateway，再选光照信号。当前需要 `illuminance / number / lx`。温度、开关、转速可在 Gateway 或自建面板读取，不能直接作为屏幕亮度依据。

## 另外两个可运行的案例

```sh
python -B examples/gateway-plugins/verify.py
python -B examples/c3-plugins/verify.py
```

- **旧设备接入**　第一条复用上面构建的 Host，检查从自定义适配器、信号订阅到通知脚本的全过程。120、250、450 lx 分别演示重新允许触发、不动作、准备通知。只预演，不向外发送通知。见[按键盘输入实测](fcs-plugin-cookbook.md)。
- **离线动作**　第二条只需要 Python，核对插件包与源码，演示手动执行、无效样本和有效事件。要验证设备安装与阈值规则，见[设备插件指南](fcs-c3-plugin-guide.md)。

## 共享、历史与网站

| 目的 | 额外步骤 |
| --- | --- |
| 另一台 Gateway 只读我的信号 | 按[只读挂载](fcs-gateway-mounts.md)分别设置允许导出的信号和接收端。不会转交操作权。 |
| 需要曲线或离线留存 | 按[本地历史](fcs-history.md)另行配置记录进程和保留策略。实时订阅只给当前状态。 |
| 想在网站看数据 | 先核对[可选网站配对](fcs-cloud-link.md)的设备范围、服务端和授权条件。现有 C3 光照链路不能自动接收任意网络节点。自有服务可单独配置[HTTPS 通知](fcs-plugin-contract.md)。 |

真实 C3 的机主、读取者和存储、上传、控制权限分别核对，见[归属与交接](fcs-ownership.md)。给一个应用读数时，无需把管理令牌交给它。设备显示在线也不代表已允许写入、上传或永久保存。

## English quick start

Run the three commands under [the lamp demo](#先跑模拟灯) from the repository root with Python 3.10+ and the .NET 10 SDK. Windows uses Windows PowerShell, Linux uses OpenSSL. The lab runs a temporary loopback Host. The lamp starts at 40% / 120 lx and confirms a change to 65%. The subscriber then reads 182.5 lx. Use `--read-only` to deny actions or `--interactive` to keep the manager available. Press Enter to stop.

Use [network nodes](fcs-network-nodes.md#english-quick-start) for bidirectional devices, [local adapters and scripts](fcs-plugin-cookbook.md) for existing data sources, [hardware modules](fcs-hardware-modules.md) for C3 sensor bindings and [trusted C3 plugins](fcs-c3-plugin-guide.md) for autonomous actions. Clients use [subscriptions](fcs-subscriptions.md). Read, control, storage and upload grants are independent.
