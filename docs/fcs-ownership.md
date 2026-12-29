# C3 认领、借用网关与二手交接 / C3 ownership and transfer

适用于支持 `CHALLENGE` 的 FCS C3 固件和同版 Gateway。开发预览，已做模拟测试，尚待实机验收。仅用 USB 即可完成认领、撤权和清空，无需登录网站。当前操作入口是 [ownership_usb.py](../tools/gateway-adapters/ownership_usb.py)。配网、调试模块和 FC 订阅见 [Gateway 使用说明](fcs-gateway.md)。

**收到未清空的二手设备时，先接可信电脑，先清空，再配网。** 避免设备在原主人的 Wi-Fi 覆盖内上电。来源不可信、可能更换过固件或安装过陌生 Python 插件时，建议使用可信恢复包，通过 Gateway 核对实物与 FCS 制造标记后完整重装，再认领。普通清空只覆盖 FCS 管理的数据，无法证明固件可信。

## 1. 查看状态

在 FluentControl 仓库根目录运行。退出 Thonny、FC 和占用串口的程序。必要时在 Gateway 所在目录运行 `FluentControl.FcsGateway.exe --stop`。选定要处理的 USB 数据线和端口。

```powershell
python -m pip install pyserial
$tool = "tools/gateway-adapters/ownership_usb.py"
$port = "COM7"
python $tool --port $port status
```

| 结果 | 下一步 |
| --- | --- |
| `unclaimed` | 确认是自己的设备后执行第 3 节 |
| `owned`，机主仍在使用 | 用原机主凭据，或由机主按第 4 节单独授权。不要清空借来的设备 |
| `owned`，已买下且需要抹掉原配置 | 按第 2 节离线清空 |
| `clear required` | 旧版设置或损坏配置缺少有效归属。需先清空，再认领 |
| 无响应 | 检查是否占用串口、是否为新版 FCS 固件。旧固件先按配套恢复流程升级。切勿以通用 C3 芯片型号作为允许刷写的依据 |

下文使用 PowerShell。把 `$id` 换成第 1 节返回的**完整板号**。Linux 的串口可以是 `/dev/ttyACM0` 或 `/dev/ttyUSB0`。除 `status` 外均需指定完整编号。

## 2. 仅在交接或确认放弃原设置时清空

**不可撤销。** 这一步会删除本板 Wi-Fi、密钥、授权、模块绑定、插件及规则、网桥配置和样本。板号、FCS 制造标记与已装固件保留。无需原机主密码，无法借此读取或迁移原资料。任何能物理操作 USB 的人也能执行此清除，妥善保管设备。

```powershell
$id = "c3-bh1750-010203040506"
python $tool --port $port --device $id clear --confirm-erase c3-bh1750-010203040506
```

等设备重启并重新枚举串口，再运行 `status`。必须看到 `unclaimed`。若断电，设备会在下次启动优先处理已记录的清除。一直失败时请停止配对并使用可信恢复包。转卖者可在此停止，交给买家自行认领。保留在原机主手机、电脑、NAS、S3 或网站上的记录不会被 USB 操作远程删除。

## 3. 新机主认领

```powershell
$id = "c3-bh1750-010203040506"
python $tool --port $port --device $id claim
```

- 请保存命令输出的 `ownershipId` 和 `readerId`，用于核对本次归属与读取端。硬件板号保持不变。私密文件含 `ownerKey`、`readKey`，不发给第二台网关，不放在云盘、仓库或日志中。遗失机主文件且没有可信备份时，只能清空后重新认领。
- 同一电脑保有旧凭据时，先确认设备已清空、原文件已单独妥善处理。需要覆盖该文件才用 `claim --replace`。此参数不能抢占已认领设备。整台电脑也转手时应清除原账户、数据盘、备份和本地密钥，不能把旧数据目录交给买家。
- 启动 Windows Gateway 管理，按需装回 BH1750 等模块并配置 Wi-Fi。也可在私人交互终端运行 `python $tool --port $port --device $id setup` 开启限时配网热点，每次开启密码都会改变。连上后在 `http://192.168.4.1` 配网。成功后约 20 秒关闭，最长 10 分钟。请勿分享终端截图。
- 在 FC 重新勾选信号。升级旧配置或更换归属后，先取消旧选择，再选一次。新机主需要新建云连接、归档目录和手机配对，不能复制旧二维码、配置或上传队列。

## 4. 在第二台 Gateway、NAS 或 S3 上读取

机主在自己电脑上经 USB 签发专用文件，每台一个，最多共 8 个读取身份，包含机主。不要把机主文件复制给借用的主机。

```powershell
python $tool --port $port --device $id grant --out "$HOME/private/nas-reader.json"
python $tool --port $port --device $id list
```

| 设置 | 实时读取 | Gateway 持久存储 | 转发与云端上传 | USB 管理 |
| --- | --- | --- | --- | --- |
| 未授权 | 否 | 否 | 否 | 仅查认领状态、确认清空及空板认领 |
| 默认 `grant` | 是 | 否 | 否 | 否 |
| `grant --allow-upload` | 是 | 允许 | 需另外设置目标 | 否 |
| 默认 `claim` | 是 | 允许 | 否 | 是 |
| `claim --allow-upload` | 是 | 允许 | 需另外设置目标 | 是 |

- Windows 默认将该读者文件置于 `%LOCALAPPDATA%\FluentControl\FcsGateway\access\<deviceId>.json`。Linux 和 Docker 置于宿主实际的 `$FCS_DATA/access/<deviceId>.json`，容器挂载只读即可。请先确认进程用户有权读取。Linux 上目录用 `0700`，文件用 `0600`。Linux USB 工具默认写入 `~/.fcs/access`，Host 默认读工作目录的 `data/access`，建议明确指定同一 `FCS_DATA` 或在命令前传 `--access-dir`。凭据之外还需单独设置节点地址。
- [S3](fcs-terminal-usb.md) 使用 `configure --reader`。手机经已授权的本地接入服务重新扫码。下游服务、云连接和脚本显式固定当前的 `ownershipId`、`readerId`。允许上传只放开本地权限，默认没有目标，不自动启用同步。
- 撤销某读者时用 `list` 核对编号，再执行 `python $tool --port $port --device $id revoke --reader <readerId>`，替换整个占位符。无需被撤销的网关在线。撤销时也会关闭临时热点并轮换传统 BLE 密钥。临时借用结束后须主动撤销，读者没有自动到期时间。
- `python $tool --port $port --device $id upload --allow-upload` 开放机主上传资格。去掉 `--allow-upload` 再运行 `upload` 可关闭。两者都更换机主读者凭据，原机主订阅、转发和归档配置需重新核对。其他授权需单独撤销。

## 5. 断线与交接的区别

C3 检测到 Wi-Fi 断开、重连或 IP 变化，以及主动重新配网时，丢弃本机历史、最新值、桥接样本、插件事件和旧请求挑战。自动采样开启时可能很快看到一条新读数。普通重连保留归属、配网和已授权的读者。陌生网关只能发现设备，拒绝其读取时不擦除任何人的配置。网络发现与挑战中可见板号和不含账户信息的标识。

**仅凭网络变化无法判断设备已经售出。** 未清除且仍能接触原网络或原授权网关时，旧权限仍可能使用。带回原 Wi-Fi 前先清空。旧网关在新归属下无法凭相同板号自动恢复。Gateway 归档代理发送积压数据前会核对授权和新鲜读数，失败时显示 `waiting_for_authorized_source`。原端已收到的记录、独立上传者和已发出的请求还需单独处置。

如果启用了云服务，原机主在网站使用通行密钥选择“停用并保留历史”，关闭旧连接、共享、待执行操作和写入。仅原账户可继续查看原有历史，遵循保留期。删除连接及历史是另一个不可逆操作。网站尚未部署时无需执行网站步骤。[历史与同步](fcs-history.md) · [云连接](fcs-cloud-link.md)

## 6. 两台网关验收

1. 用 A 认领并读取，B 未获授权时测试 USB、局域网和直接网页均看不到样本。给 B 临时读取权并确认无归档、导出和写入，再撤销。A 应继续服务。
2. 断开 Wi-Fi，改变传感器值，恢复原网络。确认 C3 不提供断开前或离线时的旧样本。检查 A 本地历史仍保留。未经授权的请求不能触发重置。
3. 用测试设备模拟卖家遗漏清除。B 离线清空、重新认领、安装模块。确保板号不变、归属与读者变化。恢复原 IP，让 A 自动重连，确认旧请求、旧二维码、旧上传权限不能获得 B 的新样本。
4. 独立恢复两侧公网，测试同一分钟的新旧读数、迟到回执与积压。检查两边的信号、历史、脚本、手机和共享均未串用。最后在测试板模拟清理中断和重启。

**使用边界**　C3 的 HTTP 通道校验请求与响应，报文内容未加密。仅在受信任的隔离网络中使用，不要映射到公网。读者获得明文后可能自行保存副本，软件留存政策不能约束第三方程序。预览版未提供物理防提取、Flash 安全擦除或对恶意固件和插件的保护。

## English quick reference

Use the matching preview firmware. Run `status` on a physical USB port. Claim only an unclaimed board. To take over an authorized second-hand board, confirm the complete hardware ID, erase it offline and wait for an unclaimed reboot. This destroys FCS user settings on the board. Reinstall trusted firmware first if its origin is uncertain. A new claim generates fresh credentials. Issue one reader file per Gateway and revoke it after temporary use. Keep owner credentials private. Uploads and remote actions need additional configuration.

A detected Wi-Fi reconnect drops board samples but retains the owner. A stranger cannot force a wipe over the network. Until the board is cleared it can still communicate with previously authorized Gateways. Retire any old cloud link separately. HTTP payloads are authenticated but unencrypted. Use a private LAN. No physical hardware acceptance or online deployment is implied.
