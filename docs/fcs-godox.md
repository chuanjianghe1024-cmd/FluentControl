# 用 C3 或 S3 连接神牛 LE300Bi

**开发预览，待实机验证。** 从只读扫描开始。若灯仍在 Godox Light App 中使用，请保留原绑定。不要为验证扫描而重置灯。

板子用自己的蓝牙连接灯，Windows 或 Linux 主机通过 USB 运行 Gateway 命令行适配器。无需电脑蓝牙、Home Assistant 或云账号。依赖安装完成后可在本地工作。板子不保存灯的 Mesh 凭据。断开 USB 或关闭主机，联动停止，灯具保持自身状态。FC 订阅回读，当前没有 FC 灯控面板或远程写入接口。

## 1. 先检查设备

- 使用带 `light.godox` 的 FCS C3 SuperMini 4 MiB 开发固件，或 ESP32-S3-BOX-3 专用固件。二者不可混刷。普通 ESP32、旧版固件或未知板型均不做自动安装。刷机前备份，遵照对应固件附带的安装与恢复说明。
- 使用 USB 数据线，关闭 Thonny、串口监视器和占用该串口的 Gateway 采集。C3 需启用无线，普通 BLE 服务与 BTHome 扫描需要先停止。使用 S3 不要求配置上级 Gateway。
- 开启灯的蓝牙，关闭正在连接灯的手机 App。确认实物是 LE300Bi。扫描不连接、不入网、不修改原有绑定。

在仓库或预览包根目录运行以下 PowerShell 命令。示例使用 Python 3.12 和 COM7，请按实际端口替换。只扫描需要 pyserial，无需安装完整 Mesh 驱动。

```powershell
cd tools/gateway-adapters
py -3.12 -m venv "$env:LOCALAPPDATA\FCS-Godox-venv"
$py = "$env:LOCALAPPDATA\FCS-Godox-venv\Scripts\python.exe"
& $py -m pip install pyserial==3.5
& $py godox_usb.py --port COM7 scan
```

Linux 使用 Python 3.10+，示例端口为 /dev/ttyACM0。当前用户须能访问串口。

```sh
cd tools/gateway-adapters
python3 -m venv ~/.venvs/fcs-godox
. ~/.venvs/fcs-godox/bin/activate
python -m pip install pyserial==3.5
python godox_usb.py --port /dev/ttyACM0 scan
```

结果中的 deviceId 是板子 ID。顶层 model 和 radioId 是筛选目标，**仅 devices 中的条目表示实际发现的候选**。约 4 秒的扫描最多列出 6 个地址。对照灯具的蓝牙信息逐一核实，切勿仅凭附近出现同型号就配对。

| 扫描结果 | 下一步 |
| --- | --- |
| devices 为空 | 检查距离、蓝牙、型号和 App 占用。已入网的灯可能不再广播型号。保留绑定 |
| service 为 1827 | 可能允许配网。仅在确认未入网、设备归你所有并愿意改用本机管理时继续 |
| service 为 1828 | 已广播 Mesh 代理服务。只有本机已有这盏灯的凭据时才尝试 status。软件不接管原 App 的网络 |
| ble_busy 或 wireless_disabled | 检查 C3 原有 BLE 服务、BTHome 和无线设置。适配器不会替你改配置 |
| 缺少 light.godox | 核对板型和固件版本，停止操作。不要把通用 C3 当作可恢复的 FCS 设备 |

## 2. 可先预览光照联动

下面所有 ID 和 MAC 都是示例。用扫描结果替换。C3 需已安装 BH1750 模块，S3 可使用已配置并信任的照度别名替换 ambient-01。预览只读传感器，不要求灯已配网。命令仍要求指定预定灯地址，以便同一组参数用于后续验证。

```powershell
$board = "c3-bh1750-0123456789ab"
$mac = "aabbccddeeff"
$node = @("--port","COM7","--device",$board)
$rule = @("follow","--mac",$mac,"--sensor","ambient-01","--dark","80","10","4000","--bright","200","3","5000")
& $py godox_usb.py @node @rule
```

两个预设各填照度阈值（lx）、亮度（%）、色温（K）。示例中读数 ≤80 lx 时建议 10% / 4000 K，≥200 lx 时建议 3% / 5000 K，中间区间不动作。可用手遮住传感器观察 JSON 中的 lux、zone 和 target。不要让灯光直接照到作为环境参考的传感器，以免反复跨越阈值。默认仅预览一次，添加 `--loop` 可连续预览。

## 3. 明确授权后首次配网

**配网会改变灯的网络归属，可能影响原 App 控制。** 此工具仅用于未入网的自有灯。不会代为重置、解除绑定、迁移 App 密钥或批量配网。配网期间保持稳定供电，不要拔线。安装 Git 后使用以下命令，Linux 在相同目录执行 `python -m pip install -r requirements-godox.txt`，后续将 PowerShell 变量展开为对应字符串。

```powershell
& $py -m pip install -r requirements-godox.txt
& $py godox_usb.py @node pair --mac $mac --confirm-pair LE300Bi
& $py godox_usb.py @node status --mac $mac
```

仅当配网后收到固件版本应答才会进入 ready。出现 pair_unconfirmed 时先确认灯仍通电、距离合适且没有其他连接。如果本机留下 pending 记录，再次运行相同 pair 命令只继续绑定验证。不要删除记录重新尝试。断电等造成灯已入网而主机未保存凭据时停止操作，按厂商说明核对恢复选项。

私有状态文件含 Mesh 密钥与发送序号，保存在 Windows 的 `%LOCALAPPDATA%\FluentControl\Godox` 或 Linux 的 `~/.local/state/FluentControl/Godox`。文件由当前系统账户保护，未做额外加密。妥善保护用户目录，不上传、不放入仓库、不在多台主机之间同步运行或回滚旧序号。运行中同一用户同一灯只允许一个适配器。USB 物理访问也需可信。

## 4. 低亮度实测

将灯头朝向安全方向。开灯可能恢复上一次亮度。先确认灯面板状态，手动调低输出，再测试以下命令。开关命令按需单独执行。

```powershell
& $py godox_usb.py @node set --mac $mac --brightness 5 --kelvin 4000
& $py godox_usb.py @node status --mac $mac
```

- set 同时指定亮度 1–100% 和色温 2800–6500 K（100 K 步进）。对照面板检查 readback。confirmed 为 true 表示回读匹配。超时或不一致时先查状态，不自动重发。
- `on --mac $mac` 和 `off --mac $mac` 只报告是否发送，不能通过保存的色温记录确定电源状态。不要把 sent 当作开关已生效。
- 确认预览正确后，执行 `& $py godox_usb.py @node @rule --apply` 生效一次。持续联动需同时加 `--loop`，前台每轮结束等 15 秒。第一次进入有效区间或从另一侧跨越阈值时才下发。中间区间沿用上次判断，不反复覆盖手动调整。传感器失效、断线、写入未确认即停止。Ctrl+C 停止，不会自动关灯。
- 退出码 2 表示配置、连接或驱动错误，3 表示读取或设置未确认，4 表示发布失败。成功发送开关指令可返回 0，仍需看实物。

## 5. 可选的 Gateway 订阅

1. 参照[适配器设置](fcs-adapters.md)，将 [godox-grant.example.json](../deploy/adapters/godox-grant.example.json) 中的授权项合并到本机 Gateway 数据目录的 adapters.json，核对唯一 ID 和端口，显式设为 enabled。保留其他授权，重启 Gateway。
2. 复制 [godox-usb.example.json](../deploy/adapters/godox-usb.example.json) 到个人配置目录，填入小写无冒号 MAC、对应端口和 Gateway 生成的 adapter-tokens/godox.token 绝对路径。Windows JSON 反斜杠需写成两条。此 token 只用于本机发布，不是灯的密钥。
3. 在能访问该 token 的同一主机运行 `& $py godox_usb.py @node watch --mac $mac --publish C:\FCS\godox-usb.json`，每轮查询后等待 10 秒。可对 status 或 set 使用相同的 --publish 选项。不要同时运行多个占用同一串口的采集进程。
4. 在 Gateway 设备树检查 ext-godox-desk → le300bi → brightness（%）、colorTemperature（K）。只有实际回读值可成为有效样本。停止后 30 秒过期。亮度百分比不能作为 FC 自动亮度的环境照度输入。

## 兼容性记录 / Compatibility

硬件待验证。型号与范围参考[社区型号表](https://github.com/binary-person/ha-godox-mesh/blob/11002dd7e6474a132f2260f3e4abd2574878f327/docs/consolidated/models/models.md)，可选的 MIT 驱动固定到[对应提交](https://github.com/binary-person/ha-godox-mesh/tree/11002dd7e6474a132f2260f3e4abd2574878f327)。没有 Godox 官方兼容性承诺。回报问题时只需板型、灯具固件版本、服务号、错误码和面板对照结果，隐去地址、令牌与凭据。

Use scan first. The C3 or S3-BOX-3 provides Bluetooth over USB. A local Gateway worker owns pairing and credentials. Preserve existing app bindings. Pair only an unprovisioned lamp you own. Follow previews fresh lux data by default. Explicit --apply enables writes and --loop keeps the worker in the foreground. Control and readback still require hardware validation.
