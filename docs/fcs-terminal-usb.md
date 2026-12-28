# S3 桌面助手的 USB 配置与调试

开发预览。适用于已刷入 `fcs-s3/1` 的 ESP32-S3-BOX-3。先用 USB 确认身份和模块，再配置独立网关。需要把数据交给上级、接收上级读数或使用语音时，再做挂载。这里的开发工具不会刷写固件，无需改动 C3。

## 1. 找到目标设备

使用支持数据传输的线接入板载 USB Serial/JTAG，关闭占用串口的调试器。在 FluentControl 仓库根目录使用 Python 3.10+ 运行以下命令。Windows 示例用 `COM7`，Linux 可替换为 `/dev/ttyACM0` 并用 `python3`。

```powershell
python -m pip install pyserial
python tools/gateway-adapters/terminal_usb.py --port COM7 status
```

记下实际返回的 `deviceId` 和 `gatewayId`。下文的 `s3-010203040506` 仅作占位。初次安装启用屏幕、触控和扬声器，麦克风保持关闭。先检查 `storageReady` 为真，再进行配置。若接错 C3、固件版本不符、声明的操作不支持 USB 或设备 ID 与指定值不同，工具拒绝写入。

USB 是本机管理边界。工具通过指定串口询问设备，校验声明和 ID 可以减少误写，无法防止恶意设备仿冒。只对可信、受控的板子操作。Wi-Fi 密码和挂载令牌经 USB 明文传入，保存在板载 NVS。请保护板子、电脑和串口，不要开启串口抓包或将私有配置提交到仓库。

## 2. 独立运行

复制 [standalone.example.json](../examples/fcs-terminal/standalone.example.json) 到仓库外的个人目录。将 `ssid` 改为可用的 2.4 GHz WPA2 网络名，在 `children` 中修改 C3 的固定局域网地址、设备 ID、传感器 ID 与信号 ID。没有 C3 时可设 `children: []`，先测屏幕和扬声器。

```powershell
python tools/gateway-adapters/terminal_usb.py --port COM7 --device-id s3-010203040506 configure "$HOME/standalone.json"
```

按提示输入 Wi-Fi 密码（UTF-8，8 至 63 字节）。也可在配置文件参数后追加 `--password-file "$HOME/private/wifi.txt"`，使用仅本人可读的 UTF-8 单行文件。不要把密码、配对令牌或证书写进 JSON。配置会完整替换旧策略并重启，等待 USB 重新枚举后，确认当前端口再运行诊断。

```powershell
python tools/gateway-adapters/terminal_usb.py --port COM7 status
python tools/gateway-adapters/terminal_usb.py --port COM7 read
python tools/gateway-adapters/terminal_usb.py --port COM7 --device-id s3-010203040506 chime
python tools/gateway-adapters/terminal_usb.py --port COM7 --device-id s3-010203040506 mute
```

- `status` 区分配置启用的模块 `enabled` 和当前可用的模块 `ready`。`wifi` 表示已获得 IP，`online` 表示最近 15 秒内上级同步有效。独立模式下 `online: false` 正常。
- `read` 获取 S3 的 `gateway.snapshot`。遮住光照传感器，观察 `desk` 数值是否随屏幕同步变化。断开 C3 后，失效或超过 5 秒的读数应显示为 `null`，屏幕显示 `--`。
- `chime` 在本机播放短测试音。`mute` 只允许静音。解除静音需在设备端操作。
- 每个 `children` 条目对应一路信号，最多四路。同一 C3 的多路信号应指向同一地址。地址须为私网 IPv4，最后一段为 1 至 254。下级 C3 查询使用可信局域网的 HTTP 8766。
- `share` 允许把这一路交给指定上级。`lan` 独立控制 S3 的匿名 HTTP 只读访问，只有至少一路开启时才监听 8766。上级回传的数据不会从该接口共享。两个开关在独立示例中均关闭。

## 3. 选择输入输出模块

`fcs-io/1` 描述板级驱动与逻辑端口的固定组合。一个文件对应一个模块，严格接受 `protocol`、`id`、`driver`、`port` 四个字段。每个 ID 最多启用一次。方向由固件报告。

| 清单 | 驱动 | 端口 | 方向与用途 |
| --- | --- | --- | --- |
| [display.fcsmodule](../examples/fcs-terminal/display.fcsmodule) | lcd320 | lcd | 输出，显示状态与卡片，必选 |
| [touch.fcsmodule](../examples/fcs-terminal/touch.fcsmodule) | box-touch | touch | 输入，切页和按住说话 |
| [microphone.fcsmodule](../examples/fcs-terminal/microphone.fcsmodule) | box-mic | adc | 输入，按键录音 |
| [speaker.fcsmodule](../examples/fcs-terminal/speaker.fcsmodule) | box-speaker | dac | 输出，语音回复与测试音 |

默认使用 JSON 中的 `modules`。可重复传入 `--module` 替换整个列表。例如只启用屏幕和扬声器，重启后用 `status` 确认另外两项已关闭。

```powershell
python tools/gateway-adapters/terminal_usb.py --port COM7 --device-id s3-010203040506 configure "$HOME/standalone.json" --module examples/fcs-terminal/display.fcsmodule --module examples/fcs-terminal/speaker.fcsmodule
```

启用麦克风或设置 `parent.voice: true` 均要求四个模块齐全。清单不含可执行代码、引脚映射或解锁麦克风的权限。新增硬件应在固件中实现驱动和安全控制，再同步更新驱动表、清单和测试。此格式与 C3 传感器模块分开校验。

## 4. 挂载到上级 Gateway

按 [主机说明](fcs-terminal-host.md) 配好独立令牌和证书。将 [desk.example.json](../examples/fcs-terminal/desk.example.json) 复制到个人目录，先填好 SSID 和 C3 的真实信息，再检查以下对应关系。

| S3 配置或状态 | 上级 Gateway |
| --- | --- |
| `status` 返回的 `gatewayId` | 写入主机侧 `gatewayId` 和采集策略的 `gatewayId` |
| `parent.id` | 填主机数据目录中的 `gateway.id`，与采集策略的 `parentId` 相同 |
| `parent.host` 和 `port` | 与主机证书匹配且可解析的域名和监听端口，示例为 `fcs-gateway.home.arpa` 和 18771 |
| `parent.timeHost` | S3 可访问的授时主机，需要替换为实际 NTP 服务地址 |
| 本地 `desk`，`share: true` | 主机 `imports` 接收书桌光照 |
| `parent.imports` 中的 `hall` | 主机 `exports` 回传走廊光照，最多四路 |

两个方向的别名不能重复，格式为 `[a-z][a-z0-9-]{0,15}`，避开 `muted` 和四个模块 ID。支持 `illuminance`、`temperature`、`humidity`、`motion`、`closed`。使用上级的公开 PEM 证书及每端独立的 `terminal.token`（64 位小写十六进制）。不要复制私钥、管理令牌或采集器令牌到板子。

```powershell
python tools/gateway-adapters/terminal_usb.py --port COM7 --device-id s3-010203040506 configure "$HOME/desk.json" --ca-file "$HOME/private/terminal.crt" --token-file "$HOME/private/terminal.token"
```

重启后检查 `role: mounted` 和 `online: true`，再用 `read` 查看双向读数。断开上级后，书桌的本地读数应继续更新。若屏幕停在 `Waiting for clock`，检查 NTP 和 DNS。若只显示本地数据，检查上级身份、令牌、证书、端口与双向授权。默认不开启语音，需要时再按 [语音说明](fcs-terminal-voice.md) 启用。

## 5. 清除配置和开发验证

下列命令清除本机策略并重启，保留 S3 的网关 ID。转交设备前还需在上级撤销旧令牌。清除配置不保证物理擦除闪存的历史内容。

```powershell
python tools/gateway-adapters/terminal_usb.py --port COM7 --device-id s3-010203040506 reset --confirm-reset
```

串口使用 115200、LF 分帧。请求由 `FC`、32 位小写十六进制随机请求 ID、含 `operation` 和 `arguments` 的 JSON 对象组成，各段用一个空格分隔。整行上限 8192 字节，紧凑配置上限 7168 字节。响应为一行 `fcs-node/2` JSON，回显 `requestId` 和 `deviceId`。工具依次读取 `operations.list`、`node.info`、`terminal.info`，在同一连接上发出目标操作。超时或断开后不会重发，请先读取状态确认结果。

运行 `python -m unittest discover -s tests/fcs-adapters -p test_terminal_usb.py -v` 可测试模拟串口和配置校验。证书用例需要 OpenSSL。真实 USB 枚举、Wi-Fi、NVS 重启持久化、扬声器和触摸交互仍需实机验收。

## English

Use an explicit USB port and run `status` before provisioning an ESP32-S3-BOX-3. Select a standalone or mounted profile and pass the exact S3 device ID for every change. Credentials are supplied separately. Module manifests only select built-in drivers. Verify readings, mute and speaker output after reboot. The tests simulate the serial device.
