# FluentControl 版本计划 / Release plan

[更新日志](../CHANGELOG.md) · [设备与插件指南](fcs-integration.md) · [已发布版本](https://github.com/chuanjianghe1024-cmd/FluentControl/releases)

## 发布节奏

2026-12-31 通用网络节点预览是最后一次直接上线。之后按北京时间自然月安排 **0 至 2 批**，Windows、移动端、网关、固件、官网和配套文档共用计划。公开预览、正式版和热修复都占批次。同一批计划内的多仓库交付和同一制品失败重试不重复计数。构建、内测和本地验证不占用发布名额。满两批后新增功能排到下月。

| 窗口 | 版本与目标 | 本地验收重点 | 状态 |
| --- | --- | --- | --- |
| 2026-12 第 1 批 | [v0.3.272-snap](releases/previews/v0.3.272-snap.md) | C3 快速配对 | 历史预览 |
| 2026-12-31 第 2 批 | [v0.3.277-snap](releases/previews/v0.3.277-snap.md) · Windows、官网及配套教程 | 登录与配置分享、节点读写隔离、三类示例、下载校验 | [最后一次直接发布](https://github.com/chuanjianghe1024-cmd/FluentControl/releases/tag/v0.3.277-snap) |
| 2027-01 第 1 批候选 | 0.3 系列兼容性验证 | 实体节点断线重连、C3 传感器、Windows 浏览器回跳与设备退出 | 待定版本和负责人确认，尚未排期 |
| 2027-01 第 2 批 | 预留 | 只纳入已验收的修复 | 未占用 |

## 从开发到上线

1. **先排版本。** 在此登记版本号或候选代号、发布通道、月份和批次、参与仓库、负责人、范围、验收标准与回退方案。开发放在功能分支。官网合入 `main` 就会部署，留到集中发布时合入。
2. **本地验真。** 固定候选提交，记录操作系统、版本、设备、实际操作、预期和观测值。逐项检查首次使用、升级和失败路径。模拟读数与真实设备分开写。硬件能力需要目标实物复核。变更后重测受影响项。
3. **确认后冻结。** 项目负责人确认该候选版本的本地验收记录。失败、未验证或未确认的功能从候选范围移除或顺延。CI 可以补充安装和跨平台检查，不能代替本地确认。
4. **交付两份说明。** [更新日志](../CHANGELOG.md)列出新增、修复和兼容性变化。每个版本另附中英文特性说明，包含适用场景、入口、最短操作步骤、预期结果、已知限制、升级和回退办法。Windows 说明与发布清单绑定，预览版不改变稳定版更新通道。
5. **核对上线结果。** 核对构建来源、文件名、字节数和 SHA-256，再切换官网直链。检查日志、下载及线上关键路径，在本表补记实际日期和发布链接。需要回退时恢复上次可用链接或部署，保留既有标签和附件，不覆盖历史版本。

### Windows 发布检查

在[批次记录](release-batches.json)中，以北京时间的年月（如 `2027-01`）和批次 `1` 或 `2` 登记。只发官网或其他端时同样保留批次，无需填写 `windowsTag`。Windows 每批只指定一个待发标签。填写范围 `scope`、源码 `sourceCommit`、构建 `runId` 和本地结果 `localVerification`。负责人确认后将 `confirmed` 设为 `true`，在 `confirmation` 记录确认人、时间及对应的验收记录。不可复制上批的确认。

发布脚本在准备附件前和公开草稿前核对当前月份、已公开的 GitHub 版本、构建来源、验收记录、更新日志和双语特性说明。已发布版本的只读复核不消耗批次。脚本只能核对已填写的确认记录，负责人仍需亲自确认验收结果。其他仓库合入前也要核对本表。

### 每批验收记录模板

| 项目 | 待填写信息 |
| --- | --- |
| 版本与范围 | 月份、批次、通道、各仓库提交与候选包摘要 |
| 特性与验收 | 每项功能的环境、步骤、预期、实测、证据与未覆盖项 |
| 放行 | 负责人、确认时间、确认的候选版本及记录链接 |
| 交付 | 更新日志、特性说明、下载地址、回退目标 |
| 复核 | 发布日期、线上验证结果及遗留问题 |

## Release policy

After the network preview, plan at most two coordinated public releases per calendar month (China Standard Time) across clients, gateway, firmware and website. Preview releases and hotfixes count. Test each feature locally against the candidate, record evidence and get maintainer confirmation. Defer unverified features. Ship a changelog and a feature guide with every release. Verify downloads, checksums and live behavior before closing the batch.
