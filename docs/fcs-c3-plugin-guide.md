# 写一个 C3 光照事件插件 / C3 action plugin

目标是让一块已在采样的 C3 从暗处移到亮处时，记录一次照度。**不用网络，不唤醒电脑，也不控制外设**。规则负责判断什么时候触发，插件负责记录触发时的样本。

如果你还没有读数，先按[硬件模块指南](fcs-hardware-modules.md)装好传感器并试读。要接其他网络设备看[接入指南](fcs-integration.md)。要结合几台设备发通知看[网关脚本](fcs-plugin-cookbook.md)。这三种扩展的文件不同。

## 先在电脑上试

在 FluentControl 仓库根目录，使用 Python 3.10+。本节不需要 C3、.NET、管理员权限或第三方包。

```sh
python -B examples/c3-plugins/pack.py examples/c3-plugins/light-event --check
python -B examples/c3-plugins/verify.py
```

第一条比较源码和已打包文件。第二条运行随仓库提供的示例代码，检查手动执行、无效读数和 350 lx 的模拟触发。应看到 `PASS` 和 `{'event': 'bright', 'name': 'desk', 'lux': 350}`。此处直接传入样本，不模拟时间。

如果手头还有配套的 FluentControl-Sensors 固件源码，可追加以下检查。路径换成自己的可信源码根目录。它用固件的插件运行时代码执行分块安装、启用、规则、采样中断、冷却和卸载。在电脑上模拟时钟、文件系统和看门狗就绪状态，不能据此判断实板内存或定时精度。

```sh
python -B examples/c3-plugins/verify.py --firmware ../FCS/FluentControl-Sensors
```

## 读懂示例再改

| 文件 | 用途 |
| --- | --- |
| [manifest.json](../examples/c3-plugins/light-event/manifest.json) | 插件 ID、版本、运行时和需要的接口。这个插件只用 `events.emit`。 |
| [plugin.py](../examples/c3-plugins/light-event/plugin.py) | 单文件入口 `run(ctx, arguments)`，在 C3 上运行。 |
| [light-event.fcsplugin.json](../examples/c3-plugins/light-event/light-event.fcsplugin.json) | 打包器把源码放入 `source` 后得到的文件。**只选这个文件安装**。 |
| [settings.example.json](../examples/c3-plugins/light-event/settings.example.json) | 「参数 JSON」的内容，例中是 `{"name":"desk"}`。 |
| [rules.example.json](../examples/c3-plugins/light-event/rules.example.json) | 用于合并到「规则 JSON」的示例。规则保存在设备上，与插件代码分开。 |

`ctx.settings` 是持久配置，`arguments` 是单次执行参数，管理页手动执行传 `{}`，规则传各自的 `arguments`。`ctx.sample` 仅在规则触发时有样本。下面给出核心逻辑，完整文件另含名称和样本检查。

```python
def run(ctx, arguments):
    name = ctx.settings.get("name", "desk")
    if ctx.sample is None:
        return {"status": "manual", "name": name}
    ctx.emit({"event": "bright", "name": name, "lux": ctx.sample["value"]})
    return {"status": "recorded"}
```

运行时自动记录返回值。显式调用 `emit` 后再返回会看到两条记录，一条带实际照度，另一条是 `recorded`。只需一条时可直接返回业务结果，删去 `ctx.emit`，同时从清单移除不再使用的权限。事件只保留最近 16 条，断电丢失。长期留存数据应另配[信号历史](fcs-history.md)。

### 制作自己的包

1. 将 `examples/c3-plugins/light-event` 中的 `manifest.json` 和 `plugin.py` 放进新目录，如 `my-light`。把清单 `id` 改为 `my-light`，同步修改规则里的 `pluginId`，并给规则独立的 `id`。同 ID 重新安装会更新旧插件。
2. 修改 `run`。例如只想给不同位置加标签，在规则的 `arguments` 中加 `"zone":"window"`，在返回值中加入 `"zone":arguments.get("zone","manual")`。传感器 ID 和数值单位要与绑定信号匹配。本例的 `lux` 字段只适用于照度。
3. 在仓库根目录执行以下命令。默认生成或覆盖新目录内的 `my-light.fcsplugin.json`。`--check` 只比较文件，不写入。

```sh
python -B examples/c3-plugins/pack.py my-light
python -B examples/c3-plugins/pack.py my-light --check
```

[打包器](../examples/c3-plugins/pack.py)不执行输入的插件，只检查清单、大小、Python 语法和顶层入口。CPython 能编译不代表 MicroPython 支持用到的库或有足够内存。`verify.py` 只运行原版示例，给自制插件写测试时请另备测试目录，先审查源码再运行。权限列表只限制提供的接口，**插件可以执行设备代码，务必只安装可信来源的包**。

## 用 Windows Gateway 装到实板

1. 用持有[机主授权](fcs-ownership.md)的 Windows 账号操作，插入 USB 数据线并关闭占用串口的其他程序。从 FC 打开「FCS 设备管理」，或运行 `FluentControl.FcsGateway.exe --manage`。核对设备 ID 和 USB 连接。Linux/Docker Host、仅局域网连接或普通读者不能用于安装。
2. 打开「设备插件」。检查返回的 `runtime` 是 `micropython-v1`，并查看储存余量。自写客户端可用 `operations.list` 确认 `plugin.begin`、`plugin.chunk`、`plugin.commit` 等操作已实现。部分固件仍把 `plugin.install` 标为规划项，实际安装走分块接口。
3. 在「设备插件」下选 `light-event.fcsplugin.json` →「安装插件」并确认。装完默认停用。选择 `light-event`，在「参数 JSON」填 `{"name":"desk"}`，点「保存并启用」。列表刷新后再次核对选中的插件。
4. 点「执行一次」。应得到 `status:manual` 和 `name:desk`。此操作只验证入口和参数，不会读取传感器。点「设备插件」刷新，在返回的 `events` 中查看记录。
5. 打开「传感器」，核实 `ambient-01 / illuminance` 存在。若实际 ID 不同，修改规则里的 `sensorId`。核实模块可读后，为该传感器启用 1 秒后台采样。仅点「试读一次」不会触发规则。
6. **先点「设备规则」读取并备份原有规则**。`rules.set` 替换整份列表。空列表可直接粘贴[示例配置](../examples/c3-plugins/light-event/rules.example.json)。已有规则时，只把示例 `rules` 内的一个对象合并进现有数组，确保 ID 唯一。点「保存规则」，再读一次核对。

### 用命令行核对安装

在 Windows 上保持本机 Gateway 服务运行。以下 PowerShell 命令只查询，不修改设备。将路径和设备 ID 换成自己在管理页看到的值。输出可能含私人配置，请留在本机。

```powershell
$gateway = "C:\path\to\FluentControl.FcsGateway.exe"
$device = "c3-bh1750-001122334455"
& $gateway --node $device storage.get
& $gateway --node $device plugin.list
& $gateway --node $device rules.list
```

如果选择命令行安装，在仓库根目录用 `& $gateway --plugin-install $device examples/c3-plugins/light-event/light-event.fcsplugin.json` 替代步骤 3 中的文件上传。**已用管理页安装过就跳过**，重装会清空已保存的插件设置。

命令行的 `--node` 只接受完整的参数对象。要启用示例，在自己的练习目录把下面对象保存为 `enable.json`，核对该插件已有的关联规则后运行 `& $gateway --node $device plugin.configure .\enable.json`。管理页「参数 JSON」只填写内层的 `settings`。

```json
{"id":"light-event","enabled":true,"settings":{"name":"desk"}}
```

自行开发管理程序时，走同用户 Windows 管道的 `node.request`。指定实际的 `deviceId`、`transport:"usb"` 和串口。若需绑定到当前授权，同时传 `expectedOwnershipId` 和 `expectedReaderId`，不要向请求体写入机主密钥。确认设备身份、`result.ok` 和分块偏移。提交或动作执行后连接中断，先查 `plugin.list` 和设备状态再决定下一步。

### 通过遮挡测试规则

| 采样时刻 | 示例值 | 预期行为 |
| --- | --- | --- |
| 刚开机 | 350 lx | 等待第一次变暗，避免上电误触发 |
| 第 1 秒 | 150 lx | 低于 200，允许下一次触发 |
| 第 2 秒 | 310 lx | 高于 300，开始计时 |
| 第 3 秒 | 330 lx | 只持续了 1 秒 |
| 第 4 秒 | 350 lx | 持续满 2 秒，记录一次事件 |
| 继续保持明亮 | 350 lx | 不重复执行。要再次触发，需重新变暗并满足 30 秒冷却及持续时间 |

低于 200 和高于 300 都是严格比较。等于 200 不能重新允许触发，等于 300 会打断高亮计时。样本无效或采样中断超过 5 秒后，需要再次变暗。实际桌面达不到 300 lx 时，先分别测遮挡和无遮挡时的读数，再在两者之间设置 `rearmBelow < above`。亮暗变化后刷新「设备插件」查看 `events`。

## 恢复与排查

通过设备协议调用插件或规则时，固件会把多种内部异常统一返回为 `plugin_operation_failed`。先刷新「设备插件」查看 `safeMode`、启用状态、余量和最近事件。下表中的细分错误名用于对照固件运行时与离线调试，管理页面未必显示这些名称。

| 现象 | 排查和处理 |
| --- | --- |
| 设备可读，安装按钮灰色，或 `runtime:not-implemented` | 核对机主授权、USB 路由和固件操作目录。不能靠改文件后缀启用缺失的运行时。 |
| 保存规则失败 | 读回原列表，检查是否有重复的规则 ID、未安装的插件、找不到的信号或超出量程的阈值。先修正输入，保留已有规则。 |
| `storage_full`、`heap_budget` | 读 `storage.get`，检查实际文件系统余量与堆。缩减源码和临时数据。先备份规则和配置，再移除不用的插件。 |
| `watchdog_required`、`plugin_failed_disabled` | 核对看门狗、执行时间、异常和返回值。修复后重新启用。安全模式下点「退出安全模式」会让所有插件保持停用，逐个核对后再启用。 |
| 手动运行成功却没有事件 | 核对传感器 ID、后台采样、规则开关、回差和冷却。手动运行只会记录 `manual`。 |
| 想撤销改动 | 先「停用」。升级后可「回滚并停用」恢复上一代码槽，重新核对设置。卸载会同时删除引用该插件的设备规则。按需恢复之前的采样周期。 |

插件 ID 为 1–48 个小写字母、数字、下划线或连字符，版本长度 1–24。源码最多 8 KiB，包最多 12 KiB，最多 4 个插件。配置与单次参数各最多 1 KiB，单条事件与返回值各 512 字节。函数返回时若已耗时超过 250 ms，运行时会停用插件。最多 8 条规则，整个规则数组序列化后不超过 1536 字节。详见[完整操作表与限制](fcs-plugin-contract.md)。

## English quick start

Run the two offline checks above against the bundled trusted example. To install, use the owning Windows Gateway over physical USB. Select the packaged JSON, configure `{"name":"desk"}` and enable it. A manual run has no sample. Enable 1-second background sampling for your light sensor and **merge** the example rule with existing device rules before saving. First drop below 200 lx, then stay above 300 lx for 2 seconds. Refresh the plugin list to see the event. The plugin logs in RAM only.
