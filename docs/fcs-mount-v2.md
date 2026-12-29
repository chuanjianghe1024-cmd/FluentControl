# FCS 网关挂载与控制协议 · fcs-mount/2

**开发预览 · 2026-12-26 · 直连父网关控制**　[只读挂载部署](fcs-gateway-mounts.md) · [设备树](fcs-gateway-tree.md) · [统一订阅](fcs-subscriptions.md) · [English summary](#english)

挂载后，父网关把子网关开放的信号纳入自己的设备树。FC 可以照常勾选订阅。子网关另行决定每个父网关可以执行哪些动作。**多个父同时读，本机保留操作权，整个子网关同时至多一个直接父可以操作。**

## 1　用书房网关举例

书房 C 是一台通过 USB 连接 C3 的常开 Windows 小主机。A、B、D 各自挂载 C。这里的“父”接收资源，“子”提供资源，所有权限都在子端配置。

| 使用者 | 看得到的资源 | 已授权动作 | 此刻能做什么 |
|---|---|---|---|
| C 本机 | 本地目录 | 原有本机操作、调整父顺序、暂停父控制 | 依照本地权限操作 |
| A 家庭 NAS，顺位 1 | 书桌光照 | 唤醒书房电脑，设定采样周期 | 当前主控，可订阅并执行两项动作 |
| B 备用树莓派，顺位 2 | 书桌光照 | 仅唤醒书房电脑 | 当前候选，可订阅 |
| D 展示屏网关 | 书桌光照 | 无 | 只读，不参加选主 |

假设 A 失联，B 在租约到期后接替。B 只能唤醒电脑。A 恢复后重新订阅，不能抢回控制，也不能因为只有它能设置采样而临时获得写权。C 本机仍能调整采样。需要主动换主时，在 C 暂停父控制并等到确认，调整顺序，将 B 放在首位，再恢复。

### 接入、归属与转授

- 每台网关使用自身的 `gatewayId`，由 `gw-` 加 32 位小写十六进制组成。直连边以 `(source, peer)` 标识。`source` 是子网关，`peer` 是父网关。网络地址和显示名称可变。标识本身不能用来认证。
- C 向 A 导出选中的信号别名。A 在本地映射为稳定的 `ext-` 虚拟设备，继续使用 `deviceId / sensorId / signalId`。真实设备 ID、网络地址、MAC、凭据和未授权动作不随目录上传。信号只读，动作通过独立的服务别名调用。
- 每条边分别授权。D 没有控制密钥，不出现在排序表。位置分组、订阅次数、网站登录、设备列表以及控制状态快照都不能授予动作权限。分享给父网关不会自行开启云上传。
- T 挂载 A 时不能自动取得 C 的数据或操作权。当前的四层树可组织已独立授权的来源，禁止转发 `ext-` 和控制租约。需要 T 也看到 C 时，须由 C 直接给 T 一份读授权。只有 `parentId` 等于本机 ID 的直连挂载才能启用控制。首版没有递归控制、全网拓扑共识或跨路径写入。
- “主控唯一”由一个子端导出进程仲裁，范围为该网关开放的全部动作。若两台独立设备都能唤醒同一台电脑，此机制无法将物理目标跨进程锁定。每个目标应只指定一个负责对上执行的网关。原有本机 USB、设备规则、网站连接各自沿用已有授权，不参与父网关选主。

## 2　候选顺序和租约

排序和授予动作分开管理。子端按 `exports` 中带 `control` 的父出现顺序初始化。管理页可对这些父重新排序或暂停整组，不能增删授权。只读订阅与控制心跳独立，读取信号不能成为主控。

| 事件 | 子端规则 |
|---|---|
| 首次上线 | 首位候选在线即可当选。只有较低顺位先到时，留 5 秒给更高顺位，再选当前在线的最高顺位。 |
| 正常运行 | 采集进程约每 5 秒独立发送心跳。子端按单调时钟计算 15 秒有效期，其他父保留候选状态。 |
| 失联 | 到期前不切换。截止时刻起旧租约失效，下次检查按顺序选在线候选。没有候选时只有本机可操作。网络故障不补发动作。 |
| 调整顺序或原主重连 | 现任有效时不抢占。新顺序在下一次选主时使用。 |
| 暂停 | 撤销全部父租约，保留本地管理和数据订阅。恢复后依据新的心跳选主。暂停期间不维护控制在线状态。 |
| 撤销单个父 | 子端移除对应控制令牌文件，后续请求被拒绝。若它是主控，下一次检查可改选。删除读令牌也会同时使其控制失效。 |
| 重启 | 不恢复旧租约。持久化的控制代次 `term` 递增，新租约使用新的 `leaseId`。按保存的顺序与暂停状态重新开始。 |

例如 A 在第 0 秒续约后失联，B 一直保活。第 14 秒 B 仍不能操作。第 15 秒起 C 可在检查时把第 41 代替换为第 42 代。即使第 16 秒收到旧主命令，也不会执行。实际接替时间还受心跳、调度和已开始动作影响。

## 3　协议与执行边界

### 3.1　信号与命令分开

沿用 `POST /mount` 和 `fcs-mount/1` 遥测格式。每条路径使用独立读令牌，父端按已有适配器授权的类型、单位和有效期接收数据。保留源样本序号和运行时间，累计传输时间，不得通过重复读取延长有效期。失效后不得用历史值替代实时读数。

新增 `POST /mount/control`，仅在子端配置控制时启用。只接受 JSON 对象，上限 2048 字节，使用该父独有的 `Authorization: Bearer` 控制令牌。只读令牌、管理令牌和其他父令牌均不可替代。服务仅监听回环地址。外部传输通过鉴别对端的 HTTPS 或 SSH 隧道，Cloudflare Access 配置仍固定主机和路径。令牌不放进 URL。

| operation | 附加字段 | 响应 |
|---|---|---|
| `heartbeat` | 无 | 登记候选或续主控租约，返回与 `status` 相同的视图 |
| `status` | 无 | `role`、`paused`、`actions`。仅当前主控获得 `term`、`leaseId`，不续约 |
| `invoke` | `term, leaseId, commandId, expiresMs, action, target, value` | `status` 及可能的 `error`，成功只返回执行结果 |
| `receipt` | `commandId` | 仅查询该父提交的命令，不执行操作 |

以下为心跳请求。成功响应包含相同的 `protocol / source / peer`。角色取值为 `primary`、`standby` 或 `reader`。暂停期间不发租约。纯只读父仅使用数据接口。

```json
{
  "protocol": "fcs-mount/2",
  "source": "gw-cccccccccccccccccccccccccccccccc",
  "peer": "gw-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "operation": "heartbeat"
}
```

### 3.2　操作与结果

- `wol.send` 的 `target` 是授权动作别名，`value` 必须为 `null`。实际地址和局域网子网只在 C 配置。`sent` 表示 102 字节魔术包已提交发送，目标是否开机另行确认。
- `sampling.set` 只允许 Windows 同用户管道和 USB 直连的真实设备，传感器固定为 `ambient-01`。`value` 是子端允许的毫秒字符串之一，可选 `1000 / 5000 / 10000 / 60000`。启用采样并核对设备身份和回执后返回 `applied`。Linux 不提供该 USB 写入能力。
- `commandId` 为 1 至 64 个英文字母、数字、下划线或短横线。每个用户意图分配一个新 ID，经同一父查询回执时保留原 ID。`expiresMs` 为 Unix 毫秒截止时间。子端要求剩余时间大于 0 且不超过 5000 毫秒。命令依赖双方校时，租约只依赖子端时钟。
- 子端串行校验主控、租约、授权动作、精确参数和时限。执行前持久化该父与命令 ID 的记录，命令内容指纹绑定动作、目标和值。相同 ID 和相同内容返回已有结果，换内容返回 `id_conflict`。重启或失去回执不能当作执行失败。`unknown` 时先核实实物，禁止自动重发。撤权不会撤销已开始的动作。
- `rejected` 的错误包括 `stale_lease`、`expired`、`id_conflict`、`not_found`、`ledger_full` 和 `storage`。格式、授权、通道或忙碌检查失败可能返回 HTTP 403。接口不返回内部异常。管理页不保存控制令牌和租约。
- 子端本地 SQLite 持久化代次和最近回执，同一数据目录只允许一个控制导出进程。最多 4096 条，创建记录时清理满 24 小时的旧记录，容量耗尽时拒绝新操作。不得把同一网关身份复制到两个独立目录或放在无法提供可靠文件锁的共享盘。不要重复使用旧命令 ID。

## 4　安装和验收

先按[只读配置](fcs-gateway-mounts.md)让两个父分别读到书房信号。使用配套版本的 `tools/gateway-adapters` 目录和本机持久数据目录。控制功能默认关闭，子端和选定的直接父均需配置。该预览的每条控制关系至少分享一路信号。未配置的读者无需升级。

1. C 为 A 和 B 各生成独立的 32 字节随机密钥，保存为 64 位十六进制文本，私下交给对应父。沿用只读挂载说明中的生成方法，改用新文件名。不可与任何读令牌、管理令牌或其他父的密钥共用。
2. 给 C 的 `export.json` 中要授权的那条 `exports[]` 增加以下 `control` 字段。保留原来的 `peer`、`tokenFile` 和 `signals`。按实物修改网卡与子网。示例 MAC 仅作占位。B 使用不同的令牌，D 不加这个字段。

```json
{
  "control": {
    "tokenFile": "/var/lib/fcs-gateway/private/nas-control.token",
    "actions": [
      {
        "alias": "wake_desk",
        "action": "wol.send",
        "desktop": {"mac": "02:00:00:00:00:01", "subnet": "192.168.1.0/24"}
      }
    ]
  }
}
```

3. 在具备物理 USB 能力的 Windows 子端，可按需给 A 的 `actions` 增加下列项。按[设备归属与授权](fcs-ownership.md)把设备 ID 和两个占位标识替换为子端持有的 C3 机主授权对应值。`sampling.set` 必须独立固定 `ownershipId` 和 `readerId`。父端只选择动作别名及周期，不提交这些字段。子端需要新鲜的 `ambient-01 / illuminance`、机主控制权限和匹配的 USB 凭据。转让时同时撤销旧父控制令牌，独立的 `wol.send` 使用子端电脑配置，不随某块 C3 的归属自动撤销。子端 `gateway` 设为 `{"pipe":true}`，令牌路径也替换为本机私有路径。

```json
{
  "alias": "desk_period",
  "action": "sampling.set",
  "deviceId": "c3-bh1750-0123456789ab",
  "ownershipId": "11111111111111111111111111111111",
  "readerId": "22222222222222222222222222222222",
  "periods": [
    "5000",
    "10000"
  ]
}
```

4. A 和 B 分别在 `collect.json` 对应的 `mounts[].source` 内加入 `controlTokenFile`，填本机该父专属控制令牌的路径。`url` 仍以 `/mount` 结尾。采集进程只在该父适配器授权有效时单独发送心跳。若使用反向代理，单独为 `/mount/control` 配置同等或更严格的认证，保留 `/mount` 原有防护。无须公开管理 RPC 或设备网页。
5. 重新启动两侧原有 `export` 和 `collect` 进程。等待至少一次心跳。在 C 的管理页选择本机网关，打开“父网关控制”，调整顺序或暂停并保存。确认新状态已显示再进行下一步。没有任何控制授权时不出现此入口。
6. 在 A 的主机上用以下命令查看能力，替换 `workshop` 和配置路径。只有在本人明确希望操作已核对的目标时，才单独运行相应的 `invoke`。每个命令只发送一次，第一行会先输出命令 ID。UI 暂不提供代发动作按钮。

```sh
python3 tools/gateway-adapters/gateway_mount.py status "$FCS_DATA" "$FCS_DATA/private/collect.json" --adapter workshop
```

以下是两条独立的实机操作示例，分别用于唤醒和采样设置。执行后会产生实际影响。

```sh
python3 tools/gateway-adapters/gateway_mount.py invoke "$FCS_DATA" "$FCS_DATA/private/collect.json" --adapter workshop --target wake_desk
python3 tools/gateway-adapters/gateway_mount.py invoke "$FCS_DATA" "$FCS_DATA/private/collect.json" --adapter workshop --target desk_period --interval 5000
```

按原 ID 查询回执，不会触发新动作。

```sh
python3 tools/gateway-adapters/gateway_mount.py receipt "$FCS_DATA" "$FCS_DATA/private/collect.json" --adapter workshop --command-id REPLACE_WITH_ID
```

### 管理端一致性

`gateway.snapshot.mountControl` 只展示 `revision / paused / parents`。管理请求 `gateway.controlOrder` 的 `arguments` 为 `{revision, paused, order}`，`order` 必须是全部候选网关 ID 的排列。Linux 只读令牌无权调用。Windows 使用本机管理页或同用户管道。子端管理服务将下一版本原子写入 `mount-control-order.json`，导出进程检查后更新 `mount-control-state.json`。状态过期、旧版本、重复 ID 或扩权请求均不能用于覆盖当前顺序。

变更候选成员时，先暂停并确认，停止导出进程，更新授权与密钥。先备份旧顺序文件，再将其中 `order` 同步为新候选的完整列表，保留 `root` 和 `paused:true`，递增 `revision`。首次配置且没有该文件时使用导出顺序。重启并核对后再恢复远控。顺序文件损坏或成员不一致时控制请求会被拒绝。请勿在运行时删除该文件。状态文件只作显示，不授予权限。

### 必测场景

| 检查 | 通过条件 |
|---|---|
| A、B、D 同时读取 | 三方只看到各自获准信号，只有一位主控。D 的读令牌不能操作。 |
| 停止 A 采集，B 保持运行 | 到期前 B 不可操作，到期后由 B 接替。重新启动 A 不抢占。 |
| 暂停后重排再恢复 | 暂停时父操作均失败，D 的有效读数持续更新，C 本机仍能操作。恢复时按新顺序选主。 |
| 删除当前主控的控制密钥 | 旧请求被拒绝，其他候选可接替。独立读密钥仍有效。 |
| 旧命令重放、进程重启 | 相同命令 ID 不重复产生动作。旧租约失效，原父可查回执。 |
| B 试图使用 A 独有的采样配置 | 即使 B 已接替也被拒绝，不会转发给 A。 |
| 实机验证 | 分别记录魔术包发出、目标收到、实际开机。USB 采样读取前后值并恢复原设置。 |

## English

An optional direct parent can control explicitly selected actions on a child Gateway. All read grants remain independent. The child selects at most one external controller for its entire export, keeps local access, and retains the current controller until its lease expires or is revoked. The shared manager can pause parent control or reorder approved candidates. Change the order during a confirmed pause to switch on resume.

Configure a distinct control token and exact action aliases per parent in the exporter. Add `controlTokenFile` to that direct collector source. Keep `/mount` read-only. Protect the separate `/mount/control` endpoint and use the CLI above to inspect, invoke or query a receipt. No credentials, administrator RPC or generic commands are forwarded. A parent cannot pass this right on to another Gateway. Windows USB is required for sampling changes. A WoL send receipt does not verify boot. This preview requires separate workers and physical acceptance testing.
