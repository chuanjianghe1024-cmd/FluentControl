# C3 认领、借用网关与二手交接 / C3 ownership and transfer

仅适用于配套开发预览固件和 Gateway。匿名使用仅限本机与获授权的局域网，不必注册或联网到云端。首次使用、订阅和手机配对均不启用云同步。新流程尚需 Windows 与实体 C3 验收。

## 首次使用，先选无线方式

1. 带出厂独立密码的新板通电，使用系统相机扫标签上的 Wi-Fi 码，或按标签密码连接配对热点。新版名称示例为 `FC-WU-DRW-NA`，旧版为 `FCS-xxxxxx`。名称只帮助识别，不能代替完整板号和授权验证。保持连接这个暂时不能上网的热点，打开 `http://192.168.4.1`，核对完整板号，确认认领。保存机主 JSON，然后配置家庭或办公室 Wi-Fi。手机操作时请将文件安全移至自己的电脑，不用聊天、邮件、网盘或公共目录中转。
2. 电脑与设备接入同一局域网。在 FC 选择本机网关，点“打开 FCS 设备管理”，也可运行 `FluentControl.FcsGateway.exe --manage`。在“C3 快速配对”选择导出的机主 JSON，点“验证并导入本机”。本机仅向局域网发现的地址发送签名读取请求，核对板号、归属、机主读者身份和上传权限。文件内容不会交给网站。没有发现设备时请检查无线客户端隔离，再点“扫描 USB / 局域网”。不支持新授权回执的固件需要更新或使用已保存凭据。
3. 导入仅接受标准 7 项机主文件，要求 `upload=false`。默认存入当前用户 `%LOCALAPPDATA%\FluentControl\FcsGateway\access`，采用当前用户专用文件权限。需要指定其他本机私有目录时，先停止 Gateway，在同一 Windows 用户下设置 `FCS_DATA` 为可信的本机绝对路径，再启动 Gateway 和手机接入工具。管理页不接收任意写入路径。不同授权不会被覆盖，原机主须先单独处理旧文件。核对导入成功后妥善保护原始文件和备份，删除不需要的副本。
4. 在 FC 自动调节页勾选光照信号。更换归属后取消旧订阅并重新选择。USB 管理会另行检查机主签名。需要安装模块时连接 USB，打开“管理设备 → 硬件模块”并试读。

**备用 USB 认领。** 仅对已安装支持认领固件的空板，接入 USB 数据线，核对“C3 快速配对”中的板号、COM 口和状态，点“USB 确认认领到本机”。Gateway 重新验证板号和空板状态，预检本机私有目录，保存机主文件，再用该文件签名核对读者。断线或保存失败时先刷新核对，不会自动重复认领或清空。裸芯片和来源不明的板子不能直接认领或因此取得刷写权限。

**同一电脑重新认领。** USB 清空或重装后，请等设备重启，重新扫描并核对 COM 口和完整板号。若空板对应的旧机主文件仍在本机，点“USB 重新认领”，按提示输入完整板号。只有确认有权替换这块板的旧机主文件时才继续。Gateway 再次检查空板和旧文件，获取新归属和读者后仅替换该板凭据并验证机主。不会删除历史或为新归属沿用旧订阅，请在 FC 重新勾选。若提示状态变化或结果未确认，先重新扫描，切勿直接重复清空。只读授权、文件损坏或板号不匹配时不提供此按钮。无线导入仍不会覆盖其他凭据。

**手机扫码。** 选中已授权、可读取 `ambient-01 / illuminance / lx` 的设备，点“手机配对”。本机核对权限并替换 `FCS_DATA/mobile-quick.json`，仅包含这一条信号的配置，`allowUpload=false`，无设备密钥。关闭旧接入工具，解压 FCW 的 `FCS-Mobile-Quick-Windows` 测试附件，以同一用户运行 `FCS-Mobile-Quick.exe`，在同一局域网用手机应用扫描工具提供的邀请码。设备出厂 Wi-Fi 码用于连热点，不能给手机应用授予订阅。管理页不会执行下载目录中的程序。

**匿名开机提示。** 新固件机主在 USB 验证通过后，可选“开启开机提示”并确认。仅在空闲启动时发送最长 120 秒的匿名蓝牙提示。默认关闭，已配网、正在采样或存在其他无线任务时不保证提示。它不授权读数、控制或重置。

## 二手设备或旧配置

**收到未清空的二手设备时，先接可信电脑，先清空，再配网。** 避免设备在原主人的 Wi-Fi 覆盖内上电。来源不可信、可能更换过固件或安装过陌生 Python 插件时，建议使用可信恢复包，通过 Gateway 核对实物与 FCS 制造标记后完整重装，再认领。普通清空只覆盖 FCS 管理的数据，无法证明固件可信。

有权交接时，使用可信 Windows 电脑和 USB 数据线。在本机管理页刷新，核对完整板号和 COM 口，展开“USB 交接 → 清空板上用户数据”，手动输入完整板号并确认。板子或归属变化会拒绝操作。此操作不可撤销，清除范围见下文。新版固件保留每板独立的配对热点名称和固定密码，家庭 Wi-Fi、原机主密钥和读者授权仍会清除。未预置固定热点密码的开发板首次清空时生成，以后沿用。原标签可继续用于连接热点。

管理页只在本机弹窗短时显示配对热点密码，关闭、切到后台或 60 秒后清除显示。重启后 10 分钟内按标签连接配对热点，核对板号后立即认领。**在空板配对窗口内，知道标签密码且在附近的人可能先完成认领。** 若旧机主也知道密码，请远离不可信设备并在可信环境操作，优先直接通过 USB 认领及配网。清空不删除其他主机、手机或网站已有数据。

## 区分三个热点

| 用途 | 开启方式 | 可访问的内容 |
| --- | --- | --- |
| 空板配对 | 支持出厂配对的空板通电，或交接清空后重启 | 标签对应的 `http://192.168.4.1`。每板独立随机密码为 10 位大写字母和数字，兼容已印制的 32 位小写十六进制密码。保管好标签和照片 |
| 网关热点 | 认领后自动生成此归属专用的名称和密码，默认关闭。可在首配成功、保存机主文件后开启，也可通过机主 USB 开启，可持续运行 | 最多 4 台设备。仅提供 UDP 发现及 `192.168.8.1:8766` 的签名读取，仍需单独的读者凭据。没有配网页，不提供 NAT 上网 |
| 临时配网 | 机主通过签名 USB `ap.start` 主动申请 | 限时配网页，每次另发临时密码。网关热点开启时先关闭，再申请临时配网 |

使用本机 Windows 管理页，在 **C3 快速配对 → 已验证机主的 USB 设备 → 网关热点** 选择查看、开启或关闭。只有点“查看网关密码”才显示该次归属的 20 位小写十六进制密码，60 秒后或切换页面、关闭窗口时清除显示。启停只显示状态。网关热点名称沿用标签名称的首尾音节，中段不同。例如出厂 `FC-WU-DRW-NA` 与本次归属 `FC-WU-PNY-NA`。清空后新的归属会使用新密码，不能沿用上一位机主的网关凭据。

批量制作时可由出厂工具选择 `nameIndex` 消除同批标签重名。0 或省略沿用原名，1–65535 用另一组音节和中段，网关热点也沿用所选音节。例如同一示例板在索引 1 时为 `FC-WO-A35-JU` 和 `FC-WO-PNY-JU`。按各自标签操作，无需手填索引。管理页会用板号和实际回执重新核验名称。旧式 `FCS-xxxxxx` 仅使用索引 0。

家庭 Wi-Fi 和网关热点都在 `192.168.8.x` 时，家庭网络优先，网关热点会暂停。请在有权限的情况下先更换家庭局域网网段，再核对热点运行状态。已配置 ESP-NOW 无线对端的桥也会优先使用无线资源，此时网关热点暂停。仅知道网关热点密码的设备不能操作配网、浏览读数、取得机主文件或重置设备。

## 命令行备用操作

[ownership_usb.py](../tools/gateway-adapters/ownership_usb.py) 适用于已有工具链和管理员。命令行清空不会向日志打印配对热点密码，需要直接无线重领时请使用上方管理页。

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

**不可撤销。** 这一步会删除本板 Wi-Fi、密钥、授权、用户模块绑定、插件及规则、网桥配置和样本。配套固件仅按本板有效的出厂光照地址重建标准 BH1750 预设。无预设、旧版未保存出厂地址或完整重装后，须手动安装。板号、FCS 制造标记与已装固件保留。无需原机主密码，无法借此读取或迁移原资料。任何能物理操作 USB 的人也能执行此清除，妥善保管设备。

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

On the same PC, rescan after a USB wipe or reinstall. If an unclaimed board still has a matching previous owner file on this PC, use the explicit USB reclaim action and type the full board ID. This replaces only that credential. Select the signal again in FC. Discovery, wiping and LAN import never replace a different grant.

A detected Wi-Fi reconnect drops board samples but retains the owner. A stranger cannot force a wipe over the network. Until the board is cleared it can still communicate with previously authorized Gateways. Retire any old cloud link separately. HTTP payloads are authenticated but unencrypted. Use a private LAN. No physical hardware acceptance or online deployment is implied.
