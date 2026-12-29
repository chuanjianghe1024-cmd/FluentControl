# 在 Windows 或 Linux Gateway 挂载 S3 桌面助手

开发预览，默认关闭。S3 可以独立读取本地 C3，配置中保留 `parent: null` 即可。需要上级网关时，由 S3 主动连接指定主机。本文示例把书桌光照挂到上级网关，再把上级的一路走廊光照送回 S3 屏幕。FC 仍然只订阅网关里的信号。先跑通数据，再选择是否启用语音。

## 1. 准备主机与身份

按 [Gateway 说明](fcs-gateway-host.md) 启动本机网关，保留数据目录里的 `gateway.id`。从 S3 本地 USB 设备信息取得另一份 `gatewayId`。两者均为 `gw-` 加 32 个小写十六进制字符，不能相同。以下命令在 FluentControl 仓库根目录以 Gateway 运行用户执行，使用 Python 3.10+ 标准库。示例路径适用于原生 Linux 服务。每个终端都要设置 `FCS_DATA`。

```sh
export FCS_DATA=/var/lib/fcs-gateway
umask 077
mkdir -p "$FCS_DATA/private"
cat "$FCS_DATA/gateway.id"
python3 - <<'PY'
from pathlib import Path
import os, secrets
for filename in ("terminal.token", "terminal-mount.token"):
    with (Path(os.environ["FCS_DATA"]) / "private" / filename).open("x", encoding="ascii") as f:
        f.write(secrets.token_hex(32))
PY
```

配置和密钥由部署者在本机创建，不随软件附送。私有目录限服务用户访问。两个新令牌分别供 S3 和本机采集器使用，生成命令拒绝覆盖已有文件。请勿提交到仓库、贴入日志或放入 URL。

给主机保留局域网地址，在本地 DNS 中将 `fcs-gateway.home.arpa` 解析到该地址。以下 OpenSSL 示例仅供首次测试使用，生成前确认没有同名文件。替换 IP 和域名，并保证 S3 能解析主机名、访问授时服务和验证证书。

```sh
openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days 365 \
  -subj "/CN=fcs-gateway.home.arpa" \
  -addext "subjectAltName=DNS:fcs-gateway.home.arpa,IP:192.168.1.10" \
  -addext "basicConstraints=critical,CA:TRUE" \
  -keyout "$FCS_DATA/private/terminal.key" -out "$FCS_DATA/private/terminal.crt"
```

将公开证书 `terminal.crt` 的完整 PEM 和 `private/terminal.token` 的 64 位小写十六进制内容通过本地配置交给 S3。主机保管私钥、`terminal-mount.token`、`adapter-tokens/terminal.token`、`gateway.token` 和 `manager.token`。这些令牌用途不同，不能互换。只允许可信网段的终端访问主机 TCP 18771，采集器、RPC 和生产者端口留在本机。

## 2. 明确两个方向的信号

| 数据方向 | S3 侧 | 主机侧 |
| --- | --- | --- |
| S3 → 上级 | `children` 中 C3 的光照别名设为 `desk`，`share: true` | `imports` 接收 `desk / illuminance`，采集器发布到 `ext-terminal-desk / ambient-01 / illuminance` |
| 上级 → S3 | `parent.imports` 配置 `{"alias":"hall","signalId":"illuminance"}` | `exports` 指定上级已登记的真实设备 ID、传感器 ID、信号 ID 和别名 `hall` |
| 面板状态 → 上级 | 同步时报告静音和模块列表 | `mount.status` 选择发布哪些布尔值到 `ext-terminal-panel / panel` |

**只有一块 C3 时**，先将主机的 `exports` 和 S3 的 `parent.imports` 都设成 `[]`，删除主机配置里的整个 `gateway` 字段。这样只测试书桌方向。S3 的 `parent` 还需填入上级 `id`、`host`（证书对应的域名，不加协议或路径）、`port`（18771）、`timeHost`（可用的授时主机）、`ca`、`token` 和 `voice: false`。S3 连接上级无需开放自己的局域网查询。

主机每方向最多四条传感器信号。别名须匹配 `[a-z][a-z0-9-]{0,15}`，双向不能重名，保留 `muted`、`display`、`touch`、`microphone`、`speaker`。可用信号为光照 `illuminance/lx`、温度 `temperature/Cel`、湿度 `humidity/%` 和布尔量 `closed/1`、`motion/1`。上级只返回授权的本地信号和别名，禁止再次导出 `ext-`。固定有效期为 5 秒，上级来源的 `maxAgeMilliseconds` 若小于 5000 就跳过该值。

## 3. 配置并启动

1. 复制 [主机策略](../deploy/adapters/terminal-host.example.json) 为 `$FCS_DATA/private/terminal-host.json`。用 S3 的 ID 替换 `gw-333…`，修改 `listen.address` 为主机实际局域网 IP。按上表选择信号，若保留走廊光照，按[设备归属与授权](fcs-ownership.md)把通用模板中的 `exports[]` 对应项替换成下面的真实 C3 映射。设备 ID、全 1 和全 2 为占位值，分别换成上级 Gateway 本机获准的 `deviceId`、`ownershipId`、`readerId`。订阅读数须有存储和上传权限，身份不符时该路不会发给 S3。把 `enabled` 改为 `true`。

   ```json
   {
     "alias": "hall", "deviceId": "c3-bh1750-0123456789ab",
     "sensorId": "ambient-01", "signalId": "illuminance",
     "ownershipId": "11111111111111111111111111111111",
     "readerId": "22222222222222222222222222222222"
   }
   ```

2. 将 [授权示例](../deploy/adapters/terminal-grant.example.json) 的 `terminal` 条目合入 `$FCS_DATA/adapters.json` 的 `adapters` 数组，保留已有授权及端口。首次使用可直接复制该文件。确认范围后只启用所需授权，重启 Gateway，让它生成 `adapter-tokens/terminal.token`。
3. 复制 [采集策略](../deploy/adapters/terminal-collect.example.json) 为 `$FCS_DATA/private/terminal-collect.json`。将 `gatewayId` 改为 S3 的 ID，`parentId` 改为上级 `gateway.id` 的内容。核对 `endpoint.port` 与 `listenPort` 一致，`source` 指向本机 `mount` 的端口和令牌。每个 `inputs` 条目的别名应与主机接收的别名或选中的状态对应，其余字段须与本机授权逐项匹配。增删信号时同步调整三份配置。
4. 分别在两个终端运行以下命令。已有 [挂载采集器](fcs-gateway-mounts.md) 时，将新条目合并到原来的 `mounts`，沿用原配置路径重启。一个数据目录只运行一个 `collect`。每块 S3 分配独立的主机进程、端口、授权 ID、虚拟设备 ID 和令牌。

```sh
python3 tools/gateway-adapters/terminal_gateway.py "$FCS_DATA" "$FCS_DATA/private/terminal-host.json"
```

```sh
python3 tools/gateway-adapters/gateway_mount.py collect "$FCS_DATA" "$FCS_DATA/private/terminal-collect.json"
```

只让 S3 读取上级或使用语音时，主机设 `imports: []`、移除 `mount`，并在 S3 关闭所有 `share`。跳过授权、采集策略与第二个进程。不会生成 S3 挂载分支。

**Windows** 使用与内置 Gateway 相同的用户。数据目录默认是 `%LOCALAPPDATA%\FluentControl\FcsGateway`。在 PowerShell 设置 `$env:FCS_DATA = "$env:LOCALAPPDATA\FluentControl\FcsGateway"`，按上述 Python 代码创建令牌，可将代码保存为本地脚本后执行。将 JSON 路径改成用户私有目录的绝对路径，可用正斜杠。导出时将主机策略的整个 `gateway` 替换成 `{"pipe":true}`。确保证书对应的主机名可解析，并以当前用户启动 Gateway。

```powershell
py -3 tools/gateway-adapters/terminal_gateway.py $env:FCS_DATA "$env:FCS_DATA/private/terminal-host.json"
py -3 tools/gateway-adapters/gateway_mount.py collect $env:FCS_DATA "$env:FCS_DATA/private/terminal-collect.json"
```

## 4. 接口边界和验收

终端侧只开放两个 HTTPS POST 路径。每次请求使用独立链路的 `Authorization: Bearer <token>` 与固定 `Content-Length`，不接受分块请求。采集器仅通过 `127.0.0.1:18772/mount` 获取已筛选的读数和状态。此链路没有写设备、安装插件或远程执行命令的入口。

- `/v1/sync` 使用 `application/json`，请求和响应各不超过 4096 字节。请求含 `protocol=fcs-terminal/1`、`gatewayId`、`parentId`、`bootId`、`sequence`、`muted`、`modules`、`samples`。响应回显前五项，另含 `samples` 和布尔型 `voice`。双方样本仅含 `alias`、`signalId`、`valueType`、`unit`、`value`、`ageMs`、`sequence`。每次启动用新的 32 位小写十六进制启动 ID，同一次启动的同步序号须严格递增。进程内记录已退出的启动 ID，连续更换 64 次后须重启主机脚本。
- `/v1/voice` 仅供 [已启用语音的终端](fcs-terminal-voice.md)。主机配置增设 `assistFile` 指向本地语音策略，S3 启用语音并解除静音。请求用 `X-FCS-Boot`、`X-FCS-Sequence` 绑定最近 15 秒内最后一次同步，每次同步最多使用一次。`application/octet-stream` 请求体为 0.2 至 5 秒的 PCM16LE 单声道 16 kHz，响应含最多 64 个可打印 ASCII 字符的 `text` 和最多 6 秒同格式 PCM 的 Base64 `audio`，无音频时为空字符串。静音和断线期间不排队重放。启用前检查本机语音服务的隐私与日志设置。

验收时先在管理页刷新接入树，查看 S3 和 `ext-terminal-desk`，在 FC 选中其光照，遮住传感器并观察变化。切换静音，检查 `ext-terminal-panel` 对应值。若已启用回传，确认屏幕上的 `hall` 随走廊传感器变化。

断开 C3，确认过期值不再有效。断开上级网络，确认 S3 仍可显示本地有效读数。上级超过 15 秒没有同步后，采集器下一次轮询应显示分支离线。撤权时先移除或替换 `private/terminal.token`，旧凭据无法继续同步。停止主机脚本，移除对应挂载和授权，重启受影响的进程。新凭据需同步更新 S3。授权变更无法撤回已保存的历史。

运行 `python3 -m unittest discover -s tests/fcs-adapters -p test_terminal_gateway.py -v` 验证模拟链路。TLS 测试需要 OpenSSL 命令行。脚本测试使用本机模拟的 Gateway RPC 和生产者接收端，实板的 Wi-Fi、授时、屏幕、音频及断线恢复仍需验收。

## English

Standalone mode needs no host. To attach an S3, provision its actual Gateway ID, the parent ID, a trusted PEM certificate and a unique terminal token. Start the opt-in HTTPS host. To publish selected child readings, enable the matching local Gateway grant and add the loopback source to the single existing mount collector. The host can separately export selected local signals to the display. Keep local producer, manager and RPC credentials on the host. Voice is optional and cannot execute actions.
