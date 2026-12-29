# FCS 本地历史和可选的云同步 / Local history and optional sync

开发预览，网站未部署。只需局域网即可采样、订阅、自动控制和查询本机历史。可选的 Python 进程独立读取同一条 [Gateway 订阅](fcs-subscriptions.md)。网站停机、磁盘不足、认证失败或队列积压都不会阻塞 Gateway。补传数据不进入实时订阅，不运行规则、唤醒或设备控制。

## 先绑定本机的读取授权

真实 C3 先按[设备归属与授权](fcs-ownership.md)完成认领或为这台 Gateway 签发独立授权。以下设备 ID、32 位小写十六进制的 `ownershipId`（示例全 1）和 `readerId`（示例全 2）都是占位值，须全部替换。使用本机 Gateway 的那份授权，不要复制另一台机器的读取身份。`history.json` 只填标识，禁止粘贴 `ownerKey`、`readKey`。其他设备省略两个归属参数。

仅 `storageAllowed=true` 的 C3 样本可写入日志。机主可以仅在本地记录。额外签发的普通访客凭据只用于实时查询，无法存盘。允许额外 Gateway 保存时，当前版本需显式签发 `--allow-upload`，这也允许它转发数据，实际云同步仍需另行启用。若只接受仅限本地的访客权限，请保持默认授权并跳过历史进程。

## 1. 先获得可靠的采样时间

新版 C3 在传感器转换完成时记录本次启动的随机标识、序号和单调毫秒。读缓存不改时间。设备重启或连续运行 24 小时后需要重新校时才能标记绝对时间。先检查电脑时间，在持有机主授权文件的可信电脑上关闭占用串口的程序，用真实 ID 替换下例。无需互联网。

```powershell
python -m pip install pyserial
python tools/gateway-adapters/clock_usb.py --port COM7 --device c3-bh1750-0123456789ab
```

Linux 可用 /dev/ttyACM0。此命令仅适用于声明 USB clock.sync 的新版设备。操作后恢复 Gateway 连接。USB 延迟和晶振漂移会带来误差，秒级比较前请校时。没有 UTC 时 C3 保留启动内时间。Gateway 用首次接收时间扣除已知样本年龄估算，标记 estimated。多个独立读取方可能落在相邻的秒内，建议先使用分钟粒度。校时无法把以前的估算变成精确时间。

## 2. 在 Gateway 所在主机记录

仓库根目录使用 Python 3.10+。先在本机验证能订阅目标信号。Windows 与运行 Gateway 的用户相同，Linux 使用只读 gateway.token。不要使用 manager.token。选择对应的一条初始化命令，目标目录应尚不存在。

```powershell
# Windows
python tools/gateway-adapters/history_agent.py init "$HOME/.fcs-history" --device c3-bh1750-0123456789ab --ownership-id 11111111111111111111111111111111 --reader-id 22222222222222222222222222222222
```

```sh
# Linux，按本机服务的实际端口与私有路径调整
python3 tools/gateway-adapters/history_agent.py init "$HOME/.fcs-history" --device c3-bh1750-0123456789ab --ownership-id 11111111111111111111111111111111 --reader-id 22222222222222222222222222222222 --token-file /var/lib/fcs-gateway/gateway.token --url http://127.0.0.1:8767/rpc
```

NAS 使用[可选 Docker Compose 配置](fcs-history-nas.md)。若只需要局域网，保持默认设置，跳过第 3 步。在一个终端运行记录进程，另一个终端查询。Linux 命令可换成 python3。

```powershell
python tools/gateway-adapters/history_agent.py run "$HOME/.fcs-history"
python tools/gateway-adapters/history_agent.py status "$HOME/.fcs-history"
python tools/gateway-adapters/history_agent.py read "$HOME/.fcs-history" --stream ambient --period 0 --limit 10
python tools/gateway-adapters/history_agent.py read "$HOME/.fcs-history" --stream ambient --period 60 --limit 10
```

- 初始化为光照 ambient-01 / illuminance，单位 lx。停止记录进程后编辑 history.json，重启生效。最多 16 个不同信号。每路选择 period 为 1 或 60 秒。查询参数 0 代表本地原始点。替换设备、改变单位或重新签发读取身份时须使用新的 `name`。日志绑定包含这两个标识，沿用原名称会被拒绝。更换机主请创建新的私有目录与数据库，不要把旧目录、备份或待发队列交给新机主。
- intervalMs 默认 500，可设 200 至 5000。它决定读取订阅的间距。传感器采样周期、Gateway 刷新间隔与主机负载也会限制实际点数。重复读取不重复计数。不保证保留每次硬件转换。
- SQLite WAL 存在本机私有目录。每路最多保留 24 小时或 2 万个原始点。秒级和分钟级各最多 5 万个窗口，最长期限分别为 24 小时和 30 天，预留 30 秒过期余量。默认主库上限 128 MiB，可设 16 至 2048 MiB。另预留日志、临时文件和文件系统空间。触及 80% 后优先回收旧原始点和无需上传的汇总，必要时丢弃最旧的待发记录。存储未加密，保护好本机账户、磁盘与备份。
- status 的 last_ms 为最后采样 Unix 毫秒，pending 包含未闭合的可上传窗口，ack 为已确认窗口的最大起点秒数。missed 表示无效、逆序或授权边界冲突等被跳过的观测次数，discarded 表示过期、回收或切换授权时移除的待发窗口数。local_only 表示本地模式。断电重启后只补交已提交的本地窗口。

## 3. 需要云历史时再开启

需要自行部署兼容的 FCW 网站，按顺序应用迁移至 `008_account_rights.sql`。C3 还需 `uploadAllowed=true`。先按[配对指南](fcs-cloud-link.md)执行 init、网页认领、pair 与指纹核对。每个需要归档的物理设备对应一个经确认的链接。只有配对功能需要控制站点的登录凭据。无需启用实时遥测和远程命令。

1. **PC 或 Linux** 安装配对指南中的 cryptography。在配对目录的 link.json 顶层添加 `"archive": true`，保留 telemetry 为 false 及空 allow 即可只发历史。在 history.json 对应的 streams 条目中增加下面的 cloud 字段。directory 使用配对目录绝对路径，linkId 填配对目录 link.json 的 id。`link.json` 和该条 `streams[]` 的设备及归属、读取者必须完全一致，否则禁止发送。重启 history_agent。无需另行启动 cloud_link 的 run。
2. **手机** 先在 FCW 手机接入服务的 `gateway.json` 为对应信号固定该 Gateway 的 `ownershipId` 和 `readerId`，并显式设 `"allowUpload": true`。更换读取身份后需要重新扫码。在网页「设备与共享」对同一链接和信号创建一份单独的直传授权。用通行密钥确认，在手机前台订阅该信号并核对站点、单位、别名和周期，导入授权后确认。只上传本次授权后的新数据。授权与待发队列仅在内存，最多 1440 个窗口，结束进程后需重新授权。原生和跨平台手机应用都需连接局域网手机接入服务才能读取真实设备。
3. **S3** 为 S3 签发允许上传的独立 C3 读取凭据，在网站单独签发一份 60 秒授权，通过 [USB 工具](fcs-terminal-usb.md)执行 archive。可用局域网 NTP。未完成授时前本地采样继续。每路本地历史在 PSRAM 约 60 分钟，单路待传最多 180 个分钟窗口。重启丢失内存记录，授权存入 NVS，停用请执行 unarchive 并在网站撤销令牌。预览版需防止他人物理接触板卡。

```json
{
  "name": "ambient", "deviceId": "c3-bh1750-0123456789ab",
  "ownershipId": "11111111111111111111111111111111", "readerId": "22222222222222222222222222222222",
  "sensorId": "ambient-01", "signalId": "illuminance",
  "period": 60, "unit": "lx",
  "cloud": {"directory": "/home/me/.fcs-link", "linkId": "87654321-4444-4abc-8abc-0123456789ab"}
}
```

站点只接收授权后完整的时间窗口。跨越配对或直传授权开始时刻的首个窗口会被确认并跳过，完全早于授权的数据会导致整批返回 422。换机主时应在原账户执行「停用并保留历史」或删除旧链接，新机主自行认领全新链接。

**同一机主为同一物理信号使用同一链接、别名、单位和周期。** 不同传感器不要共用别名。服务器按链接、别名、周期和 UTC 窗口起点唯一写入，保留样本数更多的一份，平局优先配对 Gateway，其后按固定标识决胜。两份各自残缺的汇总不会逐点求并集。云端没有单次读数的启动标识、设备 ID 或原始高频序列。秒级最多保留一天，分钟级最多保留 30 天。已分享的实时读数不授予查看历史的权限。

PC 发送器单独运行，每次至多 60 个窗口。只有通过校验的回执才推进确认。未确认的数据在本地期限内重传。较晚到达且采样时间递增的新点可修订已发窗口。旧回执不确认新版本。网络失败退避加抖动，连续三次后同站点熔断，到期仅一次探测，常规等待最高 300 秒，尊重服务器 Retry-After。授权或参数冲突会暂停对应信号。修正后重启。更换账户或链接会丢弃旧待发队列。关闭时先停止进程，移除 cloud 和 archive 授权，再启动本地记录。不会回填关闭期间的本地历史。

## 验收

- 保留旧日志及旧配置，在测试板更换读者后检查 `last_ms` 不再推进。旧日志仍须保存在原主机的私有目录。验证新用户从空目录开始，无法通过同一硬件 ID 获得旧链接的历史。

- 仅断公网，保留 Wi-Fi 和 LAN。调节光线并检查 FC 实时值、手机曲线和本地 last_ms。断开传感器后不能用历史假装在线。
- 同一数据连续读取，检查 sequence、boot 与 ms 均不变。重启 C3 后 boot 改变，重新校时后 clock 回到 synced。
- 开启独立上传后中断外网，检查 pending 增加。重启记录进程，恢复网络，待补传后验证同一分钟只保留一条。另用两个不同传感器验证不会互相覆盖。
- 仅撤销手机授权，验证手机暂停发送，局域网仍可查，S3 和主机不受影响。长时间离线请检查 discarded。

## English

Run the optional journal on the Gateway host with the platform-specific init command above, then run and query it locally. No account is required for local history. For physical C3 devices replace all three example IDs with those from this Gateway’s approved grant. Local logging requires storage permission and uploading requires upload permission. Start a new journal and a new site link for a new owner. A calibrated C3 timestamps conversions in UTC. Otherwise the Gateway marks estimates. The journal does not replay history into live subscriptions. Explicitly grant optional uploads per signal after pairing. Use distinct credentials for mobile and S3 with matching stream aliases, units and periods. The server selects one aggregate per UTC window. Phone and S3 queues are volatile. See the acceptance checks above before field use.
