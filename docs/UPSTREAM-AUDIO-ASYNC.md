# 上游能力：异步音频（`audio_base_component` → `aigc_draft/generate`）

> 事实口径：本文所有结论来自 **2026-11-30 真实抓包 + 三次真实提交**（账号 #1）。
> 标注 **[抓]** = 页面拦截的请求体；**[实]** = 真实提交跑通；**[未]** = 未验证。

## 1. 同步还是异步：两条路，别混用

| 用途 | 端点 | 形态 | 计费 |
|---|---|---|---|
| 文本朗读 / 全能配音 / 音乐 | `POST /mweb/v1/aigc_draft/generate` | **异步**：返回 `submit_id`，轮询 `get_history_by_ids` | 按实际时长/首 |
| 音色试听、快速朗读 | `POST /mweb/v1/tts_generate` | **同步**：直接返回 base64 音频 | 0（试听通道） |
| 音色克隆 | `voice/submit_task` → `voice/query_task` | **异步任务** | [未] |

页面上的「音频生成」按钮走的是**异步**那条。同步只有音色试听在用。

## 2. 草稿结构 [抓]

组件是第三棵树（图片 `image` / 视频 `video_base_component` / 音频 `audio_base_component`）：

```json
{
  "type": "draft", "version": "3.3.40", "min_version": "3.3.27",
  "is_from_tsn": true, "main_component_id": "<uuid>",
  "component_list": [{
    "type": "audio_base_component",
    "aigc_mode": "workbench",
    "generate_type": "generate_tts",
    "abilities": {
      "text_to_speech": {
        "text": "…",                          // 仅 mode=tts
        "id_info": {"id": "<音色ID>", "item_platform": 4},
        "audio_config": {"format": "mp3", "sample_rate": 24000,
                          "speech_rate": 0, "pitch_rate": 0},
        "voice_name": "活泼女声",
        "mode": "tts",
        "model_req_key": "seed_audio_1.5"
      }
    }
  }]
}
```

三个容易踩的点：

1. **`draft_content` 必须是 JSON 字符串**（上游双重编码，写对象得到 `1002`）；
2. `audio_config` 的三个子字段各自带 `type`/`id`，是上游结构体序列化产物，缺了不一定报错但会让下游解析失败；
3. `id_info.item_platform` 固定 `4`。

### 四种模式对应的字段 [抓]

| 北向 mode | 上游 `text_to_speech.mode` | 额外字段 | 是否需要音色 |
|---|---|---|---|
| `tts`（文本朗读） | `tts` | `text` + `audio_config` | **是** |
| `dubbing`（全能配音） | `unified_edit` | `unified_edit_input.{material_list,meta_list}` | 否 |
| `translate`（视频翻译） | `video_translation` | 素材 + `video_translation_param.target_language` | 否 |
| `separate`（音频分离） | `audio_separation` | 素材 | 否 |

全能配音**不带 `id_info`**：声音由模型按文本与素材生成，硬塞一个音色会被忽略。

音乐是另一条 `generate_type`：

```json
{"generate_type": "generate_song",
 "abilities": {"generate_song": {"prompt": "…", "duration": 0, "tags": [],
                                  "model_req_key": "seed_music_1.0"}}}
```

`generate_song` 之外还有 `generate_instrumental`（纯音乐）与
`generate_background_music`（背景音乐）两个枚举 [抓]，本期未开放。

## 3. 计费：`amount` 是预扣上限，不是单价

`extend.m_video_commerce_info_list[].amount` 只是**提交时的预扣上限**，
真实扣费按产物结算：

| 场景 | 提交 amount | 实测扣费 |
|---|---|---|
| 文本朗读（11 字，2.69 s） | 10（网关设的 `max_seconds`） | **1 积分** |
| 全能配音（9 字） | 5 | **1 积分** |
| 音乐（150 s wav） | 1（页面抓包值） | **6 积分** |

⚠️ 页面默认 `audioDuration=360` → `amount=360`，余额不足直接失败。网关把上限
做成显式参数 `max_seconds`（默认 60，上限 180 —— 上游 `get_common_config` 下发
`max_total_audio_duration=180`）。

## 4. 产物解析 [实]

音频的树比图片/视频都浅，但字段会随阶段变化：

```
item_list[].audio.origin_audio.url        ← 完成后
item_list[].audio.origin_audio.duration_ms
item_list[].audio.origin_audio.lyrics     ← 音乐才有
item_list[].common_attr.id                ← item_id
```

实测两次产物的完整形态：

```json
{"type": "audio", "format": "mp3", "duration_ms": 2691,
 "url": "https://v6-artist.vlabvod.com/…", "title": "",
 "item_id": "7713962099260755225", "history_id": "53163143575564"}
```

音乐额外带 `title`（实测「夏岸」）与整段 `lyrics`，格式是 `wav`、150 秒。

**没拿到 url 时不落条目**：否则 `parse_task` 的「状态成功但无产物」判定会被一条
空记录骗过去，客户端拿到 `url=""`。

## 5. 模型清单（`audio_generate/get_common_config`）

请求必须带 `scene_list`（snake_case，三组缺一不可）：

```
POST /mweb/v1/audio_generate/get_common_config?needCache=true&needRefresh=false
{"scene_list": ["song", "tts", "marketing"]}
```

下发的 13 个模型：

| 组 | model_req_key | 显示名 | 模式 |
|---|---|---|---|
| tts | `seed_audio_1.5` | Seed Audio 1.5 | unified_edit / tts / video_translation / audio_separation / omni_dubbing |
| tts | `seed_audio` | Seed Audio 1.0 | omni_dubbing / unified_edit / tts |
| tts | `seedtts3` | Seed TTS 3.0 | tts |
| tts | `tts_model_v3` | Seed TTS | tts |
| tts | `minimax_speech_2.8_hd` / `_2.8_turbo` / `_2.6_hd` / `_2.6_turbo` | MiniMax Speech | tts |
| tts | `speech_v_v3` / `speech_v_v4` | 音频模型 Labs V3/V4 | tts |
| song | `seed_music_1.0` | SeedMusic 1.0 Preview | — |
| song | `minimax_music_3` | MiniMax Music 3.0 | — |
| marketing | `elevenlabs_v4_translation` | ElevenLabs | video_translation |

音色**不在这个响应里**：音色仍由 `/mweb/v1/feed` 的 `effect_type=209` 采集
（见 `scripts/refresh_voices.py`，实测 208 条 → 193 个中文名）。

## 5.1 素材通道：`scene=1` 是 VOD，不是 ImageX（2026-11-30 追加实测）

`POST /mweb/v1/get_upload_token` 的两个 scene 是两套服务：

| scene | space_name | upload_domain | space_type | 用途 |
|---|---|---|---|---|
| 1 | `dreamina` | `vod.bytedanceapi.com` | 1（VOD） | 视频/音频素材、音色克隆 |
| 2 | `tb4s082cfz` | `imagex.bytedanceapi.com` | 2（ImageX） | 图片（现有 uploader 只支持这条） |

**图片的 ImageX 四段式不能复用到音视频**。尝试直接对 `vod.bytedanceapi.com`
调 `ApplyUploadInfo`（版本 2018-08-01 / 2020-11-19 / 2021-01-01 / 2022-01-01 /
2023-01-01 / 2024-01-01）全部返回 `404 InvalidActionOrVersion` —— 该内部域名不暴露
点播 OpenAPI，前端走的是另一条（VOD/TOS 直传）通道。

另一个前端事实：素材上传按钮用的是 **`window.showOpenFilePicker`**（File System
Access API），不是 `<input type=file>`。所以 Playwright 的 `filechooser` 事件永远
不会触发；注入 mock 后前端确实接收了文件（埋点 `import_material` 出现），但没有
发出任何上传请求 —— mock 的 FileSystemFileHandle 没通过它的校验。

## 5.2b 音频分离：用已有音频的 vid 直接跑（已实测）

素材是**结构化对象**，不是 URL。结构来自 bundle 的 serializable 定义：

```
DAUnifiedEditMaterial { material_type, image_info, video_info, audio_info, subject_data }
DAAudioResource      { source_from, vid, duration(ms), name, source_start_ms, ... }
DAAudioSeparationParam { source_material: DAUnifiedEditMaterial, prompt }
```

提交形态（**实测 ret=0，status 50，产出「人声」轨**）：

```json
"text_to_speech": {
  "mode": "audio_separation",
  "model_req_key": "seed_audio_1.5",
  "audio_separation_param": {
    "prompt": "分离人声",
    "source_material": {"material_type": "audio",
      "audio_info": {"vid": "v0287…", "duration": 150000, "name": "song.wav"}}
  }
}
```

两个关键点：
* `vid` 直接用**本网关音频产物的 `audio[].vid`**，不需要重新上传 —— 分离是唯一
  不依赖上传通道的素材模式；
* `duration` 是**毫秒**，不是秒。

实测两次：
| 素材 | 结果 | 扣费 |
|---|---|---|
| 150 s 音乐产物 | success，150 s「人声」wav | ≈30 积分 |
| 1.5 s TTS 产物 | `status=30 generate_failed` | 0 |

`video_translation_param` 结构同构（`{target_language, source_material}` +
`unified_edit_input.material_list` 里放 `material_type=video` 的素材）。

**2026-11-30 追加实测：AI 生成的视频也不能当翻译素材。** 专门用视频生成产出
一条 1280×720/24fps/5s 的 mp4（`video.video_id = v0287…`，扣 24 积分），按
`video_info{vid,…}` 提交，结果：

| 变体 | 结果 |
|---|---|
| `video_info.vid` | `generate_failed`：「当前模型不支持单独使用参考音频」（素材被判成音频） |
| `video_info.video_id` | `1002`（字段不认，证明 `vid` 才是正确字段名） |
| `vid` + `video_id` 同时给 | 同第一条 |
| `material_type` 写 `Video` | `generate_failed` |

结论：`vid` 字段名正确、结构正确，被拒的是**素材来源** —— 翻译与克隆一样只收
用户上传的素材。因此 `translate` 必须等 VOD 上传通道，不能靠生成产物绕过。

## 5.2 音色克隆：`vid` 不够，必须是上传产物

音频产物带 `audio.vid`（VOD 媒资 ID），实测四种组装方式提交
`POST /mweb/v1/voice/submit_task`（`scene:1`，`voiceClone:{audio,name}`）：

| 形态 | 结果 |
|---|---|
| `{vid}` | `status=30, fail_code=1001` |
| `{vid,format,duration_ms,size}` | 1001 |
| `{id: vid}` | 1001 |
| 完整 `origin_audio`（含 url/audio_url/size/duration） | 1001 |
| `{type:"audio", vid, duration, name}`（DAAudioResource 全字段） | 1001 |
| `+ source_from: generate / upload` | 1001 |

素材时长约束来自 `voice_clone_config`：**min 10 s / max 60 s**。我专门生成了一段
16.6 s 的 TTS 音频（符合时长）再试，仍然 1001。

结论：结构本身是对的，被拒的原因是**素材来源** —— AI 合成的音频不允许用于声音
复刻（合规限制）。克隆必须用**真人录音上传**，因此依赖尚未打通的 VOD 上传通道。

## 6. 未开放的部分（有事实，但没有实测）

* **视频翻译**：结构已完全确认（`video_translation_param.source_material`），
  只缺视频 `vid` 来源。网关没有视频素材入口，因此 `ENABLED_MODES` 不含它，
  接口回 400 并说明原因。
* **音色克隆**：素材对象结构已确认，但实测 AI 合成音频被拒（1001），
  且需要真人录音 → 依赖 VOD 上传通道，本期不开放。
* **纯音乐 / 背景音乐**：枚举存在，未验证参数。

## 7. 复现方式

```bash
# 只读：拉模型与模式清单（免费）
uv run python - <<'PY'
from app.upstream.client import JimengClient
from app.upstream import audio_async as A
# client 构造见 scripts/audio_async_probe.py
PY

# 真实提交（会计费，单次 ≤10 积分）
PYTHONPATH=. uv run python scripts/audio_async_probe.py tts
```
