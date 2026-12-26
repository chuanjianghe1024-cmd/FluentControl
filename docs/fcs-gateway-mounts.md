# 跨网关只读挂载 / Read-only Gateway mounts

开发预览。可将另一个网关允许共享的本地信号挂到当前网关，继续用 FC 和 `subscriptions.read` 读取。导出和接收都需要手动配置，默认不启用。此方式与 [OPC UA 适配器](fcs-opcua.md) 独立，无需安装 OPC UA。

## 两台主机先跑通一条光照

这里以两台原生 Linux 主机为例。**A 是家里的接收网关，B 是工作室的来源网关**。B 连接一块带 BH1750 的 C3，A 只读取它的光照。运行程序前，确保 B 的管理页已登记这块 C3，且本机订阅能读到有效的 `ambient-01 / illuminance`。Windows 也可参与，下文列出差异。

| 项目 | A 家庭网关 | B 工作室网关 |
| --- | --- | --- |
| 进程 | Gateway、`collect`、SSH 客户端 | Gateway、`export` |
| 局部凭据 | `adapter-tokens/workshop.token`，仅用于写入 A 已授权的虚拟信号 | `gateway.token`，仅由 B 读取自己的 Gateway |
| 两端共用 | 独立的 `workshop-share.token` | 同一份 `workshop-share.token` |
| 目录身份 | `parentId` 与 B 的 `peer` 均填 A 的网关 ID | A 的 `gatewayId` 填 B 的网关 ID |
| 数据标识 | `ext-workshop-desk / ambient-01 / illuminance` | 真实设备 ID 与信号映射成 `workshop_lux` |

### 1. 准备本地网关与令牌

按 [Linux Gateway 说明](fcs-gateway-host.md) 安装同一版本的两台 Gateway。两端使用 Python 3.10+，保留 [gateway_mount.py](../tools/gateway-adapters/gateway_mount.py) 与同目录的 [common.py](../tools/gateway-adapters/common.py)。以下命令从源码根目录执行，示例沿用 systemd 单元的 `FCS_DATA=/var/lib/fcs-gateway`，网关 HTTP 仅在 `127.0.0.1:8767` 监听。若实际路径不同，统一替换所有 JSON 和命令中的路径。配置文件请放在源码目录之外。

两台主机分别以本机 Gateway 服务账号运行。请在每个新终端重新设置 `FCS_DATA`。

```sh
export FCS_DATA=/var/lib/fcs-gateway
umask 077
mkdir -p "$FCS_DATA/private"
cat "$FCS_DATA/gateway.id"
```

记下各自完整的 `gw-` 加 32 个小写十六进制字符。不要复制对方的网关数据目录。仅在 B 上创建一个供 A 使用的共享令牌，已有同名文件时下列命令会拒绝覆盖。

```sh
python3 - <<'PY'
from pathlib import Path
import os, secrets
path = Path(os.environ["FCS_DATA"]) / "private" / "workshop-share.token"
with path.open("x", encoding="ascii") as f:
    f.write(secrets.token_hex(32))
PY
```

经你控制的加密文件传输通道，将这一份令牌文件复制到 A 的同名位置。确保两端私有目录权限为 0700、文件为 0600。不要跨站点复制 `manager.token`、`gateway.token` 或本机适配器令牌。每个接收网关使用独立的随机共享令牌，切勿放入 URL、仓库或日志。`peer` 标识接收者，实际访问依赖持有该令牌。

### 2. B 只导出选中的信号

在 B 将 [导出示例](../deploy/adapters/gateway-export.example.json) 复制为 `$FCS_DATA/private/export.json`，替换整个 `peer` 占位值为 A 的网关 ID、`deviceId` 为 B 上真实 C3 的设备 ID。每条信号的别名在此授权中唯一。同一来源可使用多个别名，导出进程会合并重复的订阅请求。

```sh
python3 tools/gateway-adapters/gateway_mount.py export "$FCS_DATA" "$FCS_DATA/private/export.json"
```

保持此进程运行。它只在 B 的 `127.0.0.1:18769` 提供 `POST /mount`，通过 `subscriptions.read` 读取固定信号。返回内容仅含来源网关 ID、别名和采样数据，不转交设备管理权限。不要将序列号、IP 或个人信息写进别名。

### 3. A 授权接入并建立隧道

在 A 备份现有 `adapters.json`。若尚未配置，复制 [本地授权示例](../deploy/adapters/gateway-grant.example.json) 到 `$FCS_DATA/adapters.json`。若已有此文件，只合并 `adapters` 数组中的 `workshop` 项，保留其他授权和现有监听端口。将该项 `enabled` 改为 `true`，重启 A 的 Gateway，然后确认已生成 `$FCS_DATA/adapter-tokens/workshop.token`。详见 [适配器指南](fcs-adapters.md)。

在 A 另开终端，替换 SSH 账号和来源主机，确认 B 的主机指纹后保持隧道运行。

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18770:127.0.0.1:18769 user@source.example
```

A 的本机端口 18770 现在通往 B 的导出服务。也可以在 B 配置带受信任证书的 HTTPS 反向代理，只代理 `POST /mount` 到导出进程，将 A 的 `source.url` 改成 `https://source.example/mount`。不要代理到网关 `/rpc` 或管理页面，不要记录 Authorization 头。直接 HTTP 仅接受 `127.0.0.1` 加显式端口，禁止在局域网明文传输共享令牌。

### 4. A 创建挂载

在 A 将 [接收示例](../deploy/adapters/gateway-collect.example.json) 复制为 `$FCS_DATA/private/collect.json`，修改以下字段。

- `gatewayId` 填 B 的网关 ID，`parentId` 填 A 的网关 ID。`name` 和 `location` 只在本机用于展示。
- `source.url` 指向隧道入口，`source.tokenFile` 指向两端共用的共享令牌。
- `endpoint.port` 和 `endpoint.tokenFile` 分别对应 A 的 `listenPort` 和 A 自动生成的本地生产者令牌。
- `adapterId` 必须与 A 的 `adapters.json` 中 `kind=gateway` 的授权 ID 一致。`inputs` 除 `alias` 外的字段必须逐项匹配该授权，包括类型、单位和过期时间。`alias` 要与 B 导出的别名逐个对应。

```sh
python3 tools/gateway-adapters/gateway_mount.py collect "$FCS_DATA" "$FCS_DATA/private/collect.json"
```

同一目录仅运行一个 `collect` 进程，多条挂载统一放在其 `mounts` 数组内。管理页使用进程生成的 `mounts-state.json` 展示上下级关系，状态文件不授予读写权限。挂载进程需有权写入 A 的数据目录。

### 5. 验收与撤权

1. 在 A 的管理页刷新，按接入树找到工作室网关及 `ext-workshop-desk`。切换位置视图，确认仍是同一虚拟设备。FC 勾选该来源，遮挡 B 的 BH1750，检查光照变化方向。挂载在线仅表示上游读请求成功，还要检查具体信号是否可用。
2. 保持 B 与隧道运行，只断开传感器。检查过期后读数无效且值为 `null`，恢复后须有新鲜值才能继续使用。示例的本地信号有效期为 5000 毫秒，来源样本年龄和传输耗时会扣减剩余时间。
3. 暂停隧道或关闭 B 的导出进程。等待下一轮采集及管理页刷新，确认工作室挂载不可用，下级来源显示状态未知，其他分支正常。恢复连接后对比新样本。停止 A 的采集进程超过 15 秒后刷新，挂载状态应显示未知。
4. **撤权**时先停止 B 的导出进程，移除该 `peer` 授权和专用令牌。仍有其他授权时重启导出进程。两端令牌均在启动时读取，更换文件后要重启进程。A 停止采集并移除相应挂载配置，关闭专用隧道，禁用 `workshop` 授权并重启 A 的 Gateway。只重启仍有配置的采集进程。若已移除全部挂载，停机后可删除本机生成的 `mounts-state.json`。撤权不能收回对方已保存的历史。

## 层级、权限与平台差异

- 单个导出进程最多 16 个接收方，每方最多 16 路。单个接收进程最多 16 个挂载，根以下最多四层，父项须先声明。禁止自挂载、同源重复和循环。每个来源必须有独立的 `adapterId`、源端授权、令牌和可达路径。
- 在 A 依次挂载 B 和 C 时，可将 C 的 `parentId` 指向 B。A 仍须直接得到 C 的独立授权并连接 C。B 离线时该轮不再读取 C。禁止再次导出 `ext-` 虚拟设备，树形组织不会自动转授权限。挂载不允许配置 Wi-Fi、发包、刷写或安装插件。
- Windows 数据目录默认 `%LOCALAPPDATA%\FluentControl\FcsGateway`。导出端将示例的整个 `gateway` 对象改成 `{"pipe":true}`，与 Gateway 使用同一 Windows 用户。JSON 中的文件路径改为当前用户私有目录下的绝对路径，可用正斜杠。
- Docker 环境必须让各自的进程共享相应 Gateway 的网络命名空间和数据目录。容器内宿主 RPC 默认端口是 8080，SSH 隧道的环回地址也必须位于正确的网络命名空间。基础镜像未自动部署这些进程。不要将生产者端口映射到宿主公网。

## English

Run `export` on the source B and `collect` on A. Each peer needs an explicit read grant, a separate random token and an independent path over authenticated HTTPS or an SSH tunnel. Export only selected local signals under aliases. Keep Gateway credentials local and match each collector input to A's enabled `gateway` adapter grant, including its expiry. Tree placement gates reachability, never permissions. Indirect exports of `ext-` resources are disabled. Stop and restart affected workers when revoking access. Test expiry, disconnects, reconnection and revocation before relying on hardware.
