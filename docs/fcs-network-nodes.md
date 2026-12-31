# 通用网络节点 / Network nodes

**开发预览，需配套的 Gateway。** 设备主动连接 Gateway，在同一条 TLS 连接上发送读数、接收操作并返回结果。板型、传感器型号和编程语言不限。可以只上报、只接受操作，也可以两者都做。已有 C3 节点和[只读协议适配器](fcs-adapters.md)沿用原有接口。

以一盏带光照传感器的灯为例。它上报照度和亮度档位，只提供调节亮度的操作。Gateway 按声明生成可读信号和操作入口。想接入温室风扇，可以把照度换成温度，把亮度换成转速或开关。设备需要实现下文协议，或由它的驱动代为连接。

第一次接入可先看[接入指南](fcs-integration.md)，再按下面的角色选择接口。同一盏灯在两个接口上的标识不同。

| 谁在连接 | 通道与协议 | 使用的标识和凭据 |
| --- | --- | --- |
| 灯或代它连接的程序 | 节点主动连接 Gateway 的专用 TCP 端口，TLS 内传输 `fcs-network/1` | `desk` 和该节点的令牌 |
| 读取灯光的应用 | Windows 同用户命名管道或 Linux Host 的 `POST /rpc`，使用 `fcs-gateway/1` | `ext-net-desk`，Linux 使用 `gateway.token` |
| 管理灯光的应用 | 同一管道或 Host 管理 RPC | `ext-net-desk`，Linux 使用 `manager.token`，还需该节点的控制授权 |

节点端口只收节点帧。读取、订阅、管理请求都发到 Gateway RPC。设备无需托管 HTTP 服务，也不需要网站账号。

## 在电脑上试灯

[参考节点](../tools/gateway-adapters/network_node.py)只用 Python 3.10+ 标准库，没有外设依赖。命令从仓库根目录执行。先运行离线自检，不读取凭证，也不访问网络。

```sh
python tools/gateway-adapters/network_node.py --self-test
```

想直接看完整通信过程，可以运行[本机模拟灯演示](../examples/network-nodes/demo.py)。它在临时目录启动独立的 Gateway Host 和模拟灯，读到 40% 后下发 65%，再通过订阅验证新读数。需要 .NET 10 SDK，Windows 使用系统 PowerShell，其他平台需安装 OpenSSL。

```sh
dotnet build src/FluentControl.FcsHost -c Release
python examples/network-nodes/demo.py --level 65
```

演示通过时可见 `Action: confirmed` 和 `Readback: 65% / 182.5 lx`。用 `--read-only` 替换 `--level 65` 可只测试读取。准备连接自己的 Gateway 或实体设备时，再按下面三步手动配置。

### 1. 准备 Gateway

只做本机试验时，使用空白的用户私有目录作为 `FCS_DATA`。Windows 同一用户只有一个 Gateway，先正常退出旧版服务或使用独立测试账户。已经运行的服务不会因为打开新管理页而切换到另一份配置。

将[示例配置](../examples/network-nodes/network-nodes.json)放在该目录下。无此文件时不监听节点连接。以下配置只接受这台电脑上的模拟灯。

```json
{
  "listenAddress": "127.0.0.1",
  "listenPort": 9444,
  "certificate": "network-server.pfx",
  "nodes": [
    { "id": "desk", "allowControl": true }
  ]
}
```

**Windows 快速试验**。在 PowerShell 7.4+ 的新终端执行以下命令，生成 7 天有效、仅供本机试验的证书。不修改系统信任库。使用本次构建的 Gateway，保留终端以便后续测试。

```powershell
$ErrorActionPreference = 'Stop'
$env:FCS_DATA = Join-Path $env:LOCALAPPDATA ('FcsDemo-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $env:FCS_DATA | Out-Null
Copy-Item examples/network-nodes/network-nodes.json -Destination $env:FCS_DATA
$rsa = [Security.Cryptography.RSA]::Create(2048)
$req = [Security.Cryptography.X509Certificates.CertificateRequest]::new(
    'CN=FCS local demo', $rsa, [Security.Cryptography.HashAlgorithmName]::SHA256,
    [Security.Cryptography.RSASignaturePadding]::Pkcs1)
$san = [Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder]::new()
$san.AddIpAddress([Net.IPAddress]::Loopback)
$req.CertificateExtensions.Add($san.Build())
$now = [DateTimeOffset]::UtcNow
$cert = $req.CreateSelfSigned($now.AddMinutes(-5), $now.AddDays(7))
try {
    [IO.File]::WriteAllBytes((Join-Path $env:FCS_DATA 'network-server.pfx'),
        $cert.Export([Security.Cryptography.X509Certificates.X509ContentType]::Pfx, ''))
    [IO.File]::WriteAllText((Join-Path $env:FCS_DATA 'server.pem'), $cert.ExportCertificatePem())
} finally {
    $cert.Dispose()
    $rsa.Dispose()
}
dotnet build src/FluentControl.FcsGateway -c Release
```

在同一终端运行管理器。也可在下面示例中使用配套发布目录中程序的绝对路径。

```powershell
$gateway = (Resolve-Path 'src/FluentControl.FcsGateway/bin/Release/net8.0-windows/win-x64/FluentControl.FcsGateway.exe').Path
Start-Process -FilePath $gateway -ArgumentList '--manage'
```

**Linux**。参照[宿主启动步骤](fcs-gateway-host.md)，在启动服务前设置 `FCS_DATA`，准备上述配置和有效的服务器证书。Linux 上 `network-server.pfx` 权限设为 `0600`，令牌目录为 `0700`，令牌文件为 `0600`。使用服务账户拥有的真实目录和文件。管理页使用独立的 `manager.token`。远程管理请使用 HTTPS 或受保护的隧道。

### 2. 运行模拟灯

Gateway 首次启动时为每个获准的 ID 生成独立的 `network-tokens/<id>.token`。确认出现 `desk.token` 后，在上面的 PowerShell 终端启动模拟灯。

```powershell
python tools/gateway-adapters/network_node.py --ca "$env:FCS_DATA/server.pem" --token-file "$env:FCS_DATA/network-tokens/desk.token"
```

等终端显示 `Ready: ext-net-desk (simulated)`，在管理页刷新设备列表，选择 `ext-net-desk` → **信号与操作**。

| 操作 | 应看到的结果 |
| --- | --- |
| 查看最近读数 | 模拟亮度 40%，模拟照度 120 lx |
| 将亮度改为 65 并确认 | 节点回执成功。点击「刷新读数与操作」后显示 65% 和 182.5 lx |
| 按 Ctrl+C 结束模拟灯 | 断线后无法继续操作，旧值不能当作实时读数 |
| 改成 `"allowControl": false`，重启 Gateway 并重新连接 | 可以查看读数，不能下发亮度 |

模拟器重新启动会恢复 40%。这些数值用于验证通信流程，测试时不要将其选作实际显示器的自动亮度来源。测试结束后停止模拟器，关闭管理页。确认当前同用户服务仍是本次测试实例后，可用 `& $gateway --stop` 停止它。关闭测试终端，再从日常环境启动原来的 Gateway。

### 3. 换成局域网设备

将监听地址改为 Gateway 网卡的具体单播地址，重启 Gateway。例如选择 `192.168.1.20`，证书的 SAN 需包含该 IP，或使用与证书匹配的 DNS 名。不要沿用上面仅含回环地址的测试证书。节点用可信的 PEM 证书校验网关身份。每台设备只领取自己的令牌，私下分发并妥善保管。以下命令在模拟节点所在的电脑上运行。

```sh
python3 tools/gateway-adapters/network_node.py --host 192.168.1.20 --port 9444 --id desk --ca /etc/fcs/server-ca.pem --token-file /etc/fcs/desk.token
```

### 配置与撤销授权

Gateway 启动时读取 `FCS_DATA/network-nodes.json`。配置上限 65,536 字节，JSON 深度最多 5，键区分大小写，不能重复或添加未知字段。修改配置、证书或令牌后重启 Gateway。

| 字段 | 约束 |
| --- | --- |
| `listenAddress` | 默认 `127.0.0.1`。使用本机具体的单播 IP，不能填 DNS 名、`0.0.0.0`、`::` 或映射为 IPv6 的 IPv4 地址。端口只对需要的设备开放 |
| `listenPort` | 必填，整数 1–65535。`9444` 是示例值，须与管理端口、适配器端口分开 |
| `certificate` | 必填，同目录内的 `.pfx` 文件名，含后缀共 5–128 个 ASCII 字母、数字、点、下划线或连字符。证书须在有效期内，带私钥且密码为空 |
| `nodes` | 必填，1–32 项。每项只有 `id` 和可选布尔值 `allowControl`，后者默认 `false`，授权范围是此节点声明的全部操作 |
| `nodes[].id` | 1–32 个 ASCII 字母、数字、下划线或连字符。配置中忽略大小写去重，连接时须精确匹配。节点名与证书主文件名避免 `CON`、`AUX`、`NUL`、`PRN`、`COM1`–`COM9`、`LPT1`–`LPT9` |

- 每个 ID 同时只允许一条连接。生成的 `ext-net-<id>` 不能被已启用的只读适配器占用。
- 节点令牌文件最多 256 字节，去掉首尾空白后为 64 个小写十六进制字符。各节点令牌须互异，不能复用 Gateway 读取或管理令牌。只向节点提供它自己的令牌与校验服务器所需的公开证书。
- 配置文件、PFX、令牌目录及令牌文件使用真实文件和目录，避免符号链接或重解析点。PFX 仅留在 Gateway 的私有目录。私钥、PFX 和令牌内容都不应进入版本库、命令行参数、日志或分享包。
- 停用某个节点时，从 `nodes` 移除它并重启。停用最后一个节点时移走整个配置文件再重启。移除配置会保留旧令牌文件。需要轮换时先停止服务，安全移走对应的旧令牌文件，再带着该 ID 的授权启动并分发新令牌。

## 设备接入协议

### 最小只读节点

节点先验证 Gateway 证书和主机名，在同一条连接上依次完成下面三步。这里只使用上一节的 `desk` 身份，先退出占用它的模拟灯。实际程序从私有文件或设备安全存储中读取令牌，替换示例中的占位符。

1. 节点发送第一行。它只声明一个默认类型为 `number` 的信号。
2. Gateway 发送第二行。节点确认 `type`、`protocol` 和 `deviceId` 后才开始上报。
3. 节点发送第三行。后续每次重新采样，递增 `sequence` 再发 `data`。

```jsonl
{"type":"hello","protocol":"fcs-network/1","id":"desk","token":"<单节点令牌>","signals":[{"id":"illuminance","unit":"lx"}]}
{"type":"ready","protocol":"fcs-network/1","deviceId":"ext-net-desk"}
{"type":"data","sequence":0,"values":{"illuminance":94.17}}
```

### 传输约定

| 项目 | 节点应遵守的约定 |
| --- | --- |
| 建连 | TLS 1.2 或 1.3，服务器从接受 TCP 连接到完成 TLS 握手、接收 `hello` 并发出 `ready` 共限 10 秒 |
| 分帧 | 单行 UTF-8 JSON 对象，以 LF 结束，Gateway 也接受 CRLF。按换行拆帧并保留下一帧字节，一次网络读取可能只有半帧或包含多帧 |
| 大小 | 每帧除换行外 1–32,768 字节，JSON 深度最多 12。禁发空行，各层对象的键均不得重复 |
| 频率 | `ready` 后节点每秒最多发 20 帧，`data`、`ping`、`result` 合计。批量上报可为操作回执预留余量 |
| 保活 | Gateway 等下一条完整帧最多 30 秒。空闲时可每 10 秒发一次 `{"type":"ping"}`。没有 `pong`，也没有逐条数据确认 |
| 错误 | 鉴权失败、格式或字段错误、超限、超时会关闭连接。此端口没有通用错误响应。断线后重新建连、发 `hello`，建议逐步延长重试间隔 |

### 声明信号和操作

完整的灯同时声明亮度读数和同名调节操作。下面是一次新连接的首帧与应答。能力在当前连接内固定，改变声明时需要重新连接。

```jsonl
{"type":"hello","protocol":"fcs-network/1","id":"desk","token":"<单节点令牌>","signals":[{"id":"illuminance","unit":"lx"},{"id":"level","unit":"%","valueType":"integer"}],"controls":[{"id":"level","label":"亮度","unit":"%","valueType":"integer","min":0,"max":100}]}
{"type":"ready","protocol":"fcs-network/1","deviceId":"ext-net-desk"}
```

- `signals` 与 `controls` 各最多 32 项，至少声明一项信号或操作。两类可同名，同一类内 ID 唯一。ID 为 1–64 个 ASCII 字母、数字、下划线或连字符。两类都可以加上 `"label":"灯光亮度"` 这样的显示名称，省略时展示 ID。单位和显示名称各不超过 64 个 UTF-16 代码单元，不能包含控制字符。
- 两类共有字段为必填 `id` 和可选 `label`、`unit`、`valueType`。只有信号可添加 `staleMilliseconds`，整数 500–60000，默认 5000。只有操作可按下表添加 `min`、`max` 或 `options`。
- 自定义附加信息可放进 `hello` 顶层的 `extensions` 对象。Gateway 忽略该字段，不会据此开放额外权限。其他字段请遵守协议。

| `valueType` | JSON 值与操作参数 |
| --- | --- |
| `number`（默认） | 有限双精度数，如 `94.17`。数值操作可同时给出 `min` 和 `max`，范围包含两端，最小值不得大于最大值 |
| `integer` | 有符号 64 位整数，如 `65`，不要用 `65.0` 或 `"65"`。范围约束同上，两个端点也必须为整数。管理页输入限 JavaScript 安全整数 |
| `boolean` | `true` 或 `false`，不能用 `1`、`0` 代替 |
| `string` | 最多 256 个 UTF-16 代码单元。操作可用 `options` 列出 1–32 个互异、非空白字符串，参数须精确匹配 |
| `trigger` | 仅用于操作。调用时必须显式传 `"value":null` |

**按需换成自己的能力**。下面每行是独立的首帧示例。使用其中一个 ID 前，先将它登记到网关并领取对应令牌。第二行的风扇只声明操作，需显式授予控制权限。

```jsonl
{"type":"hello","protocol":"fcs-network/1","id":"window","token":"<窗户节点令牌>","signals":[{"id":"closed","valueType":"boolean"}]}
{"type":"hello","protocol":"fcs-network/1","id":"fan","token":"<风扇节点令牌>","controls":[{"id":"mode","valueType":"string","options":["off","low","high"]}]}
```

### 数据更新与失效

每条 `data` 至少更新一个已声明的信号。`sequence` 是非负 64 位有符号整数，按整条连接内的 **数据帧** 严格递增，可跳号，重连后可从 0 开始。只要同一帧中有一项未声明或类型错误，整帧都会被拒绝，连接随即关闭。

```jsonl
{"type":"data","sequence":1,"values":{"illuminance":120.0,"level":40}}
{"type":"data","sequence":2,"values":{"illuminance":null}}
{"type":"ping"}
```

第二帧将照度立即标成无效，亮度仍沿用第一帧的 40%、序号和接收时间。第三帧只保活。每项信号的有效期独立，从 Gateway 收到该项的时刻起算。节点时钟不参与计算。新采样恰好读到相同数值可正常上报，没有新数据时不要换序号重发旧值。

### 操作与回读

声明了操作的节点在上报间隔内也要监听下行。第一行为 Gateway 下发的命令，第二、三行为节点回执和新采样。核对动作、参数和设备自身的执行条件后，用原 `requestId` 返回布尔值 `ok`。节点拒绝时回 `false`，不要增加 `error` 或 `message` 等字段。格式正确但迟到或 ID 不匹配的回执会被忽略。

```jsonl
{"type":"invoke","requestId":"c72812fba42c43888529148a99d24bdb","id":"level","value":65}
{"type":"result","requestId":"c72812fba42c43888529148a99d24bdb","ok":true}
{"type":"data","sequence":3,"values":{"illuminance":182.5,"level":65}}
```

回执不会改写读数。像调光这类能够读回的操作，应在设备执行后重新采样，再报告实际状态。仅接受操作的设备可以只回 `result`，空闲时用 `ping` 保活。

## 管理端和订阅端

### 选择通道

- **Windows** 客户端连接同用户命名管道 `\\.\pipe\FluentControl.FcsGateway.v1`。每次连接写一行 UTF-8 JSON，读取一行应答后关闭，下个请求重新连接。请求行最多 16,384 个 UTF-16 代码单元。管理页的临时本机 HTTP 地址只代理部分操作，订阅请直接走管道。
- **Linux Host** 客户端向 Host 的 HTTP 服务发送 `POST /rpc`，每次请求体是一份 JSON 对象，最多 16,384 字节。使用 `Content-Type: application/json` 和 `Authorization: Bearer <令牌>`。查询和订阅用 `gateway.token` 即可。`network.controls` 和 `network.invoke` 都需要 `manager.token`。如果请求携带 `Origin`，须匹配 Host 配置的管理来源或默认同源地址。跨机器访问请按[宿主配置](fcs-gateway-host.md)保护通信。

### 发现与读取

下面每行都是独立请求。将 `hello.id` 加上 `ext-net-` 前缀作为 `deviceId`。读取时省略 `transport`，传感器 ID 固定为 `main`。

```jsonl
{"operation":"list"}
{"operation":"node.request","deviceId":"ext-net-desk","command":"node.info"}
{"operation":"node.request","deviceId":"ext-net-desk","command":"sensors.list"}
{"operation":"node.request","deviceId":"ext-net-desk","command":"operations.list"}
{"operation":"node.request","deviceId":"ext-net-desk","command":"data.read","arguments":{"mode":"fresh","sensorId":"main","signalId":"illuminance"}}
```

- 在 `list` 的 `devices` 中查找 `transport:"adapter"`、`adapterKind:"network"`、`adapterId:"desk"`。节点首次成功接入后才会出现在列表中。`adapters.status` 只列静态适配器。列表的 `lux` 为空，实际信号须另读。
- `node.request` 返回 `fcs-gateway/1` 外层应答和 `result` 中的 `fcs-node/2` 资源。信号目录在 `result.sensors[].signals`，读取目录在 `result.operations`。仅声明操作的节点传感器目录为空，读取目录也不包括 `data.read`。自定义操作通过下面的 `network.controls` 单独获取。
- `data.read` 只查看最近上报，不会触发硬件重新采样。可省略两个过滤条件读取所有信号。未知信号会使请求失败。读取成功时按 `result.data[]` 逐项检查质量，不能只检查 `result.ok`。

| `data.read` 条件 | `status` | `valid` | `fresh` | `value` |
| --- | --- | --- | --- | --- |
| `mode:"fresh"` 或省略，样本仍有效 | `ready` | true | true | 最近上报值 |
| `mode:"latest"`，样本仍有效 | `cached` | true | false | 同一上报值，适合展示 |
| 尚未上报、显式无效、过期或已断线 | `adapter_unavailable` | false | false | null |

单项接收时间、年龄和有效期分别在该项 `extensions["fcs.adapter"]` 下的 `receivedAtUtc`、`sampleAgeMilliseconds`、`maxAgeMilliseconds`。一次读多项时，外层年龄取其中最大值，有效期取最小值。`uptimeMs` 来自 Gateway 的网络节点服务，不能用它推算设备开机时间。

### 订阅实时读数

第一次传 `cursor:null`，随后用返回的 `cursor` 原样替换第二行占位符，保持同一组信号继续请求。

```jsonl
{"operation":"subscriptions.read","arguments":{"signals":[{"deviceId":"ext-net-desk","sensorId":"main","signalId":"illuminance"}],"cursor":null,"waitMilliseconds":1000}}
{"operation":"subscriptions.read","arguments":{"signals":[{"deviceId":"ext-net-desk","sensorId":"main","signalId":"illuminance"}],"cursor":"<上次返回的 cursor>","waitMilliseconds":1000}}
```

- 一次选择 1–16 个不重复的信号，等待 0–2000 毫秒，默认 0。响应的 `samples` 位于顶层，按 `deviceId`、`sensorId`、`signalId` 匹配。初次可能为 `pending`，只使用 `status:"ready"` 且 `valid:true`、`fresh:true` 的值。
- 订阅返回当前快照。读数或质量变化会唤醒等待者，超时且没有变化时 `changed:false`。快速连续更新可能合并，不能用它追溯每次采样。过期或断线后可能看到 `stale` 或 `unavailable`，此时 `value:null`。客户端也应按剩余有效期丢弃旧值。
- 停止请求即可结束订阅，约 10 秒后租期到期。Gateway 重启后旧游标会触发 `reset:true`，丢弃旧缓存并采用新快照和新游标。共享限额、计时与离线策略见[订阅协议](fcs-subscriptions.md)。

### 授权并下发操作

以把灯从 40% 调到 65% 为例。以下每段的第一行是管理端请求，第二行是 Gateway 的示例响应。

```jsonl
{"operation":"network.controls","deviceId":"ext-net-desk"}
{"protocol":"fcs-gateway/1","deviceId":"ext-net-desk","online":true,"enabled":true,"revision":"2b291680fd9a4ba39c82845034cb8052","controls":[{"id":"level","label":"亮度","valueType":"integer","unit":"%","min":0,"max":100}]}
```

核对 `deviceId`、`online:true`、`enabled:true` 及目标操作的类型、范围。即使有操作目录，节点仍可能离线或未获控制授权。确认目标后，将刚收到的 `revision` 原样传入下一次调用，不能照抄示例值。

```jsonl
{"operation":"network.invoke","deviceId":"ext-net-desk","arguments":{"revision":"2b291680fd9a4ba39c82845034cb8052","id":"level","value":65}}
{"protocol":"fcs-gateway/1","requestId":"c72812fba42c43888529148a99d24bdb","status":"confirmed"}
```

Gateway 在这两行之间执行[设备端操作与回读](#操作与回读)中的 `invoke`、`result` 交换。`revision` 标识本次连接的操作目录，`requestId` 由 Gateway 为每次调用单独生成。每台设备同时只处理一条操作。离线、缺少授权、目录已变化、另有操作在途、参数不匹配都会在下发前被拒绝。

| 管理端收到的 `status` | 含义与下一步 |
| --- | --- |
| `confirmed` | 节点回了 `ok:true`。要验证实物状态，等待新的 `level` 样本，检查序号和读数。回执可能先于新样本到达 |
| `rejected` | 节点回了 `ok:false`。检查设备当前的工作模式、保护条件或参数 |
| `unconfirmed` | 约 2 秒内无有效回执、等待被取消或连接中断。操作可能已经执行。Gateway 不自动重试，客户端应先核实实物状态，尤其是门铃一类触发操作 |

### 掉线与常见问题

Gateway 检测到连接断开后会清除该节点的样本并通知订阅端重新取数。当次进程内保留离线目录和最后上报时间，直到重连替换或 Gateway 重启。`online` 只表示连接仍在，`lastSampleUtc` 也可能对应一次无效上报。重连后重新查询信号与操作目录、更新 `revision`，等待新样本再恢复联动。此接入方式不会自动将数据分享到网站账户，也不会开启云端历史。

| 现象 | 优先检查 |
| --- | --- |
| 启动后没有令牌或监听端口 | 检查正在运行的实例使用的 `FCS_DATA`、配置文件名、PFX 权限、有效期和私钥，以及端口是否被占用。令牌文件出现不代表证书已加载成功 |
| TLS 失败或未收到 `ready` | 先核对 CA、证书名称和连接地址，再查 ID 大小写、节点令牌、重复连接、首帧声明及结尾换行 |
| 第一条数据后掉线 | 检查序号、字段、值类型、帧大小和发送频率。原始 `hello` 含令牌，排查时不要记录原帧 |
| 在线却没有有效值 | 区分只操作节点、`null`、采样间隔超过有效期、只发 `ping` 等情况。管理页点击「刷新读数与操作」查看最新上报 |
| Linux Host 返回 HTTP 401、403 | 401 检查 Bearer 令牌。403 检查管理权限和请求来源 |
| Linux 返回 HTTP 400 及 `unavailable_or_unsupported`，或 Windows 管道返回 `device_unavailable` | 核对设备 ID、命令、参数、操作目录版本及是否已有指令在途。此类 RPC 错误与节点明确回执的 `rejected` 分开处理 |
| 管道返回 `busy`、`maintenance`，或 Host 订阅读取返回 HTTP 429 | 减少并发等待，维护结束后再查询。操作请求若遇超时或响应丢失，先核实设备状态，不要盲目重发 |

实现和验证可对照[连接与鉴权](../src/FluentControl.FcsGateway/FcsNetworkListener.cs)、[会话与操作](../src/FluentControl.FcsGateway/FcsNetworkNodes.cs)、[协议测试](../tests/FluentControl.FcsAdapters.Tests/NetworkChecks.cs)和[包含断线重连的 Host 集成测试](../tests/fcs-adapters/network_integration.py)。

## English quick start

This preview accepts outbound TLS connections from devices on any platform. Declare readings, commands or both. The [Python lamp](../tools/gateway-adapters/network_node.py) runs with the Python 3.10+ standard library. Run it with `--self-test` for an offline check. Use the [loopback example](../examples/network-nodes/network-nodes.json) in a private Gateway data directory and provide a matching, passwordless server PFX. Restart Gateway and give the device only its own token file and a trusted PEM certificate. The client checks the server name. Remote control is off unless explicitly granted per device. Network readings use the existing Gateway subscriptions. Check the actual device state before retrying an unconfirmed command.
