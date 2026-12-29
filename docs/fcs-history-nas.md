# 在 NAS 上单独启用 FCS 历史记录

仅有局域网也能使用。默认的 [Gateway](fcs-gateway-host.md) 不启动历史进程。以下方案需要 Linux amd64 / arm64、Docker Compose v2.17+ 和支持 SQLite WAL 的本机数据卷，避免将数据库放到 SMB / NFS。首次构建需要联网，也可事先在相同架构上构建并导入镜像。

## 首次启用

在仓库根目录执行。已有 Gateway 要沿用原 Compose 项目名称和配置，避免切到新卷。叠加配置会重建 Gateway 容器，安排短暂停机。保留原来的 `fcs-data` 卷。

```sh
fcs_history_compose() {
  docker compose -f deploy/fcs/compose.yaml -f deploy/fcs/compose.history.yaml "$@"
}
fcs_history_compose config --quiet
fcs_history_compose build gateway history
fcs_history_compose up -d gateway
```

先按[设备归属与授权](fcs-ownership.md)给这台 NAS 的 Gateway 签发独立凭据，放到 Gateway 容器持久卷内的 `/data/access/<deviceId>.json`。不要把机主密钥交给 NAS 的历史容器。确认本机订阅有新鲜读数且 `storageAllowed=true`。额外读者仅获实时权限时不能记录历史，当前需要机主明确允许该读者上传和转发，历史容器本身默认不启用云同步。

再将 Gateway 的本机 RPC 读取令牌复制到专用卷。两容器沿用相同的非 root `APP_UID`。脚本只将该用户私有的 `gateway.token` 原子复制到专用卷，历史进程只读挂载该卷，无法访问 `manager.token` 或网关配置。遇到权限错误先检查归属和权限，目录应为 0700，文件为 0600。

```sh
fcs_history_compose exec -T gateway python3 - < deploy/fcs/prepare-history-reader.py
# 按 NAS 这份授权替换设备、归属（全 1）、读取者（全 2）三个占位 ID。仅在新历史卷初始化。
fcs_history_compose run --rm history init /history/journal \
  --device c3-bh1750-0123456789ab --ownership-id 11111111111111111111111111111111 --reader-id 22222222222222222222222222222222 --token-file /data/gateway.token \
  --url http://127.0.0.1:8080/rpc
fcs_history_compose up -d history
```

历史进程共享 Gateway 的网络命名空间，只通过容器内的回环地址读取订阅，无新增监听端口。宿主机原有的回环映射仍为 8767。示例记录 `ambient-01 / illuminance`，本地保留原始点和分钟汇总，无云授权。500 毫秒是订阅轮询间隔，同一读数不会因此变成多条新样本。其他信号、秒级汇总、容量和按需云授权见[历史说明](fcs-history.md)。本示例未挂载云端凭据。

## 验证与维护

```sh
fcs_history_compose exec history python3 -B history_agent.py status /history/journal
fcs_history_compose exec history python3 -B history_agent.py read /history/journal --stream ambient --period 0 --limit 5
fcs_history_compose exec history python3 -B history_agent.py read /history/journal --stream ambient --period 60 --limit 5
```

断开外网并保持局域网连接，确认 `issue=local_only` 且 `last_ms` 随新读数推进。重启历史容器后核对旧记录仍可查。断开传感器时检查时间戳停止推进，历史记录不参与实时控制。

- 重新签发 C3 凭据后，旧配置不会跟随新读者。停掉历史进程，按[历史说明](fcs-history.md)使用新的流名。更换机主时给历史进程分配全新的私有卷，保留旧卷供原机主自行处理。
- 轮换 Gateway 读取令牌并重启 Gateway 后，重跑上面的复制命令。手动换掉 Gateway 容器后执行 `fcs_history_compose up -d --force-recreate --no-deps history` 以重新加入网络命名空间。
- 暂停记录用 `fcs_history_compose stop history`，恢复用 `fcs_history_compose up -d history`。备份先停止记录，完整保存 `fcs-history` 卷，并按私有数据保护。不要使用 `down -v`，它也会删除网关数据和令牌。
