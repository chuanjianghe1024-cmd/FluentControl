# S3 桌面助手的按键语音 · Push-to-talk preview

S3 通过已配对的 [Gateway 终端连接](fcs-terminal-host.md) 传送一次按键语音。Gateway 进程所在主机需自行运行兼容的本地转录服务，聊天和语音合成都可选。此功能默认关闭。没有上级连接时，终端的本地面板和采集继续工作，语音不会排队补发。

## 在 Gateway 所在电脑设置

1. 先验证终端同步和已授权的光照读数。在主机上启动本地语音服务，确认它只监听回环端口，确认服务的留存、日志和联网设置。使用容器时，回环地址指向终端连接进程所在的网络命名空间。
2. 在源码仓库之外创建只有当前服务账号能读的文件，例如 `/var/lib/fcs-gateway/private/assistant.json`。以下端口、模型名和音色仅作示例，替换为所用服务的实际值。首次可仅保留 `transcription`，屏幕能显示内置查询结果。

```json
{
  "transcription": { "port": 8101, "model": "local-stt" },
  "speech": { "port": 8102, "model": "local-tts", "voice": "default", "pcmRate": 24000 },
  "chat": { "port": 8103, "model": "local-chat", "includeReadings": false }
}
```

3. 在终端连接主机配置的顶层加入 `"assistFile": "/var/lib/fcs-gateway/private/assistant.json"` 并重启连接进程。Windows 可用绝对路径，例如 `C:/FCS/private/assistant.json`。若某个本机服务需要 Bearer 凭据，在该服务对象内设置 `tokenFile` 指向专用令牌文件的绝对路径。不要复用 Gateway、终端或挂载令牌。不要将凭据下发到 S3。
4. 在终端的挂载配置中保留屏幕、触摸、麦克风和扬声器四个模块，把 `parent.voice` 设为 `true`，再通过 [USB 工具](fcs-terminal-usb.md) 写入配置。重启后检查硬件静音开关，在屏幕上点 `Unmute`，等待下一次同步。按住 `Hold to talk` 说话，松开发送。试问“书房有多亮”，再试“温湿度”和“有人吗”。内置查询只读取该配对获准的样本。未配置转录、未安装麦克风或已静音时无法发起会话。
5. 要关闭语音，先在 S3 静音，再从主机配置移除 `assistFile` 并重启连接进程。已交给本机模型处理的片段无法追回。

## 服务契约与边界

三个端口可以相同。适配器只向 `http://127.0.0.1` 的固定路径发送请求，使用兼容 OpenAI 请求格式的本地服务。它不跟随重定向，不读取系统代理，不重试，不自动启用云服务。请确保所选本机服务也不会把数据转发到未授权的第三方。

| 服务 | 请求 | 服务应答 |
|---|---|---|
| 转录 | `POST /v1/audio/transcriptions`，multipart 字段 model 和 file，WAV 单声道 16 kHz PCM16 | JSON 字段 text，最多 512 字符 |
| 可选聊天 | `POST /v1/chat/completions`，model、messages 和 stream=false | 第一条 choices 的 message，role=assistant，content 为文本，不接受工具调用 |
| 可选合成 | `POST /v1/audio/speech`，model、voice、input 和 response_format=pcm | 原始 PCM16 小端单声道，Content-Type 为 audio/pcm 或 application/octet-stream，最多 6 秒。pcmRate 为 16000 或 24000，默认 24000 |

- 终端发送 0.2 至 5 秒的单声道 16 kHz PCM16。每次同步序号只可用一次，主机每条连接最多处理一个在途会话，语音服务共用 10 秒预算。合成的 24 kHz 音频在主机转成 16 kHz。缺少合成服务、格式错误或响应超限时只回传屏幕文本。屏幕限 64 个可打印 ASCII 字符，中文自由回答依赖语音播放。
- 转录后优先匹配光照、温湿度、门磁和人体活动。样本年龄包含转录耗时，达到 5 秒即视为过期。优先显示带别名的结果，屏幕放不下时只显示能容纳的前几项。可用英文别名缩小范围，例如 `desk light`。
- 其他问题可交给本机聊天服务，默认只传问题。仅当 `includeReadings` 为 true 时向聊天服务附带已授权的当前读数、别名、信号和单位。内置查询跳过聊天。合成服务可以看到需播报的文字和读数。适配器不记录音频、对话或服务原始异常。单独检查模型服务和代理的日志策略。
- 首版仅供查询。语音、聊天模型均无设备写接口。要求唤醒电脑时会提示所有者自行在 Gateway 操作，不发送、排队或批准唤醒请求。模型生成的文本不能用作设备执行回执。

## 开发验证

在 FC 仓库根目录运行 `python -m unittest discover -s tests/fcs-adapters -p "test_terminal_assist.py" -v`。测试包含真实回环 HTTP 模拟服务、配对与静音、过期读数、中文查询、音频转换、超时、重定向和拒绝模型工具调用。实际麦克风、扬声器、模型质量和时延待实机验证。

## English quick start

Run a local transcription service on the Gateway host. Save the JSON above outside the repository, set the real port and model names and add the absolute file path as the host's top-level `assistFile`. Restart the terminal link. Provision all four modules and `parent.voice: true` on the S3 via USB, unmute locally, wait for sync, then hold to talk. Ask “desk light” or “temperature”. Speech synthesis and chat are optional. Each endpoint uses the fixed loopback route in the table. Use a separate absolute `tokenFile` per service if required. Keep audio and model logs disabled. Only enable `includeReadings` to send authorized readings to the chat model. This preview grants no control actions and requires a live paired connection.
