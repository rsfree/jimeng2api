#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""异步音频南向适配：`audio_base_component` 草稿 → `aigc_draft/generate`。

**事实口径（2026-11-30 真实抓包，均来自登录态页面拦截，非推测）**：

* 提交端点与图片/视频同一个：`/mweb/v1/aigc_draft/generate`；
* 组件是第三棵树 `audio_base_component`，`generate_type` 为字符串枚举；
* 提交即返回 `submit_id`，**异步**；产物靠 `get_history_by_ids` 轮询；
* 计费：`extend.m_video_commerce_info_list[].amount` 是**预扣上限**，
  `billing_mode=per_second`（配音）或按首（音乐，实测 amount=1）；
* 同步试听是另一条路（`/mweb/v1/tts_generate`，见 `tts.py`），不走这里。

四条取舍：

1. **模式显式声明，不靠猜**。同一个模型能跑哪几种模式由上游
   `audio_generate/get_common_config` 的 `audio_generate_mode` 枚举给出；
   请求里传了模型不支持的 mode 就 400，不静默换模式（换模式等于换产物）。
2. **预扣上限由调用方声明**。页面默认按 360 秒预扣 360 积分，余额不够就
   直接失败；网关把 `max_seconds` 做成显式参数并默认 60，避免"一句话配音
   扣光余额"。
3. **音色 ID 与音色名一起下发**。上游对 `id_info.id`（数字）与 `voice_name`
   都要，缺一个就可能走到默认音色。
4. **素材（视频翻译/音频分离）只收已上传的 tos uri**，不收裸 URL：
   上游要的是自家对象存储里的引用，转存由 service 层负责。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from ..config import settings

#: 上游音频配置（模型清单、模式枚举、音色表、时长边界）。免费只读。
PATH_AUDIO_CONFIG = "/mweb/v1/audio_generate/get_common_config"

#: 草稿版本。与 `settings.da_version` 同源，写死一份便于单测比对抓包。
DRAFT_VERSION = "3.3.40"
DRAFT_MIN_VERSION = "3.3.27"
COMPONENT_MIN_VERSION = "3.2.3"

#: 音色 ID 的平台位。网页端固定 4（抓包如此），换成别的会让 id_info 不被识别。
VOICE_ITEM_PLATFORM = 4

#: 音频组件类型（前端 `audio_base_component`）
COMPONENT_TYPE = "audio_base_component"

#: 北向模式 → 上游 `text_to_speech.mode`（音乐没有 mode，走 generate_song）
MODE_TTS = "tts"
MODE_DUBBING = "dubbing"
MODE_TRANSLATE = "translate"
MODE_SEPARATE = "separate"
MODE_MUSIC = "music"

#: 北向模式 → 上游 mode 字面量（音乐为 None）
UPSTREAM_MODE: dict[str, str | None] = {
    MODE_TTS: "tts",
    MODE_DUBBING: "unified_edit",
    MODE_TRANSLATE: "video_translation",
    MODE_SEPARATE: "audio_separation",
    MODE_MUSIC: None,
}

#: `metrics_extra.sceneOptions[].scene`：只影响报表，不影响产物。
#: 照抄抓包，缺了它上游仍会跑，但报表里分不清能力来源。
SCENE_BY_MODE: dict[str, str] = {
    MODE_TTS: "AudioTTSGenerate",
    MODE_DUBBING: "AudioTTSGenerate",
    MODE_TRANSLATE: "VideoVoiceTranslation",
    MODE_SEPARATE: "AudioSeparation",
    MODE_MUSIC: "AudioSongGenerate",
}

#: 计费 benefit_type（抓包原文）。金额只是上限，真实扣费按产物时长结算。
BENEFIT_BY_MODE: dict[str, str] = {
    MODE_TTS: "dreamina_dubbing_no_reference_video_output",
    MODE_DUBBING: "dreamina_dubbing_no_reference_video_output",
    MODE_TRANSLATE: "dreamina_video_translation_output",
    MODE_SEPARATE: "dreamina_audio_separation_output",
    MODE_MUSIC: "dreamina_audio_seed_music_10_1",
}

#: 带参考视频的配音换 benefit（上游按"有没有参考素材"分两个计费项）
BENEFIT_DUBBING_WITH_REFERENCE = "dreamina_dubbing_with_reference_video_output"

DEFAULT_MAX_SECONDS = 60
#: 上游 `get_common_config` 下发 `max_total_audio_duration=180`（2026-11-30 实测）。
#: 页面按 360 预扣只是 UI 的保守值，提交超过 180 秒会被上游拒。
MAX_SECONDS_LIMIT = 180

#: **本部署实际开放**的模式。
#:
#: `separate`（音频分离）已实测通过：素材用 `source_material.audio_info` 的
#: `{vid, duration, name}`，可以直接引用**已有音频产物**，不需要重新上传。
#:
#: `translate`（视频翻译）结构同构（`video_translation_param.source_material`），
#: 但没有可用的视频素材（账号内没有视频产物，上传通道也没打通），因此仍不开放。
ENABLED_MODES: tuple[str, ...] = (MODE_TTS, MODE_DUBBING, MODE_MUSIC, MODE_SEPARATE)

#: 未开放模式的原因（进 400 文案与 `/v1/audio/capabilities`）
DISABLED_REASON: dict[str, str] = {
    MODE_TRANSLATE: "视频翻译需要视频 vid 素材；网关没有视频素材来源，暂未开放",
}


@dataclass(frozen=True)
class AudioModel:
    """一个音频模型。`model_req_key` 是上游标识，只留在服务端。"""

    key: str                         # 对外 id
    model_req_key: str               # 上游 model_req_key
    name: str
    modes: tuple[str, ...]           # 支持的模式（北向）
    aliases: tuple[str, ...] = ()
    #: 实测/页面标注的单价。0 = 未实测，面板显示"—"而不是编一个数。
    credits_per_second: float = 0.0
    credits_per_song: float = 0.0
    #: 必须绑定音色（tts/dubbing 为 True；音乐为 False）
    needs_voice: bool = False
    experimental: bool = False
    notes: str = ""
    extra: dict = field(default_factory=dict)


#: 模型表。`model_req_key` 与模式取自 `audio_generate/get_common_config`
#: （2026-11-30 抓取，10 个 tts + 2 个 song + 1 个 marketing）。
#:
#: 只有 Seed Audio 1.5 同时具备四种文本模式；其余 tts 模型只有 `tts`。
#: **不把不支持的模式挂上去** —— 调用方看到的能力面必须与上游一致。
MODELS: dict[str, AudioModel] = {
    m.key: m for m in (
        AudioModel(
            key="jimeng-tts", model_req_key="seed_audio_1.5",
            name="Seed Audio 1.5",
            modes=(MODE_TTS, MODE_DUBBING, MODE_TRANSLATE, MODE_SEPARATE),
            aliases=("seed-audio-1.5", "seed_audio_1.5", "配音", "全能配音"),
            needs_voice=True,
            notes="全能：文本朗读/全能配音/视频翻译/音频分离；页面按秒计费",
        ),
        AudioModel(
            key="jimeng-tts-1.0", model_req_key="seed_audio",
            name="Seed Audio 1.0",
            modes=(MODE_TTS, MODE_DUBBING),
            aliases=("seed-audio", "seed_audio"),
            needs_voice=True,
        ),
        AudioModel(
            key="jimeng-tts-3", model_req_key="seedtts3",
            name="Seed TTS 3.0",
            modes=(MODE_TTS,),
            aliases=("seed-tts-3", "seedtts3"),
            needs_voice=True,
        ),
        AudioModel(
            key="jimeng-tts-seed", model_req_key="tts_model_v3",
            name="Seed TTS",
            modes=(MODE_TTS,),
            aliases=("tts_model_v3",),
            needs_voice=True,
        ),
        AudioModel(
            key="jimeng-tts-minimax-28hd", model_req_key="minimax_speech_2.8_hd",
            name="MiniMax Speech 2.8 HD",
            modes=(MODE_TTS,), aliases=("minimax_speech_2.8_hd",),
            needs_voice=True,
        ),
        AudioModel(
            key="jimeng-tts-minimax-28turbo", model_req_key="minimax_speech_2.8_turbo",
            name="MiniMax Speech 2.8 Turbo",
            modes=(MODE_TTS,), aliases=("minimax_speech_2.8_turbo",),
            needs_voice=True,
        ),
        AudioModel(
            key="jimeng-tts-minimax-26hd", model_req_key="minimax_speech_2.6_hd",
            name="MiniMax Speech 2.6 HD",
            modes=(MODE_TTS,), aliases=("minimax_speech_2.6_hd",),
            needs_voice=True,
        ),
        AudioModel(
            key="jimeng-tts-minimax-26turbo", model_req_key="minimax_speech_2.6_turbo",
            name="MiniMax Speech 2.6 Turbo",
            modes=(MODE_TTS,), aliases=("minimax_speech_2.6_turbo",),
            needs_voice=True,
        ),
        AudioModel(
            key="jimeng-tts-labs-v3", model_req_key="speech_v_v3",
            name="音频模型 Labs V3", modes=(MODE_TTS,),
            aliases=("speech_v_v3",), needs_voice=True,
        ),
        AudioModel(
            key="jimeng-tts-labs-v4", model_req_key="speech_v_v4",
            name="音频模型 Labs V4", modes=(MODE_TTS,),
            aliases=("speech_v_v4",), needs_voice=True,
            notes="支持多人对话（页面说明）",
        ),
        AudioModel(
            key="jimeng-music", model_req_key="seed_music_1.0",
            name="SeedMusic 1.0 Preview",
            modes=(MODE_MUSIC,),
            aliases=("seed_music_1.0", "seed-music", "音乐生成"),
            notes="实测 150 秒 1 首扣 6 积分（页面上报 amount=1 只是预扣占位）",
        ),
        AudioModel(
            key="jimeng-music-minimax", model_req_key="minimax_music_3",
            name="MiniMax Music 3.0",
            modes=(MODE_MUSIC,), aliases=("minimax_music_3",),
            credits_per_song=0.0, experimental=True,
            notes="页面有配置；未实测单价",
        ),
    )
}

#: 上游 key → 对外 id（反向表，`/v1/models` 与解析共用）
_BY_REQ_KEY: dict[str, AudioModel] = {m.model_req_key: m for m in MODELS.values()}

#: 别名（含中文名）反查
_ALIASES: dict[str, AudioModel] = {}
for _m in MODELS.values():
    _ALIASES[_m.key] = _m
    _ALIASES[_m.model_req_key] = _m
    _ALIASES[_m.name.lower()] = _m
    for _a in _m.aliases:
        _ALIASES[_a.lower()] = _m


class AudioParamError(ValueError):
    """北向参数错误 —— 路由层映射为 400，`param` 指向字段。"""

    def __init__(self, message: str, *, param: str | None = None) -> None:
        super().__init__(message)
        self.param = param


def needs_voice(mode: str) -> bool:
    """该模式是否必须绑音色。

    **只有 `tts` 需要**：`omni_dubbing`（unified_edit）由模型按文本与素材
    自己产生声音，抓包里连 `id_info` 都没有；音乐同理。把"模型有 tts 模式"
    当成"所有模式都要音色"，会让配音请求被一句 `voice 不能为空` 挡掉。
    """
    return (mode or "") == MODE_TTS


def is_audio_model(name: str) -> bool:
    return (name or "").strip().lower() in _ALIASES


def get(key: str) -> AudioModel | None:
    return _ALIASES.get((key or "").strip().lower())


def resolve(name: str, mode: str = "") -> tuple[AudioModel, str]:
    """模型 + 模式 → 校验过的组合。模式缺省取模型的第一种**已开放**模式。"""
    m = get(name)
    if m is None:
        raise AudioParamError(
            f"未知音频模型 {name!r}，可用：{[x.key for x in MODELS.values()]}",
            param="model")
    want = (mode or "").strip().lower()
    if not want:
        for md in m.modes:
            if md in ENABLED_MODES:
                return m, md
        raise AudioParamError(
            f"{m.name} 的模式 {list(m.modes)} 都未开放", param="model")
    if want not in m.modes:
        raise AudioParamError(
            f"{m.name} 不支持 mode={want!r}，它支持：{list(m.modes)}", param="mode")
    if want not in ENABLED_MODES:
        raise AudioParamError(
            f"mode={want!r} 暂未开放：{DISABLED_REASON.get(want, '未实测')}",
            param="mode")
    return m, want


def models_view(include_experimental: bool = False) -> list[dict]:
    """`/v1/models` 与能力面板共用：对外 id + 模式 + 是否需音色。

    `modes` 是**上游真实能力面**，`enabled_modes` 是本部署开放的那些 ——
    两个都给，客户端才不会拿 `translate` 去试探然后收一个 400。
    """
    out: list[dict] = []
    for m in MODELS.values():
        if m.experimental and not include_experimental:
            continue        # 清单里出现就必须真能提交
        out.append({
            "id": m.key,
            "object": "model",
            "owned_by": "jimeng-audio",
            "modes": list(m.modes),
            "enabled_modes": [x for x in m.modes if x in ENABLED_MODES],
            "needs_voice": m.needs_voice,
            "name": m.name,
            "experimental": m.experimental,
            "credits_per_song": m.credits_per_song or None,
            "note": m.notes or None,
        })
    return out


# --------------------------------------------------------------------- 草稿
def _uid() -> str:
    from .postedit import uid          # 复用同一实现，避免两份 uuid 约定
    return uid()


def _meta() -> dict:
    """组件 metadata。字段来自抓包；`created_time_in_ms` 必须是 ISO 字符串。"""
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return {
        "type": "", "id": _uid(), "created_platform": 3,
        "created_platform_version": "", "created_time_in_ms": now,
        "created_did": "",
    }


# --------------------------------------------------------------------- 素材
MATERIAL_AUDIO = "audio"
MATERIAL_VIDEO = "video"


def build_material(*, kind: str, vid: str, duration_ms: int = 0,
                   name: str = "") -> dict:
    """`DAUnifiedEditMaterial`（2026-11-30 从 bundle 的 serializable 定义取证）。

    ```
    DAUnifiedEditMaterial { material_type, image_info, video_info,
                            audio_info, subject_data, ... }
    DAAudioResource { source_from, vid, duration(ms), name, source_start_ms, ... }
    ```

    **素材是结构化对象，不是 URL 引用** —— 传下载地址会被 `1002` 拒掉。
    `vid` 来自产物（`audio.vid`）或上传，`duration` 单位是毫秒。
    """
    if not vid:
        raise AudioParamError("素材缺 vid", param="reference")
    if kind == MATERIAL_AUDIO:
        return {"material_type": MATERIAL_AUDIO,
                "audio_info": {"type": "", "id": _uid(), "vid": vid,
                               "duration": int(duration_ms or 0), "name": name}}
    if kind == MATERIAL_VIDEO:
        return {"material_type": MATERIAL_VIDEO,
                "video_info": {"type": "", "id": _uid(), "vid": vid,
                               "duration": int(duration_ms or 0), "name": name,
                               "fps": 0, "width": 0, "height": 0}}
    raise AudioParamError(f"未知素材类型 {kind!r}", param="reference")


def build_tts_ability(*, model: AudioModel, mode: str, text: str,
                      voice_id: str = "", voice_name: str = "",
                      audio_format: str = "mp3", sample_rate: int = 24000,
                      speech_rate: int = 0, materials: list[dict] | None = None,
                      target_language: str = "", source_material: dict | None = None,
                      prompt: str = "") -> dict:
    """`abilities.text_to_speech`。

    抓包要点：
    * `text` 在 `tts` 模式下才有内容，`unified_edit` 走 `unified_edit_input`；
    * `audio_config` 三个子字段都带自己的 `type`/`id`（上游结构体序列化产物）；
    * `id_info.item_platform` 固定 4；
    * `audio_separation` / `video_translation` 的素材在各自的 `*_param.source_material`
      （实测：分离可用已有音频 vid，成功产出「人声」轨）。
    """
    up_mode = UPSTREAM_MODE[mode]
    ability: dict[str, Any] = {
        "type": "", "id": _uid(), "min_version": DRAFT_MIN_VERSION,
        "text": text if mode == MODE_TTS else "",
        "voice_name": voice_name,
        "mode": up_mode,
        "model_req_key": model.model_req_key,
    }
    if voice_id:
        ability["id_info"] = {"id": str(voice_id),
                              "item_platform": VOICE_ITEM_PLATFORM}
    if mode == MODE_TTS:
        ability["audio_config"] = {
            "type": "", "id": _uid(), "format": audio_format,
            "sample_rate": int(sample_rate), "speech_rate": int(speech_rate),
            "pitch_rate": 0,
        }
    if mode == MODE_DUBBING:
        ability["unified_edit_input"] = {
            "type": "", "id": _uid(),
            "material_list": materials or [],
            "meta_list": ([{"type": "", "id": _uid(), "meta_type": "text",
                            "text": text}] if text else []),
        }
    if mode == MODE_SEPARATE:
        ability["audio_separation_param"] = {
            "type": "", "id": _uid(), "prompt": prompt,
            "source_material": source_material or {},
        }
    if mode == MODE_TRANSLATE:
        ability["video_translation_param"] = {
            "type": "", "id": _uid(), "target_language": target_language,
            "source_material": source_material or {},
        }
    return ability


def build_song_ability(*, model: AudioModel, prompt: str,
                       duration_ms: int = 0, tags: list[str] | None = None,
                       lyrics: str = "") -> dict:
    """`abilities.generate_song`（音乐）。`duration=0` 表示由上游决定长度。"""
    ab: dict[str, Any] = {
        "type": "", "id": _uid(), "prompt": prompt,
        "duration": int(duration_ms or 0), "tags": tags or [],
        "model_req_key": model.model_req_key,
    }
    if lyrics:
        ab["lyrics"] = lyrics
    return ab


def build_draft(*, model: AudioModel, mode: str, text: str = "",
                voice_id: str = "", voice_name: str = "",
                audio_format: str = "mp3", sample_rate: int = 24000,
                speech_rate: int = 0, materials: list[dict] | None = None,
                target_language: str = "", duration_ms: int = 0,
                tags: list[str] | None = None, lyrics: str = "",
                source_material: dict | None = None,
                prompt: str = "") -> dict:
    """整棵 `draft_content`。返回 dict，序列化由调用方做（上游要字符串）。"""
    if mode == MODE_MUSIC:
        ability_name = "generate_song"
        ability = build_song_ability(model=model, prompt=text,
                                     duration_ms=duration_ms, tags=tags,
                                     lyrics=lyrics)
        generate_type = "generate_song"
    else:
        ability_name = "text_to_speech"
        ability = build_tts_ability(
            model=model, mode=mode, text=text, voice_id=voice_id,
            voice_name=voice_name, audio_format=audio_format,
            sample_rate=sample_rate, speech_rate=speech_rate,
            materials=materials, target_language=target_language,
            source_material=source_material, prompt=prompt)
        generate_type = "generate_tts"
    comp_id = _uid()
    return {
        "type": "draft", "id": _uid(),
        "min_version": DRAFT_MIN_VERSION, "min_features": [],
        "is_from_tsn": True, "version": DRAFT_VERSION,
        "main_component_id": comp_id,
        "component_list": [{
            "type": COMPONENT_TYPE, "id": comp_id,
            "min_version": COMPONENT_MIN_VERSION, "min_features": [],
            "aigc_mode": "workbench",
            "metadata": _meta(),
            "generate_type": generate_type,
            "abilities": {"type": "", "id": _uid(), ability_name: ability},
        }],
    }


def _scene_option(*, model: AudioModel, mode: str, max_seconds: int,
                  benefit: str, has_reference: bool) -> str:
    """`metrics_extra.sceneOptions` 是**字符串里再套 JSON**（抓包如此）。"""
    opt = [{
        "type": "audio",
        "scene": SCENE_BY_MODE[mode],
        "audioDuration": int(max_seconds),
        "modelReqKey": model.model_req_key,
        "benefitAmount": int(max_seconds),
        "modelConfig": {
            "key": model.model_req_key,
            "commercialConfig": {
                "amount": 0, "resourceSubType": "aigc",
                "resourceIdType": "str", "resourceId": "generate_audio",
                "benefitType": benefit,
                "billingMode": "per_song" if mode == MODE_MUSIC else "per_second",
            },
        },
        "batchNumber": 1,
        "reportParams": {"cashierBusinessExtra": {}},
    }]
    if has_reference:
        opt[0]["hasReference"] = True
    return json.dumps(opt, separators=(",", ":"), ensure_ascii=False)


def build_submit_body(*, model: AudioModel, mode: str, submit_id: str,
                      aid: str, text: str = "", voice_id: str = "",
                      voice_name: str = "", audio_format: str = "mp3",
                      sample_rate: int = 24000, speech_rate: int = 0,
                      materials: list[dict] | None = None,
                      target_language: str = "", duration_ms: int = 0,
                      tags: list[str] | None = None, lyrics: str = "",
                      max_seconds: int = DEFAULT_MAX_SECONDS,
                      workspace_id: int = 0,
                      source_material: dict | None = None,
                      prompt: str = "") -> dict:
    """提交体。`draft_content` 是字符串（上游双重编码，写对象会得到 1002）。"""
    draft = build_draft(
        model=model, mode=mode, text=text, voice_id=voice_id,
        voice_name=voice_name, audio_format=audio_format,
        sample_rate=sample_rate, speech_rate=speech_rate,
        materials=materials, target_language=target_language,
        duration_ms=duration_ms, tags=tags, lyrics=lyrics,
        source_material=source_material, prompt=prompt)
    has_ref = bool(materials)
    benefit = BENEFIT_BY_MODE[mode]
    if mode == MODE_DUBBING and has_ref:
        benefit = BENEFIT_DUBBING_WITH_REFERENCE
    amount = 1 if mode == MODE_MUSIC else max(1, int(max_seconds))
    extend: dict[str, Any] = {
        "m_video_commerce_info_list": [{
            "amount": amount, "benefit_type": benefit,
            "resource_id": "generate_audio", "resource_id_type": "str",
            "resource_sub_type": "aigc",
        }],
        "root_model": model.model_req_key,
    }
    if workspace_id:
        extend["workspace_id"] = int(workspace_id)
    metrics = {
        "isAiLyric": mode == MODE_MUSIC,
        "lyricCnt": len(lyrics or ""),
        "isRandomInspiration": False,
        "promptSource": "custom",
        "enterFrom": "click",
        "position": "api",
        "sceneOptions": _scene_option(
            model=model, mode=mode, max_seconds=amount, benefit=benefit,
            has_reference=has_ref),
        "modelNameStarlingKey": "",
        "expressionTagDelimiter": None,
        "isRegenerate": False,
    }
    return {
        "extend": extend,
        "submit_id": submit_id,
        "metrics_extra": json.dumps(metrics, separators=(",", ":"),
                                    ensure_ascii=False),
        "draft_content": json.dumps(draft, separators=(",", ":"),
                                    ensure_ascii=False),
        "http_common_info": {"aid": int(aid)},
    }


# ----------------------------------------------------------------- 配置解析
def parse_common_config(payload: dict) -> dict:
    """把 `audio_generate/get_common_config` 收敛成能力表。

    只保留可复用的三样：模型（含模式）、音色、时长边界。价格字段上游
    给的是 `amount: 0` + `billing_mode`，真实单价只能靠实测，不在这里编。
    """
    data = (payload or {}).get("data") or {}
    out: dict[str, Any] = {"models": [], "voices": [], "bounds": {}}
    for group in ("marketing", "song", "tts"):
        for m in ((data.get(group) or {}).get("model_list") or []):
            modes: list[str] = []
            for opt in (m.get("options") or []):
                if opt.get("key") == "audio_generate_mode":
                    modes = ((opt.get("enum_val") or {}).get("string_value")) or []
            out["models"].append({
                "group": group,
                "model_req_key": m.get("model_req_key") or "",
                "name": m.get("model_name") or "",
                "tip": m.get("model_tip") or "",
                "modes": modes,
                "status": m.get("model_status"),
            })
    # 音色：config 里以 `voice_list` / `tts_config.voice_list` 形态出现，
    # 不同版本字段名不一致，这里按"有 id 与 name 的对象"统一收。
    seen: set[str] = set()

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 8 or not isinstance(node, (dict, list)):
            return
        if isinstance(node, list):
            for x in node:
                walk(x, depth + 1)
            return
        vid = node.get("id") or node.get("voice_id")
        name = node.get("name") or node.get("voice_name")
        if isinstance(vid, str) and vid.isdigit() and isinstance(name, str) and name:
            if vid not in seen:
                seen.add(vid)
                out["voices"].append({"id": vid, "name": name})
            return
        for v in node.values():
            walk(v, depth + 1)

    walk(data)
    for key in ("max_audio_duration", "min_audio_duration",
                "max_total_audio_duration", "max_audio_count"):
        val = _find_key(data, key)
        if isinstance(val, (int, float)):
            out["bounds"][key] = val
    return out


def _find_key(node: Any, key: str, depth: int = 0) -> Any:
    if depth > 6 or not isinstance(node, (dict, list)):
        return None
    if isinstance(node, dict):
        if key in node:
            return node[key]
        for v in node.values():
            hit = _find_key(v, key, depth + 1)
            if hit is not None:
                return hit
        return None
    for x in node:
        hit = _find_key(x, key, depth + 1)
        if hit is not None:
            return hit
    return None


def capabilities() -> dict:
    """交付文档与 `/v1/audio/capabilities` 共用。"""
    return {
        "async_models": models_view(
            include_experimental=settings.audio_experimental),
        "modes": sorted(UPSTREAM_MODE),
        "enabled_modes": list(ENABLED_MODES),
        "disabled_modes": DISABLED_REASON,
        "default_max_seconds": DEFAULT_MAX_SECONDS,
        "max_seconds_limit": MAX_SECONDS_LIMIT,
        "billing": "per_second（配音/朗读，提交按上限预扣）｜per_song（音乐）",
        "upstream": "async",
    }
