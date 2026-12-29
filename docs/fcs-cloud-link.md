# FCS 网站配对与远程控制 / Optional cloud link

**预览功能，默认关闭。** [cloud_link.py](../tools/gateway-adapters/cloud_link.py) 在常在线的电脑或 Linux 主机上独立运行。它主动连接你指定的网站，无需向公网开放 Gateway、C3 或路由器端口。安装 FC、启动 Gateway 和单独运行一块 C3 都不会自动启用它。网站需要配套的账户、通行密钥与 `/api/fcs/link` 接口，本指南不表示公共站点已经部署。

先按[设备归属与授权](fcs-ownership.md)在本机 Gateway 完成 C3 配对，再在网站认领链接。网站需按顺序应用 FCW 迁移至 `008_account_rights.sql`。每份本地配置固定一台设备、本次归属、一个读取者和一个网站账户。

- 真实 C3 的 `run` 每次轮询前都要读到与授权匹配且有效、新鲜的 `ambient-01 / illuminance`，还要求 `storageAllowed=true`。未安装该模块、读数失效或读取身份变化时，网站控制会离线。
- 启用任意控制动作还要求机主权限 `controlAllowed=true`。开启光照上报或历史同步需要 `uploadAllowed=true`。附加读者即使可以上传，也不能执行控制。

| 本地授权 | 能力与条件 |
| --- | --- |
| `telemetry: true` | 通过已有 [Gateway 订阅](fcs-subscriptions.md) 读取这块板子的 BH1750 光照。Windows 走同用户管道，Linux 走回环只读 RPC。 |
| `allow` 包含 `wol.send` | 本机向预先设置的局域网电脑发送一次 UDP 魔术封包。网站只能请求 `desktop`。关机的电脑无法运行发送程序，请把它放在另一台常在线主机上。 |
| `allow` 包含 `sampling.set` | 仅 Windows 同用户 Gateway 和 USB 直连的已绑定 C3。启用 `ambient-01` 采样，周期限 1、5、10 或 60 秒。 |
| `archive: true` | 仅允许另行配置的[本地历史进程](fcs-history.md)提交秒或分钟汇总。独立于遥测、共享和命令。 |

## 首次配对

1. 在 Gateway 管理页核对物理设备的完整 `deviceId`。挂载、ROS、蓝牙等 `ext-*` 虚拟资源不能绑定。启动实时连接前，先确认本地订阅能读到 `ambient-01 / illuminance`。
2. 使用 Python 3.10+ 私有虚拟环境，从 FC 源码根目录运行。保留同目录的 `common.py` 和 `gateway_mount.py`。替换示例域名、设备 ID、`ownershipId`（全 1）和 `readerId`（全 2），后两项是本机授权产生的 32 位小写十六进制标识。不要输入 `ownerKey` 或 `readKey`。其他设备省略这两个附加参数。域名须为浏览器实际使用的 HTTPS 来源，不带路径或末尾斜杠。选择位于仓库外、**尚不存在**且仅本人可访问的目录。以下命令使用 Linux 或 macOS 终端的路径写法，Windows PowerShell 可将 `"$HOME/.fcs-link"` 换成 `"$env:LOCALAPPDATA\fcs-link"`。

```sh
python -m pip install cryptography
python tools/gateway-adapters/cloud_link.py init "$HOME/.fcs-link" --origin https://control.example --device c3-bh1750-0123456789ab --ownership-id 11111111111111111111111111111111 --reader-id 22222222222222222222222222222222
```

3. `init` 离线创建 `link.json` 和 `link.token`，只显示一行认领码。登录可信站点的本人账户，打开 `/fcs` 的“认领设备”，输入认领码、显示名称与位置分组，再按提示登记并验证支持 ES256 的通行密钥。将认领码视作一次性密码，避免录屏或粘贴到工单。**不要上传令牌、配置目录或 Gateway 凭据。**
4. 在认领后 24 小时内回到本机执行配对。独立核对网页和本机显示的账户 ID 及所有者公钥 SHA-256 指纹，完全相同后输入网页上全部 64 位十六进制字符。指纹不同、账号不对或网站来源可疑时按 Ctrl+C 取消。

```sh
python tools/gateway-adapters/cloud_link.py pair "$HOME/.fcs-link"
```

核对通过后，客户端把账户 ID 和公钥指纹发给网站确认。仅在收到成功回执后才写入 `owner.json`，固定公钥、账户、来源、设备 ID、`ownershipId`、`readerId` 和凭据摘要。未收到回执且没有生成 `owner.json` 时，请在确认网站与账户无误后重新运行 `pair`。已完成配对的设备可以稍后再授权并运行，未确认的认领超过一天后可能被清理。重复配对不会覆盖它。Linux 要求配置、令牌和绑定文件归当前用户，文件权限 0600，目录权限 0700。Windows 请使用私有本地目录并检查 ACL。不要同步到共享磁盘、云盘或版本库。

## 按需授权和运行

保留 `link.json` 自动生成的标识和令牌路径，只修改所需字段。默认 `"telemetry": false`、`"allow": []`，两项都关闭时 `run` 拒绝联网。每次本地修改后重启程序才会生效。

**先验证唤醒。** 将下面字段合并到 `link.json` 根对象，替换目标有线网卡的 MAC 和实际私网网段。程序按网段计算广播地址，端口固定为 UDP 9。真实 C3 即使仅启用唤醒也要连接本机 Gateway。Windows 使用同用户管道，Linux 请填入下方的 `gateway` 对象，保持 `telemetry` 为 `false` 即可关闭光照上报。目标电脑需要开启固件和网卡的网络唤醒功能，发送端所在网络须能送达广播。

```json
{
  "allow": ["wol.send"],
  "desktop": {"mac": "02:00:00:00:00:01", "subnet": "192.168.1.0/24"}
}
```

**分享光照。** 将 `telemetry` 改成 `true`。Windows 保留 `"gateway": {"pipe": true}`，使用同一用户先启动 Gateway。Linux 按[宿主配置](fcs-gateway-host.md)替换回环端口与本地只读令牌的绝对路径，切勿使用 `manager.token`。只分享数据时保持空的 `allow`。

```json
{
  "telemetry": true,
  "gateway": {
    "url": "http://127.0.0.1:8767/rpc",
    "tokenFile": "/var/lib/fcs-gateway/gateway.token"
  }
}
```

**修改采样。** 确认 Windows Gateway 能通过 USB 查询这块 C3，再把 `sampling.set` 加入 `allow`。仅采样控制使用 `["sampling.set"]`。如同时允许唤醒，使用 `["wol.send","sampling.set"]` 并保留本地 `desktop`。Linux 无此设备写权限。

```sh
python tools/gateway-adapters/cloud_link.py run "$HOME/.fcs-link"
```

1. 看到网站显示在线后，检查账号、动作和具体参数，再按网站提示逐次验证通行密钥。申请到交付最长 30 秒，超时后请检查回执再重新申请。每个动作执行尝试后在当前进程内冷却 30 秒。
2. `sent` 代表本机已发包，请另行确认电脑开机。`applied` 代表 Gateway 返回的 USB 回执匹配设备、传感器和周期，可再用本机 `sampling.get` 确认。`rejected` 表示签名、参数、时效或授权检查未通过。`unknown` 或回执丢失时先核对实际设备，程序不会自动重试命令。
3. 测试权限时，可先仅允许光照，确认控制被拒绝。断开 USB 后确认采样不会切换到 Wi-Fi 写入。按 Ctrl+C 关闭客户端并确认网站显示离线。要换所有者、设备或密钥，先停止旧客户端、在网站撤销原绑定，再在新的私有目录重新认领和配对。

## 转让、撤权与旧历史

先停止 `cloud_link` 和上传进程。用原机主账户在网站选择「停用并保留历史」并验证通行密钥，站点将清除最近读数、共享者、直传授权与待处理命令，拒绝旧链接再次配对或上传。原机主仍可在保留期内查看自己的历史，也可删除连接及历史。已交付的动作无法撤回。旧链接 ID 和凭据摘要即使删除后也不可复用。

更换读取者或归属后，在新的私有目录重新执行 `init`、网页认领和 `pair`。不要改写旧 `owner.json` 让链接跟随设备。网站停用和本地清除分别执行，离线清除不会删除网站与其他主机已有的记录。二手设备接收方无需取得卖家的云端口令，按[归属清除流程](fcs-ownership.md)重新认领即可。

## 实时遥测与命令的数据边界

以下为 cloud_link run 的实时行为。历史启用、补传、去重和查询见[单独的归档流程](fcs-history.md)。

- 云端请求只向指定 HTTPS 来源的 `/api/fcs/link` 发送 POST，校验证书，忽略代理环境变量，不跟随重定向。认领码由随机 UUID 和令牌文本的 SHA-256 摘要组成。客户端在 HTTPS 请求头中以 Bearer 方式向所选网站提交原始专用令牌。网站可以看到客户端公网地址和连接时间。
- 正常约每五秒轮询一次，失败后退避至最多 120 秒，每次附上本机固定的账户 ID 和公钥指纹。网站在接收样本前校验两者。首次确认所有者后，开启共享才会在后续轮询中附加 `value`（lx）、`ageMs` 和 `sequence`。跳过重复、过期、无效或超过 60 秒的读数。设备 ID、局域网地址、MAC、历史记录、插件及其他传感器数据不在采样载荷内。掉线不缓存补传，云端显示可能延迟或缺样。需要实时控制请继续用本地订阅。
- 网站只展示最近一天内最后一条样本，并由清理任务移除过期数据。关闭遥测后，上一条读数在到期前仍可能可见。只读共享会向指定账户开放网站链接编号、所有者账户 ID、名称、位置分组、连接状态和最近读数。请使用不暴露真实住址的分组名。撤回授权无法收回对方已经保存的记录。
- 云端传递命令，本机依据固定的所有者公钥独立校验 [WebAuthn 断言](https://www.w3.org/TR/webauthn-3/#sctn-verifying-assertion)。要求准确的网站来源、RP 域名、用户在场及用户验证标志。签名挑战绑定链接 ID、所有者 ID、本机随机数、动作、参数和本次命令的唯一 UUID。即使短时间内再次申请相同操作也要重新验证。随机数只存于内存，最长 60 秒，收到命令后在执行前作废。连接失败或连续会话中断时更换随机数。
- 这套机制仍依赖配对时的网站和账户可信、浏览器页面正确展示待签动作、本机账户及程序未被篡改。通行密钥验证本身不能保证网页将实际动作如实展示。不要批准意外弹出的验证。局域网唤醒报文本身无账户验证，请在受控私网使用。网站能读取自愿上传的数据，服务端保留与删除策略由该站点管理。

## English quick start

This optional preview runs on a separate, always-on host. It requires the matching HTTPS account site, a user-verifying ES256 passkey and Python 3.10+ with `cryptography`. FC and standalone C3 firmware do not start the link. Keep the directory private and outside source control. Run the commands above from the source root with your actual origin and physical C3 ID.

1. `init` creates local credentials offline. Enter only the one-use claim code on your trusted account page. Keep all token files private.
2. Run `pair` within 24 hours. Compare the account IDs and SHA-256 fingerprints, then enter the full fingerprint from the account page. The owner key and binding are pinned locally only after the site confirms the account and key digest. Enable actions later if desired.
3. Edit only the policy settings in `link.json`. The default policy enables nothing. Allow `wol.send` for one locally specified desktop, `sampling.set` for the paired USB C3 through the same user's Windows Gateway, or enable opt-in BH1750 telemetry with the local Gateway. For physical C3 devices, pin the current ownership and reader IDs at initialization. Even wake-only sessions require a fresh authorized light sample from the local Gateway. Linux needs the loopback reader token. Controls require the owner and uploads need separate permission.
4. Start `run`. Review each action and value before authenticating. The site allows up to 30 seconds for confirmation and delivery. Each command has a unique ID covered by the signature, even for repeated actions. A sent packet does not confirm a successful wake. Check the device if a result is unknown. Commands are never retried. Stop with Ctrl+C, revoke the old binding on the site and use a fresh directory for replacement credentials.

Retire a link with the original account passkey to keep private history and stop further access. Never reuse its credentials for a different owner. The link verifies the pinned owner's assertion locally. It still depends on the integrity of the website's action display and the local account. The site receives the dedicated bearer token via HTTPS and can read any shared lux samples. The latest reading remains visible for up to one day, including to permitted readers, even after telemetry stops. No inbound management port is required.

### Cloudflare

网站页面、账户验证、设备接口和每 5 分钟的过期清理可在同一个 Cloudflare Worker 运行。数据库沿用站点的 PostgreSQL，Hyperdrive 必须关闭查询缓存。正常情况下，每台常在线设备每天约 17,280 次心跳，每次走一条数据库调用。配对、控制、网页请求、定时清理另计。请按实际套餐和站点其他流量预留配额。

The website, device endpoints and five-minute cleanup job use a single Cloudflare Worker with the site's PostgreSQL database behind uncached Hyperdrive. The local link initiates outbound HTTPS requests every five seconds, backing off to at most 120 seconds on failure. Budget for 17,280 heartbeats per continuously connected device per day plus other requests. Keep USB, UDP, local RPC and all device secrets on the local host.
