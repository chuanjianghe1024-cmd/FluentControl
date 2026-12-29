# S3 桌面助手的 USB 配置与调试

开发预览。适用于已刷入 `fcs-s3/1` 的 ESP32-S3-BOX-3。先用 USB 确认身份和模块，再配置独立网关。需要把数据交给上级、接收上级读数或使用语音时，再做挂载。这里的开发工具不会刷写固件。接入 C3 时，需要两块板都支持归属授权。

## 1. 找到目标设备

使用支持数据传输的线接入板载 USB Serial/JTAG，关闭占用串口的调试器。在 FluentControl 仓库根目录使用 Python 3.10+ 运行以下命令。Windows 示例用 `COM7`，Linux 可替换为 `/dev/ttyACM0` 并用 `python3`。

```powershell
python -m pip install pyserial
python tools/gateway-adapters/terminal_usb.py --port COM7 status
```

记下实际返回的 `deviceId` 和 `gatewayId`。下文的 `s3-010203040506` 仅作占位。初次安装启用屏幕、触控和扬声器，麦克风保持关闭。先检查 `storageReady` 为真，再进行配置。若接错 C3、固件版本不符、声明的操作不支持 USB 或设备 ID 与指定值不同，工具拒绝写入。

USB 是本机管理边界。工具通过指定串口询问设备，校验声明和 ID 可以减少误写，无法防止恶意设备仿冒。只对可信、受控的板子操作。Wi-Fi 密码、初始管理密钥、C3 读取凭证和挂载令牌经 USB 明文传入，保存在板载 NVS。请保护板子、电脑和串口，不要开启串口抓包或将私有配置提交到仓库。

新版 `status` 增加两项。若没有这两项，需先升级 S3 固件。旧配置缺少凭证，不会自动联网。

- `resetRequired` 为真时，表示配置不兼容或上次清除中断。请先按第 5 节清除。
- `managerRequired` 为真时，读取数据、查询历史、重配、启停归档需要本机管理密钥。首次配置时工具会在 `$HOME/.fcs-s3/<gatewayId>.key` 新建密钥。也可在子命令前传入 `--manager-dir` 指定私有目录。请单独保管，换电脑需安全迁移该文件。Linux 和 macOS 上要求目录和文件归当前用户且仅自己可访问，Windows 上请核对账户访问权限。如果丢失，只有清除后重新配置。首次写入超时请先查 `status`，工具不会覆盖同名密钥。

## 2. 独立运行

复制 [standalone.example.json](../examples/fcs-terminal/standalone.example.json) 到仓库外的个人目录。将 `ssid` 改为可用的 2.4 GHz WPA2 网络名，在 `children` 中修改 C3 的固定局域网地址、设备 ID、传感器 ID 与信号 ID。没有 C3 时可设 `children: []`，先测屏幕和扬声器。此时跳过 C3 授权，省略所有 `--reader` 参数。

有 C3 时，先用所有者电脑为每台 S3 签发**独立读取凭证**。以下示例假设已认领的 C3 在 COM8，S3 在 COM7。请替换两个设备 ID。在 `configure` 时按不同的 C3 各传一次 `--reader`。同一板上的多个信号共用一份文件。工具拒收含 `ownerKey` 的所有者文件，也不接受在配置模板内写入密钥。

```powershell
python tools/gateway-adapters/ownership_usb.py --port COM8 --device c3-bh1750-010203040506 grant --out "$HOME/private/c3-reader.json"
```

默认仅本地使用。仅当允许指定上级接收读数或允许独立归档时，签发时追加 `--allow-upload`。不要与其他 Gateway 共用这个文件。撤销时用所有者工具的 `list` 核对读取者，再执行 `revoke --reader <readerId>`。

```powershell
python tools/gateway-adapters/terminal_usb.py --port COM7 --device-id s3-010203040506 configure "$HOME/standalone.json" --reader "$HOME/private/c3-reader.json"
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
- 每个 `children` 条目对应一路信号，最多四路。同一 C3 的多路信号应指向同一地址。地址须为私网 IPv4，最后一段为 1 至 254。下级 C3 查询使用可信局域网的 HTTP 8766。双方用一次性挑战、客户端随机数和 HMAC-SHA256 验证请求和原始响应，内容仍是明文。只在可信网络中使用。
- `lan` 必须为 `false`，新版 S3 不开放匿名 HTTP 读数。`share: true` 需要 C3 授予上传权限，允许把这一路交给指定上级。直传还需要单独安装归档授权。归属变更、读者被撤销或签名无效时，该路读数失效，暂停转发和补传。不会退回匿名查询。

### 可选的 S3 独立直传

先确认这路 C3 凭证允许上传，再用 `status` 和 `read` 核对目标及本地别名，再通过所有者网页新建一个 60 秒归档链接。将私有 `fcs-archive/1` 授权 JSON 保存到仓库外仅本人可读的文件。核对可信 HTTPS 域名、流名和单位。不要把文件内容粘贴到命令行。指定一个可达的独立 NTP 服务器。

```powershell
$terminal = "tools/gateway-adapters/terminal_usb.py"
$board = @("--port", "COM7", "--device-id", "s3-010203040506")
python $terminal @board archive desk --grant "$HOME/private/grant.json" --time-host clock.home.arpa --confirm-upload
python $terminal @board status
```

成功后等待 USB 重新枚举，删除电脑上的授权文件。S3 可脱离 PC 和上级工作。配置只授权一个本地信号，不允许上级导入项。只有校时成功后的新采样进入 UTC 分钟聚合，USB 本地历史不会补传。令牌通过 USB 写入 NVS，预览版不提供物理防提取保证。

- 保持局域网、C3 和 NTP 可用，断开公网几分钟。用 `read` 核对实时读数，观察 `archivePending` 增加。上级退避和直传退避相互独立。
- 恢复公网，确认 `archiveThrough` 按 Unix 秒推进，`archivePending` 下降。PSRAM 最多保留 180 个已完成分钟，溢出查看 `archiveDropped`。断电丢失队列。
- `archiveStatus` 为 `waiting_clock` 时检查授时。若为 `blocked`，核对域名和授权并重新签发。停止上传用 `python $terminal @board unarchive`。停用、重新配置或重置都会清掉待传数据，无法撤回已经发送的请求。换账号还需在网站撤销原链接。

### 断网与分钟历史

在只有局域网的环境下，S3 可继续读取本地 C3。独立模式不需要外网授时。挂载到本地上级时可把 `parent.timeHost` 指向局域网 NTP 服务器。关闭外网和关闭 Wi-Fi 的效果不同。Wi-Fi 断开后，C3 的实时读数会失效，仍可通过 USB 查看本次启动以来保留的历史。

支持 `terminal.history` 的开发固件可用以下命令查看本地别名 `desk` 的最近 8 条分钟统计。把别名、端口和设备 ID 换成实际值。历史不走 LAN，不会自动上传，也不作为实时读数使用。

```powershell
$terminal = "tools/gateway-adapters/terminal_usb.py"
$board = @("--port", "COM7", "--device-id", "s3-010203040506")
python $terminal @board status
$page = python $terminal @board history desk --limit 8 | ConvertFrom-Json
$page.history.buckets | Format-Table
if ($null -ne $page.history.nextBeforeMs) {
    python $terminal @board history desk --boot-id $page.history.bootId --before-ms $page.history.nextBeforeMs
}
```

- 每个本地信号保留最近 60 个启动计时分钟，含当前分钟。未采到的分钟跳过。每页 1–8 条，从新到旧。需要更多记录时，传入同一页的 `bootId` 和 `nextBeforeMs`，不包含边界分钟。没有下一页时省略 `nextBeforeMs`。
- `startMs` 是板子启动后的单调毫秒，不能当成 UTC。`closed=false` 表示当前分钟尚未结束。数值有样本数、最小值、最大值、平均值和末值，布尔量记录样本数、真值次数和末值。统计仅包含成功的新观测。传感器中断不会补零，记录只在 PSRAM 内保留，重启或修改配置后清空。
- 新版 `status` 的 `historyReady` 表示开机时已分配历史缓冲。`storageReady` 只表示配置存储可写。旧固件可照常运行 `status` 和 `read`。内存不足、未配置本地信号或旧固件缺少操作时，历史命令提示不可用。
- 可停止上级服务测试降级。观察 `parentFailures` 和 `retryInMs`，确认 `parentCircuit` 先进入 backoff，连续三次失败后进入 open，最长等 60 秒再做一次 half_open 探测。收到有效响应后恢复 closed，独立模式显示 disabled。期间 `read` 的本地 C3 数据应继续更新，失效的上级读数不应复现。重启后请从第一页重新查询。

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
python tools/gateway-adapters/terminal_usb.py --port COM7 --device-id s3-010203040506 configure "$HOME/standalone.json" --reader "$HOME/private/c3-reader.json" --module examples/fcs-terminal/display.fcsmodule --module examples/fcs-terminal/speaker.fcsmodule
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
python tools/gateway-adapters/terminal_usb.py --port COM7 --device-id s3-010203040506 configure "$HOME/desk.json" --reader "$HOME/private/c3-reader.json" --ca-file "$HOME/private/terminal.crt" --token-file "$HOME/private/terminal.token"
```

重启后检查 `role: mounted` 和 `online: true`，再用 `read` 查看双向读数。断开上级后，书桌的本地读数应继续更新。若屏幕停在 `Waiting for clock`，检查 NTP 和 DNS。若只显示本地数据，检查上级身份、令牌、证书、端口与双向授权。默认不开启语音，需要时再按 [语音说明](fcs-terminal-voice.md) 启用。

## 5. 清除配置和开发验证

二手设备或遗失管理密钥时，用物理 USB 明确确认清除。此操作无需旧密钥，会清除 S3 上的 Wi-Fi、管理密钥、C3 读取凭证、上级连接、归档令牌及待传队列，重启后生成新的 `gatewayId`。硬件 `deviceId` 不变。普通 `configure` 也会清空归档授权和缓存，但保留管理密钥和网关 ID，不能替代转交清除。

转交前还应在 C3、上级和网站撤销原有授权。已发送请求不能撤回，旧账号的云端历史和旧电脑的密钥文件独立保留。清除配置不保证物理擦除闪存历史内容。

```powershell
python tools/gateway-adapters/terminal_usb.py --port COM7 --device-id s3-010203040506 reset --confirm-reset
```

串口使用 115200、LF 分帧。请求由 `FC`、32 位小写十六进制随机请求 ID、含 `operation` 和 `arguments` 的 JSON 对象组成，各段用一个空格分隔。整行上限 8192 字节，紧凑配置上限 7168 字节。响应为一行 `fcs-node/2` JSON，回显 `requestId` 和 `deviceId`。工具依次读取 `operations.list`、`node.info`、`terminal.info`，在同一连接上发出目标操作。超时或断开后不会重发，请先读取状态确认结果。

受保护的 USB 请求先取 `terminal.info` 中 30 秒内有效的单次 `managerChallenge`。在 JSON 前紧接 `@<64 位小写十六进制签名>:`，签名为 HMAC-SHA256。密钥为管理文件解码后的 32 字节。签名内容依次为 `S3`、网关 ID、挑战、请求 ID、原始 UTF-8 JSON，字段之间仅一个 LF，末尾无换行。重新配置时 `manager` 固定传 `keep`。未配置的设备仅首次配置时接收新密钥。

建议额外实测，换一个无密钥目录后 `read`、`history` 和 `configure` 都应失败。C3 撤销凭证后，S3 应停止更新与补传。清除并重新配对后，旧目录的密钥无法读取新历史，旧上级与归档链接收不到新数据。

运行 `python -m unittest discover -s tests/fcs-adapters -p test_terminal_usb.py -v` 可测试模拟串口和配置校验。证书用例需要 OpenSSL。真实 USB 枚举、Wi-Fi、NVS 重启持久化、扬声器和触摸交互仍需实机验收。

## English

Use an explicit USB port and run `status` before provisioning an ESP32-S3-BOX-3. Select a standalone or mounted profile and pass the exact S3 device ID for every change. Supply one private reader-only grant per C3 with `--reader`. Keep `lan` false. Back up the S3 management key in `~/.fcs-s3` separately. USB reset rotates the gateway ID, discards local history and clears grants. Module manifests only select built-in drivers. Verify readings, mute and speaker output after reboot. The tests simulate the serial device.

With compatible firmware, use `history desk` to read a local alias over USB. The terminal keeps up to 60 one-minute buckets per local signal in volatile PSRAM. Times are relative to the current boot. The upper Gateway can be offline while C3 polling continues over the LAN. Use `status` to inspect the retry delay and circuit state.
