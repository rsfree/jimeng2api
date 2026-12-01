# 语音合成北向契约（`POST /v1/audio/speech`）

> 实现依据：`audio-adapter` skill §3–§9。能力矩阵的每一条都对应 2026-11-25 的真实实测，
> 实测细节见 [`UPSTREAM-TTS.md`](UPSTREAM-TTS.md)。
> 本部署声明优先于 OpenAI 参考取值 —— 客户端按本表传参，不要假设 OpenAI 的取值一定可用。

## 1. 端点

```
POST /v1/audio/speech
Authorization: Bearer sk-...
Content-Type: application/json
```

响应是**原始音频字节**（不是 JSON、不是 Base64），`Content-Type` 与真实编码一致。

## 2. 请求字段

| 字段 | 类型 | 必填 | 本部署取值 |
|---|---|---|---|
| `model` | string | 是 | `seed-audio` / `seed_audio` / `tts-1` / `tts-1-hd` |
| `input` | string | 是 | ≤ **1000** 字符；不得为空/纯空白/纯标点 |
| `voice` | string | 否 | 别名 `huopo`、`lively-female`，中文音色名（195 条），或上游数字 ID（10–20 位）；缺省 `huopo` |
| `response_format` | string | 否 | `mp3`（默认）/ `wav` / `pcm` |
| `speed` | number | 否 | **0.5 – 2.0**，默认 1.0；越界 400，不钳位 |
| `sample_rate` | int | 否 | 8000 / 16000 / 24000（默认）/ 32000 / 44100 / 48000 |
| `instructions` | string | 否 | **不支持** —— 传了即 400 |
| `stream_format` | string | 否 | 只接受 `audio`（默认）；`sse` 等 400 |
| 其他任意字段 | — | — | **一律 400**，`param` 指向该字段名 |

## 3. 响应

| `response_format` | `Content-Type` | 说明 |
|---|---|---|
| `mp3` | `audio/mpeg` | 24000 Hz 单声道 |
| `wav` | `audio/wav` | RIFF，16 bit 单声道 |
| `pcm` | `application/octet-stream` | 裸 PCM，无容器 |

成功响应额外带 `Content-Disposition: inline; filename="speech.<ext>"`（扩展名来自白名单）。

## 4. 错误信封

```json
{"error": {"message": "...", "type": "...", "param": null, "code": null}}
```

| HTTP | `type` | 场景 | `param` |
|---|---|---|---|
| 400 | `invalid_request_error` | 字段缺失/越界/未知字段/畸形 JSON | 出错字段名 |
| 401 | `authentication_error` | 缺失或无效 Key（`code=invalid_api_key`） | `null` |
| 413 | `invalid_request_error` | 请求体 > 1 MiB（`code=request_too_large`） | `null` |
| 429 | `rate_limit_error` | 上游限流（`code=rate_limit_exceeded`） | `null` |
| 502 | `api_error` | 上游失败、账号池无可用账号 | `null` |
| 504 | `api_error` | 上游超时 | `null` |

**与 `/v1/images/*` 的差异**：图片族沿用既有的两键信封（`code` + `message`），
语音端点使用完整四键。这是刻意隔离 —— 图片族已在生产，改形状会破坏存量客户端。

## 5. 示例

```bash
# 默认 mp3
curl -s -X POST http://127.0.0.1:8300/v1/audio/speech \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"seed-audio","input":"你好，世界。","voice":"huopo"}' \
  -o speech.mp3

# 2 倍速 + 48k wav
curl -s -X POST http://127.0.0.1:8300/v1/audio/speech \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"seed-audio","input":"加速示例","voice":"huopo",
       "response_format":"wav","sample_rate":48000,"speed":2.0}' \
  -o speech.wav
```

## 6. 计费与性能

- **0 积分**：走上游试听通道，不产生扣费。
- **同步**：一次请求直返音频，无 `task_id`、无轮询。
- 实测单次 ≈ **2.2–2.5 s**（50 字），与并发无关；上游到 64 并发无降级。
- 上游支持到 1500 字，但 1500 附近不稳定（1520 失败 / 1540 成功），故本部署收窄到 1000。

## 7. 自描述

```
GET /v1/audio/capabilities
```

免鉴权返回本部署的取值面（模型、音色、编码、采样率、speed 区间、字数上限、
`pitch: fixed-0`、`instructions: false`、`billing: free`）。

## 8. 已知限制

| 项 | 状态 |
|---|---|
| `pitch` | **不可调**（上游只接受 0），不对外暴露 |
| `instructions`（风格指令） | 不支持 |
| 流式（SSE / chunked） | 不支持，一次性返回完整音频 |
| `ogg` / `aac` / `flac` / `opus` | 上游直接拒收，不承诺 |
| 超过 1000 字 | 返回 400，由调用方切段拼接 |
| 音色数量 | **195 条别名 / 193 个唯一 ID**（全部来自 feed，已抽样验证可出声） |

## 8.1 与 audio-adapter 规范的差异（明确声明）

| 项 | 状态 | 原因 |
|---|---|---|
| 404 / 405 的信封 | 只有 `code` / `message` 两键 | 走项目全局 handler，与已在生产的图片族共用；单独改会波及存量客户端。这两个状态只出现在路径/方法拼错时，不含业务语义 |
| `POST /v1/audio/transcriptions`（ASR） | **不实现** | 上游没有语音识别能力，硬做只能是空壳 |
| TTS 未知 JSON 扩展字段 | 一律 400（不做透传映射） | 上游 `tts_generate` 只接受固定 4 个字段，多传即报错；透传没有意义 |
| 流式（SSE / chunked） | 不支持 | 上游是同步一次性返回 |

除此之外，§3–§9 的其余条目均已实现并有测试覆盖（`tests/test_audio.py`、
`tests/test_panel_tts.py`）。

## 9. 音色表与采集

**上游没有独立的音色列表接口，它们混在首页推荐流 `/mweb/v1/feed` 的响应里**
（网关侧另提供 `GET /v1/audio/voices`，见下）。
识别特征：`common_attr.effect_type == 209`，其中 `common_attr.id` 是音色 ID，
`common_attr.title` 是音色名。一次响应可取 208 条，去重后 193 个。

交叉验证：feed 里「活泼女声」的 id 是 `7366933865698431515`，与 `tts_generate`
实际可用 ID 完全一致。

```
data/voices.json                # {"音色名": "数字ID"}，启动时合并进内置项
scripts/refresh_voices.py       # 刷新：读 feed → 落盘（一次 HTTP）
scripts/collect_voices.py       # 旧方案：点 UI 试听，已废弃（上游会限流成 2 项）
```

- 支持**中文音色名**直接作为 `voice` 传参：`{"voice":"紫薇"}` 实测 200。
- 也支持上游数字 ID 直传。
- 改完文件重启进程，或调用 `tts.reload_voices()`。

### 音色查询与元数据

```
GET /v1/audio/voices?gender=&age=&accent=&category=&style=&q=
```

| 维度 | 取值 |
|---|---|
| `gender` | male / female / child / unknown |
| `age` | child / teen / young / adult / senior |
| `accent` | standard / dongbei / tianjin / henan / shandong / guangxi / yue / chongqing / changsha / shanghai / taiwan / xian / beijing / hongkong / bayarea / japanese |
| `category` | general / dialect / screen_role / anime_role / scenario |
| `style` | 温柔 / 活泼 / 御姐 / 磁性 / 正统 / 萝莉 / 搞笑 / 悲伤 … |
| `q` | 名字关键字 |

响应带 `data[]`（每条含 `name`/`id` 与全部元数据）和 `facets`（各维度取值与数量，
可直接渲染筛选器）。元数据来自 `data/voice_meta.json`，由
`scripts/build_voice_meta.py` 生成（上游 feed 的 description/tags 全空，只能按名字推）。

完整清单见 [`VOICE-CATALOG.md`](VOICE-CATALOG.md)（按类型分组的表格）。

样例音色：紫薇、华妃、黛玉、容嬷嬷、四郎、猴哥、熊二、如来佛祖、天津小哥、东北老铁、
粤语男声、重庆小伙、动漫海绵、知性女声、温柔淑女、磁性男主播…（共 193 个唯一 ID）

## 10. 面板调试台

入口：控制台 → 配置 → **语音合成**（`/panel/#tts`，需管理员 Key）。

| 能力 | 说明 |
|---|---|
| 音色枚举 | 195 条别名 / 193 个唯一 ID；按性别 / 年龄 / 口音 / 类别 / 风格 / 关键字本地筛选 |
| 在线试听 | 真实调用账号池；播放器 + `X-TTS-*` 调试头（耗时 / 字节 / 实际音色 ID / 账号） |
| 参数自查 | 编码 / 采样率 / 语速与北向端点同一套校验，错误原文直接回显 |
| 接口文档 | 字段表、响应格式、错误码、已知限制由后端常量生成，不另维护一份 |
| 热重载 | 改完 `data/voices.json` 点「重载音色表」，返回增删明细，不必重启进程 |

面板对应的后端接口（均需管理员 Key）：

```
GET  /panel/api/tts          能力矩阵 + 音色清单 + 说明数据
POST /panel/api/tts/preview  真实合成（body 同北向，多一个 confirm=true）
POST /panel/api/tts/reload   热重载 data/voices.json
```

`/tts/preview` 在参数校验失败时**不会选号、也不会请求上游** —— 排错是零成本的。


## 11. 异步音频（配音 / 音乐，2026-11-30）

**同一个端点，两种语义。** 触发的判据是 `async: true` **或** `model` 命中异步族；
老的 `seed-audio` / `seed_audio` / `tts-1` / `tts-1-hd` **仍然走同步**（同步优先，
否则已经接入的调用会在升级后突然收到 202）。

### 11.1 提交

```
POST /v1/audio/speech
{"model": "jimeng-tts", "mode": "tts", "input": "你好", "voice": "活泼女声"}
→ 202 {"id": "...", "object": "audio.generation", "status": "queued", ...}
```

| 字段 | 适用 | 取值 |
|---|---|---|
| `model` | 全部 | `jimeng-tts` / `jimeng-tts-1.0` / `jimeng-tts-3` / `jimeng-tts-seed` / `jimeng-tts-minimax-28hd` 等 10 个；音乐 `jimeng-music`（未开放的 `jimeng-music-minimax` 需开 `JIMENG2API_AUDIO_EXPERIMENTAL=1`） |
| `mode` | 全部 | `tts`（默认）/ `dubbing` / `music` / `separate`（音频分离，已实测）；`translate` 暂未开放（缺视频素材来源） |
| `input` | 全部 | 朗读/配音 ≤1000 字符；音乐 ≤500 字符 |
| `voice` | **仅 tts** | 同同步端点；配音（dubbing）不要传，传了也会被忽略 |
| `max_seconds` | 朗读/配音 | 1–180，默认 60。**这是预扣上限**，实际按音频时长结算 |
| `async` | — | `true` 强制走异步；模型名命中异步族时可省略 |
| `duration_ms` / `tags` / `lyrics` | 音乐 | 可选；`duration_ms=0` 由上游决定（实测出 150 s） |
| `reference` | **separate** | 素材数组：`{"vid","duration_ms","name"}` 或直接传 vid 字符串。`vid` 取自本网关音频产物的 `audio[].vid`，**不需要重新上传** |
| `target_language` | translate | 目前不可用 |

### 11.2 查询

```
GET /v1/audio/speech/{id}
→ {"id","object":"audio.generation","status":"queued|running|succeeded|failed",
   "audio":[{"url","format","duration_s","title"}],"error":null,"poll_url"}
```

`status` 只有四态，上游状态码不外泄。产物给的是**可直接下载的 URL**，
不返回上游 `item_id` / `history_id` / `uri`。

### 11.3 计费（实测）

| 场景 | 实际扣费 |
|---|---|
| 文本朗读 11 字 / 2.69 s | 1 积分 |
| 全能配音 9 字 | 1 积分 |
| 音乐 150 s wav | 6 积分 |
| 音频分离 150 s → 「人声」轨 | ≈30 积分 |

`extend.amount` 只是预扣上限：页面默认 360 秒 → 扣 360，余额不足直接失败。
网关默认 `max_seconds=60`，上限 180（上游 `max_total_audio_duration`）。

### 11.4 能力清单

`GET /v1/audio/capabilities` 的 `async` 键给出模型/模式/未开放原因；
`GET /v1/models` 的 `audio` 数组给出可路由的音频模型（含 `modes` 与 `needs_voice`）。

上游事实与未开放项见 [`UPSTREAM-AUDIO-ASYNC.md`](UPSTREAM-AUDIO-ASYNC.md)。
