# FCS 桌面助手 / S3 desktop assistant

首版开发套件选用 ESP32-S3-BOX-3，直接使用板载触屏、麦克风、扬声器和 USB。无需自制 PCB。传感器继续接在 C3 上。终端用独立固件，不能刷 C3 恢复镜像。当前为开发预览，实机音频、触控、断电重启和网络稳定性待验收。

## 先选一种接入方式

| 目标 | 设备与服务 | 建议从这里开始 |
| --- | --- | --- |
| 电脑关机仍显示书桌光照 | S3、C3 和可信局域网 | [独立配置](../examples/fcs-terminal/standalone.example.json)中保持 `parent: null`，按 [USB 指南](fcs-terminal-usb.md)写入 |
| 在 FC 订阅书桌光照，S3 也能看走廊光照 | 上述设备加 Windows 或 Linux Gateway 和配套 Python 进程 | 按[挂载指南](fcs-terminal-host.md)建授权，再写入[挂载配置](../examples/fcs-terminal/desk.example.json) |
| 按住说话查询传感器 | 已挂载的终端，加主机上的转录服务 | 按[语音指南](fcs-terminal-voice.md)启用，语音合成和聊天服务可选 |

首次刷写请使用配套预览包内的 `README.md` 和校验清单，确认板型并备份。配套 [FCSD](https://github.com/chuanjianghe1024-cmd/FCS-Drivers) 的正式固件另行发布。这里的脚本用于配置已装好 `fcs-s3/1` 的开发板。FC 内的订阅入口保持不变。

## 两种角色共用一份策略

`fcs-terminal-config/1` 描述本机网络、模块、下级读数和可选上级。USB 工具把个人配置与单独提供的凭据合并，校验设备身份、声明和参数，一次替换整份策略。设备重启生效。重新写入独立配置即可取消挂载，同时请在上级撤销旧令牌。设备 ID 标识板子，独立的 `gatewayId` 标识树上的网关。清除策略会保留网关 ID，整片重刷可能改变它。

| 数据流 | 谁决定 | 断线时的表现 |
| --- | --- | --- |
| C3 → S3 | `children` 绑定私网 IP、设备 ID、传感器 ID、信号 ID 和本地别名 | 单台设备故障不影响其它设备。屏幕用 `--` 标记无效值 |
| S3 → 局域网读者 | 单路 `lan`，默认关闭 | 所有 LAN 项关闭时不监听。打开后，可信网络内可匿名查询此路 |
| S3 → 上级 Gateway → FC | 终端单路 `share`、上级 `imports` 和采集器授权共同决定 | 停止上报，过期后上级显示离线。FC 仍只需勾选获准信号 |
| 上级 Gateway → S3 | 上级 `exports` 与终端 `parent.imports` 的别名和信号一致 | 上级不可用时本地 C3 继续采集。回传值只在屏幕和本机 USB 可见 |

每个方向最多四路。支持光照、温度、湿度、门磁和人体感应。S3 对每台 C3 的多个信号依次查询，每轮完成后等待约一秒。失效或已满五秒的读数不再当作有效值。每页显示三路，用 **Next** 翻页。USB 通过 `gateway.snapshot` 可查看全部已配置项。局域网读者只能看到 `lan` 项，`sampling.get` 对派生信号返回 `supported: false`。

上级挂载使用 S3 主动建立的 HTTPS、独立令牌和 `fcs-terminal/1` 双向同步。[主机策略](../deploy/adapters/terminal-host.example.json)默认关闭。一个 S3 只配对一个上级，终端通道只传授权读数、状态和可选的语音问答。现有多父网关策略仍由主机管理。挂载、语音和模型都不授予 S3 设备写权限。开启上级连接不会自动公开 LAN 数据。

## 输入输出模块规范 fcs-io/1

开发者可以直接复用[四份清单和两份组合](../examples/fcs-terminal/)。每份 `.fcsmodule` 是一个 UTF-8 JSON 对象。例如屏幕模块为

```json
{"protocol":"fcs-io/1","id":"display","driver":"lcd320","port":"lcd"}
```

只允许这四个字段。协议、模块 ID、内置驱动和逻辑端口必须匹配[模块 Schema](../examples/fcs-terminal/io.schema.json)。同一 ID 只能声明一次。方向由板级驱动确定。不同角色不需要更换固件。清单不含可执行脚本、GPIO 编号或网络凭据。

| id | driver | port | 方向 | 运行约束 |
| --- | --- | --- | --- | --- |
| `display` | `lcd320` | `lcd` | out | 必选。显示读数、静音和连接状态 |
| `touch` | `box-touch` | `touch` | in | 本机切页、静音和按住说话 |
| `microphone` | `box-mic` | `adc` | in | 必须同时配置其它三项。每次开机静音，远程不能解除 |
| `speaker` | `box-speaker` | `dac` | out | 支持本地短音自检，语音播报与录音互斥 |

运行时先从 `operations.list` 确认 USB 读写能力。`terminal.info` 在 `extensions["fcs.terminal"].modules` 逐项返回四字段、`direction`、`enabled` 和 `ready`。启用仅表示策略选中，设备初始化成功才报告就绪。麦克风就绪仍须双方启用语音、本机解除静音并按住按钮。USB 支持 `terminal.configure`、`terminal.chime`、`terminal.mute` 和 `terminal.reset`，写操作均校验指定设备 ID。完整帧、上限和示例见 [USB 指南](fcs-terminal-usb.md)。

**开发新组合**时，先用屏幕和扬声器验证输出，再加入触控，最后接入麦克风。通过多个 `--module` 参数替换整套清单。若更换控制器、音频编解码器或板型，需要固件新增相应驱动和板级资源约束，同步修改 Schema、USB 工具、能力上报和测试。现有清单无法直接驱动任意外接屏或话筒。C3 的[传感器模块](fcs-hardware-modules.md)使用独立格式，不能交叉安装。

## 一次验收两种模式

1. 通过 USB 执行 `status`，核对设备和网关 ID。写入独立配置，断电重启后检查模块就绪和开机静音。用 `chime` 验证扬声器。
2. 遮挡 C3 光照模块，比较本机屏幕与 USB `read`。关闭电脑，确认 S3 可以独立刷新。断开 C3，确认旧值失效。
3. 恢复 C3，启动上级连接进程和挂载采集器。写入挂载配置，检查 `role=mounted`、`online=true`。在 FC 勾选 `ext-terminal-desk` 的光照，核对 S3 上的 `hall`。检查导入项没有再次出现在上报和局域网查询中。
4. 停掉上级进程，确认本机书桌读数继续变化。恢复后检查自动重连。使用错误凭据时上级应拒绝同步，本地仍可读取。
5. 按需启用语音。按住提问“书桌有多亮”，再试录音期间静音、转录服务不可用和重启。静音时不得录音，失败的语音不得自动重发。

## English

The ESP32-S3-BOX-3 preview uses the stock display, touch input, microphone and speaker. Use the [USB guide](fcs-terminal-usb.md) with the standalone profile for up to four local C3 signals. Enable the [parent link](fcs-terminal-host.md) to publish selected readings and display up to four authorized returns. Imported readings stay local. The two switches for anonymous LAN reads and authenticated parent sharing are independent. The [optional voice service](fcs-terminal-voice.md) runs on the parent and has read-only access. Every boot starts muted. Use [I/O manifests](../examples/fcs-terminal/) to select built-in drivers. A new board or peripheral driver requires firmware support. Hardware acceptance is pending.
