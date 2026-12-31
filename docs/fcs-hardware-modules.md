# FCS C3 硬件模块开发规范 · Hardware modules v1

模块清单绑定固件已有的传感器驱动。要让设备根据读数执行动作，参阅 [C3 光照事件插件](fcs-c3-plugin-guide.md)。如果传感器已由其他主机读取，按[接入指南](fcs-integration.md)发布读数即可。

开发预览。适用于带 `fcs-module/1` 驱动目录的 FCS ESP32-C3 SuperMini 与配套 Windows Gateway。可用已焊排针的板子、传感器和跳线验证。首版定义逻辑端口和信号，未定义 PCB、插座方向或线色。不要据此判断其他 C3 板型兼容。

## 先跑通一个光照模块

1. 断电，按板上 GPIO 编号及模块标注逐线核对。BH1750 / GY-302 的 VCC 接 3V3，GND 接 GND，SDA 接 GPIO4，SCL 接 GPIO3。仅使用供电及信号均兼容 3.3 V 的模块，确认总线上拉接 3.3 V。不要带电改线或把 5 V 信号接到输入。
2. 使用已装配套固件的 C3。关闭 Thonny 等占用串口的软件，用 USB 数据线连接。在 Windows FCS Gateway 管理页扫描并打开该设备，进入 **硬件模块**。没有该入口先检查 USB 路由、Gateway 版本和固件操作目录。
3. 如果列表已有 `ambient-01`，核对地址后直接试读。否则展开安装区，点 **扫描 I²C 地址**。应答只说明有设备，需根据实物确认型号。选择 BH1750 和实际地址，保留 ID，或导入 [bh1750.fcsmodule](../examples/fcs-modules/bh1750.fcsmodule)，点 **核对并安装**。安装只保存绑定，不保证器件在场。
4. 点 **试读一次**，看数值、单位、耗时。遮挡后再试一次，照度应降低。试读不会写历史、改变采样设置或触发自动化。再用 **读取采样设置** 设定周期并保存。拔插 USB，重新读取模块，检查 ID、地址、采样是否保留。
5. 需要自动亮度时在 FC 选择此光照来源。可先用 Gateway 查看其他信号。普通订阅经既有设备目录和 `data.read` 读取，无需再装驱动。局域网和 Linux/Docker 只读，不能安装、试读或卸载模块。

新安装和恢复出厂后目录为空。保留原配置升级的旧版 FCS 光照板会迁移为 `ambient-01/illuminance`，建议升级时接好传感器，检查实际地址。擦除重刷会丢失配置。其他 BH1750 可使用不同 ID 和另一地址。

## 端口与信号

| 参考清单 | 接线及参数 | 信号 | 验收动作 |
|---|---|---|---|
| [bh1750](../examples/fcs-modules/bh1750.fcsmodule) | i2c0，共用 3V3、GND、SDA GPIO4、SCL GPIO3，地址 35 或 92（0x23 或 0x5C） | illuminance，number，lx | 遮挡与照明 |
| [sht40](../examples/fcs-modules/sht40.fcsmodule) | i2c0，同上，地址 68（0x44） | temperature，number，Cel 和 humidity，number，% | 一次返回两项，校验失败时检查接线 |
| [contact](../examples/fcs-modules/contact.fcsmodule) | 无源常开触点两端接 d1（GPIO5）和 GND，内部上拉，低有效 | closed，boolean，1 | 开路 false，闭合 true |
| [pir](../examples/fcs-modules/pir.fcsmodule) | 使用输出兼容 3.3 V 的模块，按器件要求供电并共地，OUT 接 d2（GPIO6），默认高有效 | motion，boolean，1 | 预热后对比静止和活动 |

d1、d2 可互换。数字口只读取当前电平，无消抖、边沿锁存或脉冲计数，短按可能被周期采样漏掉。i2c0 为 50 kHz，多个器件并联须核对地址、上拉和供电预算。相同地址的两个器件不能直接并用。GPIO 号与板上 D 编号没有固定对应关系。

## 开发一个模块

复制最接近的示例。例如为第二只光照传感器设置不同地址，确认实物也切到了该地址。

```json
{"protocol":"fcs-module/1","id":"desk-02","driver":"bh1750","port":"i2c0","address":92}
```

- 文件名以 `.fcsmodule` 结尾。UTF-8 JSON 单对象，最多 512 字节，键唯一，严格五个字段。四个公共键为 `protocol`、`id`、`driver`、`port`。I²C 第五项为十进制整数 `address`，数字输入为布尔值 `activeLow`。不得夹带代码、凭据、任意引脚或额外字段。
- ID 匹配 `[a-z][a-z0-9-]{0,31}`，板内唯一。保留 `ambient-01` 给主光照。每板最多四个绑定。驱动名见表内文件名，须在设备声明的目录内。修改地址、极性或型号前先解除依赖的规则，卸载后再安装。卸载清理对应采样配置和缓存，外部订阅需要自行核对。
- 支持的器件可只分发清单、接线表、预期读数和故障排查步骤。新芯片需要配套固件实现驱动，补充端口资源检查、信号描述、采集及超时/短读/校验测试，同步 Gateway 校验、预设、试读与示例。动作插件与输入驱动分开，安装模块不会授予联网、唤醒或脚本执行权限。
- 定时采样默认关闭，各模块周期 200 至 86400000 毫秒。轮流调度，转换耗时和其他任务会增加实际间隔。板上共享 64 条 RAM 信号记录，温湿度一次占两条。掉电清空历史。先在关闭动作规则的条件下验证实际频率、断线和重连。

## Gateway 调用契约

沿用 `node.request`，显式指定所选设备的 `deviceId`、`port` 和 `transport: "usb"`。检查返回设备身份与 `result.ok`，按 `operations.list` 的状态、传输和访问级别展示操作。下表是 `command` 与 `arguments` 的对应关系。

| 命令 | 参数 | 成功结果 |
|---|---|---|
| module.list | {} | modules、drivers、limit，可有 warning |
| module.scan | {} | addresses，十进制 I²C 应答地址 |
| module.install | {"module": 清单对象} | 更新后的模块目录，重复同一绑定幂等 |
| module.test | {"sensorId":"ambient-01"} | data 数组及 durationMs |
| module.remove | {"sensorId":"ambient-01"} | 更新后的模块目录 |
| sampling.get / sampling.set | 指定 sensorId，写入另需 enabled、intervalMs | sampling 数组 |

遇到 `resource_conflict` 检查端口占用，`module_in_use` 先解除设备规则，`module_io` 或 `sensor_crc` 先断电检查连线。写入中断后先点 **重新读取模块**。目录异常时先记录现状再决定是否重建。模块信号沿用 `fcs-node/2`，按设备、传感器和信号 ID 订阅，不依赖数组下标。

## English quick start

This preview requires matching C3 firmware and Windows Gateway. With power disconnected, wire a 3.3 V BH1750 to 3V3, GND, GPIO4 (SDA), GPIO3 (SCL). Check the actual board markings and pull-ups. Connect USB, release the serial port in Thonny, open **硬件模块**, scan for an ACK and confirm the part. Select a preset or import a [sample manifest](../examples/fcs-modules), confirm installation, then use **试读一次**. Compare readings in light and shade before enabling periodic sampling. Reconnect to verify persistence. FC consumes the selected light signal. LAN and Linux access is read-only.

A manifest binds one of four built-in drivers to a fixed resource. Use UTF-8 JSON up to 512 bytes with exactly the five fields shown in the examples. Digital inputs use a boolean activeLow in place of address. Each ID and physical slot must be unique. Use ambient-01 for primary light. Debug reads bypass history and rules. New chips need a firmware driver and matching Gateway support. No executable driver upload, PCB or release is included. Physical acceptance is pending.
