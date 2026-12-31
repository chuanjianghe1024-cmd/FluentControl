# 写一个 Gateway 插件，从照度读数到通知

你有一个每秒输出一行照度的程序，想让 FluentControl 读到它，并在房间由暗变亮时通知自己的服务。下面用键盘代替传感器，走一遍真实的 Gateway 接收和订阅流程。通知只做预演，示例默认关闭。

## 先选运行位置

| 想完成的事 | 从哪里开始 |
|---|---|
| 设备能联网，要主动上报并接收开关、调节等操作 | [通用网络节点](fcs-network-nodes.md)。按设备能力声明信号和可选操作，走独立的控制授权。 |
| 已有串口程序、厂商 SDK 或本机采集服务，只需把读数交给 Gateway | 本文第一部分。写一个独立运行的受信任程序，通过 `fcs-adapter/1` 发布。 |
| 已经能读到信号，想做阈值判断、跨设备联动 | 直接看[脚本部分](#用脚本判断亮度变化)。Gateway 解释受限脚本并代发 HTTPS 或 WoL。 |
| 电脑关机后 C3 仍要独立执行动作，或想为固件添加传感器 | 参阅 [C3 光照事件插件](fcs-c3-plugin-guide.md)与[硬件模块](fcs-hardware-modules.md)。 |

本地适配器只提供读数。给 `adapters.json` 加上 `controls` 会使配置无效。脚本也没有 `network.invoke` 动作。要操作网络节点，请按网络节点文档走管理接口。以下步骤针对仓库中的开发版。

## 先跑通，再换自己的数据

从仓库根目录运行。需要 Python 3.10+、.NET 10 SDK。若系统命令为 `python3`，替换下文的 `python`。

```sh
dotnet build src/FluentControl.FcsHost -c Release
python -B examples/gateway-plugins/verify.py
```

[verify.py](../examples/gateway-plugins/verify.py) 使用临时目录、随机本机端口和临时令牌，关闭节点发现。它启动独立 HTTP Host，通过 TCP 提交读数，从 `subscriptions.read` 读取样本，再用这些样本做脚本预演。它不会安装脚本、发送通知或修改现用 Gateway。可用 `--dotnet` 指定 dotnet 的绝对路径，用 `--host` 指定已构建的 Host DLL。

| 输入 | 预期结果 |
|---|---|
| 120 lx | `rearm`，允许以后触发 |
| 250 lx | `[]`，暂不通知 |
| 450 lx | `https`，目标 `notice`，请求体 `{"lux":450}` |
| `?`、0、停发超过 3 秒 | 无效读数、有效的全暗读数、读数过期，三者可区分 |

脚本预演每次只计算一帧。它无法验证持续时间、冷却时间、正式设备授权或目标服务器能否收信。

## 写本地适配器

### 1. 给一条信号授权

[adapters.json](../examples/gateway-plugins/adapters.json) 声明适配器 `lab` 和它唯一可写的信号。后续读取和脚本都按这三个 ID 精确匹配。

```text
ext-lab-desk / ambient / illuminance
设备           传感器     信号
```

- `id` 取 1 到 32 个英文字母、数字、下划线或短横线。设备 ID 以 `ext-<id>-` 开头，归一个适配器所有。使用示例中的 Python 发布器时，三个资源 ID 各限 1 到 64 个同类字符。
- `valueType` 支持 `number`、`integer`、`boolean`、`string`。本地适配器入口可接受 4096 个 UTF-16 代码单元，订阅只接受 1024 个，供订阅的字符串应遵守较小的上限。照度用于自动亮度时，要同时满足 `signalId=illuminance`、`valueType=number`、`unit=lx`。
- `staleMilliseconds` 取 500 至 60000。这里每秒一条，3 秒没收到新读数就失效。按实际采样周期调整，脚本还会拒绝超过 5 秒的样本。

### 2. 启动隔离的 Gateway

以下为 PowerShell。先运行上面的构建命令。保留本窗口，复制打印出的临时目录路径给另两个窗口。两个端口若被占用，可在启动前更换，后续命令要同步修改。

```powershell
$env:FCS_DATA = Join-Path ([IO.Path]::GetTempPath()) ("fcs-lab-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $env:FCS_DATA
Write-Output $env:FCS_DATA
$lab = Get-Content -Raw examples/gateway-plugins/adapters.json | ConvertFrom-Json
$lab.adapters[0].enabled = $true
$lab | ConvertTo-Json -Depth 8 | Set-Content "$env:FCS_DATA/adapters.json" -Encoding ascii
'{"Discover":false,"Nodes":[]}' | Set-Content "$env:FCS_DATA/nodes.json" -Encoding ascii
$env:ASPNETCORE_URLS = "http://127.0.0.1:18766"
$env:FCS_PYTHON = python -c "import sys; print(sys.executable)"
dotnet src/FluentControl.FcsHost/bin/Release/net10.0/FluentControl.FcsHost.dll
```

Host 启动时加载授权，生成 `adapter-tokens/lab.token`。发布程序只需这一份凭据。`gateway.token` 用于读取，`manager.token` 用于管理，本例用不到管理权限。令牌留在私有目录里，不写进代码、截图或日志。

### 3. 传入一条真实格式的读数

第二个 PowerShell 窗口也从仓库根目录运行，将 `<实验目录>` 换成上一步输出的路径。

```powershell
$labDir = "<实验目录>"
python -B examples/gateway-plugins/desk_light.py --token-file "$labDir/adapter-tokens/lab.token" --port 18767
```

键入 `120` 回车，看到 `accepted 120 lx` 表示 Gateway 已接收。保持程序运行。可以每秒输入一行，也可以在下步读取前再输入一次。

[desk_light.py](../examples/gateway-plugins/desk_light.py) 的 `parse_lux` 负责把一行文本转成数字。要接入新设备，保留一个长期运行的 [Publisher](../tools/gateway-adapters/common.py)，将读取标准输入的循环换成串口、SDK 或其他本机数据源的读取循环。每收到一条新样本，记录接收时刻，再调用以下两步。

```python
publisher.put(signal, lux, received=received)
confirmed = publisher.flush()
```

`received` 是 Unix 秒数。解码失败传 `None`，照度为零传 `0`。`flush()` 返回 `True` 表示收到确认，`False` 表示未确认，`None` 表示限速或没有可发样本。高频程序每秒最多发 10 批，每批最多 64 路，使用缓冲区保留各路最新值。不要把旧值重新打上当前时间发送。示例按人工低频输入编写，不适合直接回放历史文件。

### 4. 从订阅端核对结果

第三个 PowerShell 窗口运行以下命令。先把下方命令输入到生成 `$body` 为止。回第二个窗口输入 `450`，立即在第三个窗口执行最后两行。若已过期就再输入一条新值并重读。

```powershell
$labDir = "<实验目录>"
$headers = @{ Authorization = "Bearer " + (Get-Content "$labDir/gateway.token" -Raw).Trim() }
$body = @{
  operation = "subscriptions.read"
  arguments = @{
    signals = @(@{deviceId="ext-lab-desk"; sensorId="ambient"; signalId="illuminance"})
    waitMilliseconds = 1000
  }
} | ConvertTo-Json -Depth 6
$row = Invoke-RestMethod -Uri "http://127.0.0.1:18766/rpc" -Method Post -Headers $headers -ContentType "application/json" -Body $body
$row.samples[0] | Select-Object status,value,unit,valid,fresh,sampleAgeMilliseconds
```

正常时为 `ready`、`450`、`lx`、`True`、`True`。无有效读数时 `value` 为 `null`。使用 `valid` 和 `fresh` 判断可用性，避免把 `0` 当作断线。需要持续跟踪时参阅[统一订阅](fcs-subscriptions.md)的游标用法。

## 用脚本判断亮度变化

打开 [notify.json](../examples/gateway-plugins/notify.json)。`inputs[0].name` 把同一组三个 ID 映射成 `desk`。阈值放在 `settings`，通知地址放在 `targets.notice`。`source` 展开后是下面这段代码。

```python
def run(signals, settings):
    lux = signals['desk']['value']
    if lux < settings['below']:
        return [{'action': 'rearm'}]
    if lux > settings['above']:
        return [{'action': 'https', 'target': 'notice', 'data': {'lux': lux}}]
    return []
```

在 `rearmMode=explicit` 下，启动时即使很亮也不发通知。先观察到低于 200 lx，再持续高于 300 lx 至少 4 秒才发一次。中间区间包含两个边界，返回空列表会清掉持续计时，保留已有的触发资格。每次发送后需重新变暗，再次发送还要满足 60 秒冷却。输入失效或观察中断超过 5 秒也需重新满足触发条件。每轮结束约等 2 秒才检查下一轮，实际触发时间还包括采集和解释耗时。

要写自己的脚本，可以在第三个窗口把示例复制到实验目录，按需改 `settings` 或 `source`。此时文件仍在自动加载目录之外。

```powershell
$hostDll = "src/FluentControl.FcsHost/bin/Release/net10.0/FluentControl.FcsHost.dll"
$env:FCS_PYTHON = python -c "import sys; print(sys.executable)"
$job = "$labDir/notify.json"
Copy-Item examples/gateway-plugins/notify.json $job
'{"desk":{"value":450}}' | Set-Content "$labDir/signals.json" -Encoding ascii
dotnet $hostDll --script-validate $job
dotnet $hostDll --script-test $job "$labDir/signals.json"
```

- `--script-validate` 检查包结构和语法。`--script-test` 还会检查本次返回的动作和目标。修改样本分别覆盖每个分支。需要时间条件时，手工样本里也要加 `"clock":{"utcHour":10,"utcMinute":0}`，正式运行使用 UTC。
- `source` 使用受限 Python 语法，支持比较、算术、条件和有限循环，不允许导入库、访问文件或直接联网。真实外部调用只能返回已配置的 `https` 或 `wol`，`rearm` 必须单独返回。想从唤醒电脑的示例开始，可运行 `dotnet $hostDll --script-create "$labDir/wake.json"`。
- 换成真实 C3 时，逐个输入设置匹配的 `ownershipId`、`readerId` 并允许存储。HTTPS 还要求每路 C3 输入允许上传，WoL 要求允许控制。参阅[设备归属与授权](fcs-ownership.md)。脚本中不放设备密钥。

## 正式启用与停用

| 运行方式 | 适配器授权文件 | 脚本目录 |
|---|---|---|
| 本文的独立 HTTP Host | `FCS_DATA/adapters.json`，未设时相对工作目录使用 `data` | `FCS_DATA/scripts` |
| Windows 内置 Gateway | `FCS_DATA/adapters.json`，默认在 `%LOCALAPPDATA%\FluentControl\FcsGateway` | `%LOCALAPPDATA%\FluentControl\GatewayScripts`，可由 `FCS_SCRIPTS` 指定 |

1. 结束实验时，在第二个窗口按 Ctrl+C 停止发布，再在第一个窗口按 Ctrl+C 停止 Host。手动实验目录含本次凭据，确认不用后删除该目录。Windows 内置 Gateway 使用命名管道，第三个窗口的 HTTP 读取命令只适用于独立 Host。
2. 把适配器条目合并到目标实例的配置中，保留已有条目和监听端口。显式启用后重启 Gateway，用该实例生成的专用令牌启动自己的常驻采集程序。Gateway 不负责启动它。先核对订阅读数，再将其用于自动亮度或通知。
3. 若需要真实通知，把 `example.invalid` 换成自己允许接收这些数据的 HTTPS 地址。需要鉴权时在 `targets.notice` 里增加 `tokenFile`，指向仅运行账户可读的绝对路径。Host 把文件内容作为 Bearer 凭据，将 `data` 作为 JSON 正文 POST。确认测试通过后，才将脚本包设为 `enabled:true` 并放进脚本目录。不要把测试样本和适配器配置放进去。
4. 停用脚本时把 `enabled` 改回 `false` 或把包移出脚本目录。撤销采集授权时，停止采集程序，停用对应适配器并重启 Gateway。

## 排查常见问题

| 现象 | 检查顺序 |
|---|---|
| 没有 `lab.token` | 确认修改的是当前 Host 的配置副本，条目已启用且重启过。端口冲突可换端口，发布程序也要改。 |
| `Sample not confirmed` | 确认生产者端口、专用令牌、三个 ID、类型、时间和速率。这里不能使用 HTTP 端口或读取令牌。 |
| 已接收，但订阅无值 | 确认订阅的是同一实例。检查样本是否超过 3 秒、解析是否失败，持续发送新值后重读。 |
| 预演通过，实际没有触发 | 确认运行 Host 的环境中能找到 Python。检查脚本目录、`enabled`、输入新鲜度和授权，先低后高连续送样。按文件名排序仅加载前 8 个 JSON 包，禁用包也占位。 |
| `invalid_or_failed_reload_required` | 查看脚本目录的 `execution-status.json`，重新验证包和各个分支。修正并保存文件以触发重新加载。 |
| `unavailable_or_unconfirmed` 或 `sent` | 前者检查样本、授权和目标连接，失败不会自动补发。后者只表示主机已完成发送步骤，仍需在接收端核对结果。状态文件只记录最近一次结果。 |

进一步阅读 [适配器协议与现成驱动](fcs-adapters.md)、[脚本限制和 C3 插件](fcs-plugin-contract.md)、[独立 Host 部署](fcs-gateway-host.md)。
