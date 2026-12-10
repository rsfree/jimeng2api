# -*- coding: utf-8 -*-
"""视频生成：`video_base_component` + `gen_video`。

与图片（`aigc_draft/generate` + `component_list[].abilities.<能力>`）**不是一套**：
视频组件只有 `generate_type` / `abilities` / `process_type` 三个字段，参数全在
`abilities.gen_video.text_to_video_params` 里，且 `generate_type` 是**字符串**枚举。

契约来源（2026-11-20 / 2026-12-10）：
* 结构：前端 bundle 的 `serializable()` 装饰器（`lib-agreement-0/1/2.*.js`）；
* 取值：`POST /mweb/v1/video_generate/get_common_config`（23 个模型的 model_req_key、
  分辨率、统一编辑素材上限）；
* 实测：`dreamina_seedance_40_mini` / 720p / 4s 提交成功，48 次轮询后 success，
  产物 1280×720 mp4、可下载（HTTP 206 / video/mp4）。扣 **24 积分**。

## 三种入参（互斥）

| 模式 | 草稿里的字段 | 语义 |
|---|---|---|
| 文生视频 | 无 | 纯 prompt |
| 首/尾帧 | `first_frame_image` / `end_frame_image`（**扁平**对象） | 真起点/终点 |
| 全能参考 | `unified_edit_input`（`material_list` + `meta_list`） | 多张参考图，2.5 还能带视频/音频 |

「全能参考」不是 `video_ref_params`：后者只有 `generate_type/item_id/origin_history_id`，
是引用**历史作品**的指针；多素材参考走 `DAUnifiedEditInput`（字段见
`build_unified_edit_input`）。别把两者搞混 —— 套错不会报错，只会静默失效。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from typing import Any

from .postedit import uid

#: 视频组件的 `generate_type`（字符串枚举，不是 gen_type 数字）
GENERATE_TYPE = "gen_video"
#: `DAVideoProcessType.VideoGen`
PROCESS_TYPE = 1
#: `DAVideoMode._default`
VIDEO_MODE = 2

#: `/mweb/v1/video_generate/get_common_config` 下发的边界
DURATION_MIN_MS = 4000
DURATION_MAX_MS = 15000
RESOLUTIONS = ("720p", "1080p")
#: 实测过的比例（"16:9" 这个写法被上游接受）
ASPECT_RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")

#: 实测单价（积分/秒，720p）。**不同模型差 3 倍**，所以放在模型上而不是全局：
#:   2.0 mini   4s=24、5s=30  → ≈6
#:   2.5 Flash  4s=76         → ≈19
#: 只用于面板提示与选型，**不参与计费**（真实扣费以上游为准，见 reconcile）。
#: 0 表示未实测，面板显示"—"而不是编一个数。
CREDITS_UNKNOWN = 0.0


@dataclass(frozen=True)
class VideoModel:
    """一个视频模型。`key` 是上游 `model_req_key`，只留在服务端。"""

    key: str                    # 对外 id（如 jimeng-video）
    model_req_key: str          # 上游 key（如 dreamina_seedance_40_mini）
    name: str
    aliases: tuple[str, ...] = ()
    durations: tuple[int, ...] = (5000,)     # 秒级档位，UI 上的 5s/10s
    resolutions: tuple[str, ...] = RESOLUTIONS
    experimental: bool = False
    #: 实测单价（积分/秒，720p）；0 = 未实测
    credits_per_second: float = CREDITS_UNKNOWN
    notes: str = ""
    extra: dict = field(default_factory=dict)
    #: 「全能参考」素材上限（0 = 该模型不开放统一编辑输入）。
    #: 取值来自 `get_common_config.model_list[].options[unified_edit]`，
    #: 与官方口径一致：2.0 = 9 图 / 3 视频 / 3 音频（总 12），
    #: 2.5 = 30/10/10（总 50），2.5 Flash = 10/5/5（总 20）。
    ref_images: int = 0
    ref_videos: int = 0
    ref_audios: int = 0
    ref_total: int = 0
    #: 单次时长上限（秒）。全局 config 是 15s，但 **HappyWan 的模型级滑杆
    #: 给到 45s**（display_info 也写 4s–45s）—— 拿全局值套会把能力砍掉 2/3。
    max_duration_s: int = 15
    #: 是否支持尾帧。`input_media_type` 没有 `end_frame` 的模型（1.0 系列、
    #: HappyHorse 两代）传尾帧不会报错，只会静默无效 —— 所以在入口拒。
    supports_end_frame: bool = True


#: 能力表：2026-12-10 抓 `video_generate/get_common_config` 的 `options`。
#: **不要拿它当静态承诺** —— 上游发版就变，面板要能看出抓取日期。
#: 只收会影响路由的字段：分辨率档位 + 「全能参考」素材上限。
MODEL_CAPS: dict[str, dict] = {
    # 2.5 系列：分辨率与参考上限差异最大，Flash 没有 1080p/4k
    "dreamina_seedance_45_pro": {
        "resolutions": ("480p", "720p", "1080p", "4k"),
        "ref_images": 30, "ref_videos": 10, "ref_audios": 10, "ref_total": 50},
    "dreamina_seedance_45_flash": {
        "resolutions": ("480p", "720p"),
        "ref_images": 10, "ref_videos": 5, "ref_audios": 5, "ref_total": 20},
    "dreamina_seedance_45_pro_draft": {
        "resolutions": ("480p",),
        "ref_images": 30, "ref_videos": 10, "ref_audios": 10, "ref_total": 50},
    # 2.0 系列：9 图 / 3 视频 / 3 音频，总 12
    "dreamina_seedance_40_mini": {
        "resolutions": ("480p", "720p"),
        "ref_images": 9, "ref_videos": 3, "ref_audios": 3, "ref_total": 12},
    "dreamina_seedance_40": {
        "resolutions": ("720p",),
        "ref_images": 9, "ref_videos": 3, "ref_audios": 3, "ref_total": 12},
    "dreamina_seedance_40_pro": {
        "resolutions": ("720p",),
        "ref_images": 9, "ref_videos": 3, "ref_audios": 3, "ref_total": 12},
    "dreamina_seedance_40_vision": {
        "resolutions": ("480p", "720p"),
        "ref_images": 9, "ref_videos": 3, "ref_audios": 3, "ref_total": 12},
    "dreamina_seedance_40_pro_vision": {
        "resolutions": ("480p", "720p", "1080p", "4k"),
        "ref_images": 9, "ref_videos": 3, "ref_audios": 3, "ref_total": 12},
    # Wan 3.0 也支持视频/音频参考（10 图 / 5 视频 / 5 音频）
    "dreamina_wan_30_prime": {
        "resolutions": ("720p", "1080p"),
        "ref_images": 10, "ref_videos": 5, "ref_audios": 5, "ref_total": 20},
    "dreamina_wan_30": {
        "resolutions": ("720p", "1080p"),
        "ref_images": 10, "ref_videos": 5, "ref_audios": 5, "ref_total": 20},
    # HappyWan（Tongyi Lab）：50 图 / 10 视频 / 10 音频，总 70；
    # config 的 duration 滑杆是 4–45s，但全局 display_range 仍写 15s 上限，
    # 网关先按 15s 收（两侧冲突时宁可少收，不拿计费去试边界）。
    "dreamina_happywan": {
        "resolutions": ("480p", "720p", "1080p"), "max_duration_s": 45,
        "ref_images": 50, "ref_videos": 10, "ref_audios": 10, "ref_total": 70},
    "dreamina_happywan_prime": {
        "resolutions": ("480p", "720p", "1080p"), "max_duration_s": 45,
        "ref_images": 50, "ref_videos": 10, "ref_audios": 10, "ref_total": 70},
    # HappyHorse / Vidu：只做图参考，没有视频/音频参考
    "dreamina_happyhorse_v1_1": {
        "resolutions": ("720p", "1080p"), "supports_end_frame": False,
        "ref_images": 9, "ref_videos": 0, "ref_audios": 0, "ref_total": 9},
    "dreamina_happyhorse_v1_0": {
        "resolutions": ("720p", "1080p"), "supports_end_frame": False,
        "ref_images": 9, "ref_videos": 0, "ref_audios": 0, "ref_total": 9},
    "dreamina_vidu_q3": {
        "resolutions": ("720p", "1080p"),
        "ref_images": 7, "ref_videos": 0, "ref_audios": 0, "ref_total": 7},
    "dreamina_vidu_q2": {
        "resolutions": ("720p", "1080p"),
        "ref_images": 7, "ref_videos": 0, "ref_audios": 0, "ref_total": 7},
    # 1.0 只有 prompt / first_frame，没有统一编辑
    "dreamina_ic_generate_video_model_vgfm_3.0_pro": {
        "resolutions": ("1080p",), "supports_end_frame": False},
    "dreamina_ic_generate_video_model_vgfm_3.0_fast": {
        "resolutions": ("720p", "1080p"), "supports_end_frame": False},
}

#: 分两批：
#:   * 第一批（下面 5 个）有实测价格，是主力；
#:   * 第二批（Wan / Vidu / HappyHorse / Seedance 1.0 等）来自
#:     `/mweb/v1/video_generate/get_common_config` 的 model_list（2026-11-25 抓，
#:     共 18 项）。这些**只确认了上游有配置、显示名明确**，没有逐个提交验证，
#:     也没有实测单价，所以 `credits_per_second=0` + `experimental=True`：
#:     面板显示"—"，调用方也能看出它们的证据等级不同。
#:   * `dreamina_seedance_45_pro_recast` / `dreamina_wan_30_recast` 两个显示名为空，
#:     语义未取证，暂不开放。
_RAW_MODELS: tuple[VideoModel, ...] = (
        VideoModel(
            key="jimeng-video", model_req_key="dreamina_seedance_40_mini",
            name="视频生成（Seedance 2.0 mini）",
            aliases=("视频生成", "视频", "seedance-mini"),
            durations=(5, 10), credits_per_second=6.0,
            notes="默认模型；实测 4s=24 积分、5s=30 积分（720p）",
        ),
        VideoModel(
            key="jimeng-video-fast", model_req_key="dreamina_seedance_40",
            name="视频生成（Seedance 2.0 Fast）",
            aliases=("视频快速",), durations=(5, 10),
        ),
        VideoModel(
            key="jimeng-video-pro", model_req_key="dreamina_seedance_40_pro",
            name="视频生成（Seedance 2.0）",
            aliases=("视频专业",), durations=(5, 10),
        ),
        VideoModel(
            key="jimeng-video-25", model_req_key="dreamina_seedance_45_pro",
            name="视频生成（Seedance 2.5）",
            aliases=("视频2.5",), durations=(5, 10),
        ),
        VideoModel(
            key="jimeng-video-25-flash", model_req_key="dreamina_seedance_45_flash",
            name="视频生成（Seedance 2.5 Flash）",
            aliases=("视频2.5快速", "seedance-flash"), durations=(5, 10),
            credits_per_second=19.0,
            notes="实测 4s=76 积分（720p），是 2.0 mini 的 3.2 倍；耗时约 108 秒",
        ),
        # ---- 以下 11 个来自上游配置，未逐个提交验证（experimental=True）
        VideoModel(
            key="jimeng-video-wan30-prime", model_req_key="dreamina_wan_30_prime",
            name="视频生成（Wan 3.0 Prime）", aliases=("wan3-prime", "万相3prime"),
            durations=(5, 10), credits_per_second=66.0,
            notes="实测 5s=330 积分（720p，2026-11-25），产物 1280×720",
        ),
        VideoModel(
            key="jimeng-video-wan30", model_req_key="dreamina_wan_30",
            name="视频生成（Wan 3.0）", aliases=("wan3", "万相3"),
            durations=(5, 10), credits_per_second=33.0,
            notes="实测 5s=165 积分（720p），产物 1280×720",
        ),
        VideoModel(
            key="jimeng-video-vidu-q3", model_req_key="dreamina_vidu_q3",
            name="视频生成（Vidu Q3）", aliases=("vidu3",),
            durations=(5, 10), credits_per_second=33.0,
            notes="实测 5s=165 积分（720p），产物 1280×720",
        ),
        VideoModel(
            key="jimeng-video-vidu-q2", model_req_key="dreamina_vidu_q2",
            name="视频生成（Vidu Q2）", aliases=("vidu2",),
            durations=(5, 10), credits_per_second=24.0,
            notes="实测 5s=120 积分（720p），产物 1280×720",
        ),
        VideoModel(
            key="jimeng-video-happyhorse", model_req_key="dreamina_happyhorse_v1_1",
            name="视频生成（HappyHorse 1.1）", aliases=("happyhorse",),
            durations=(5, 10), credits_per_second=14.0,
            notes="实测 5s=70 积分（720p），产物 1280×720；比 1.0 便宜 6 倍，优先用这个",
        ),
        VideoModel(
            key="jimeng-video-happyhorse-10", model_req_key="dreamina_happyhorse_v1_0",
            name="视频生成（HappyHorse 1.0）",
            durations=(5, 10), credits_per_second=83.0,
            notes="实测 5s=**415** 积分（720p），全库最贵，慎用",
        ),
        VideoModel(
            key="jimeng-video-happywan", model_req_key="dreamina_happywan",
            name="视频生成（HappyWan）", aliases=("happywan", "通义万相"),
            durations=(5, 10),
            notes="Tongyi Lab；实测 480P/4s=20 积分（产物 854×480、4.05s）；"
                  "720P/1080P 单价未测。config：50 图/10 视频/10 音频参考、4–45s",
        ),
        VideoModel(
            key="jimeng-video-happywan-prime", model_req_key="dreamina_happywan_prime",
            name="视频生成（HappyWan Prime）", aliases=("happywan-prime",),
            durations=(5, 10), experimental=True,
            notes="Tongyi Lab；与 HappyWan 同参（50/10/10，总 70），尚未提交验证、单价未知",
        ),
        VideoModel(
            key="jimeng-video-25-draft", model_req_key="dreamina_seedance_45_pro_draft",
            name="视频生成（Seedance 2.5 样片模式）", aliases=("视频2.5样片",),
            durations=(5, 10), experimental=True,
            notes="实测提交失败：ret=1000 invalid parameter（2026-11-25）。样片/草稿通道的草稿结构与正式模型不同，暂不开放；保留定义便于后续补结构",
        ),
        VideoModel(
            key="jimeng-video-20-vip", model_req_key="dreamina_seedance_40_pro_vision",
            name="视频生成（Seedance 2.0 VIP）",
            durations=(5, 10), credits_per_second=14.0,
            notes="实测 5s=70 积分（720p），产物 1280×720；VIP 通道可用",
        ),
        VideoModel(
            key="jimeng-video-20-fast-vip", model_req_key="dreamina_seedance_40_vision",
            name="视频生成（Seedance 2.0 Fast VIP）",
            durations=(5, 10), credits_per_second=6.0,
            notes="实测 5s=30 积分（720p），产物 1280×720",
        ),
        VideoModel(
            key="jimeng-video-10", model_req_key="dreamina_ic_generate_video_model_vgfm_3.0_pro",
            name="视频生成（Seedance 1.0）", aliases=("视频1.0",),
            durations=(5, 10), credits_per_second=10.0,
            notes="实测 5s=50 积分，产物 1920×1088（比请求的 720p 更高）",
        ),
        VideoModel(
            key="jimeng-video-10-fast", model_req_key="dreamina_ic_generate_video_model_vgfm_3.0_fast",
            name="视频生成（Seedance 1.0 Fast）",
            durations=(5, 10), credits_per_second=2.0,
            notes="实测 5s=10 积分，产物 1248×704；全库最便宜",
        ),
)

#: 能力表覆盖到模型上。放在构造之后做，而不是逐个写进 `VideoModel(...)`：
#: 上限/分辨率是**上游配置**，改一次抓取只动 `MODEL_CAPS`，不碰 18 个条目。
MODELS: dict[str, VideoModel] = {}
for _m in _RAW_MODELS:
    _caps = MODEL_CAPS.get(_m.model_req_key) or {}
    MODELS[_m.key] = replace(
        _m,
        resolutions=tuple(_caps.get("resolutions") or _m.resolutions),
        ref_images=int(_caps.get("ref_images") or 0),
        ref_videos=int(_caps.get("ref_videos") or 0),
        ref_audios=int(_caps.get("ref_audios") or 0),
        ref_total=int(_caps.get("ref_total") or 0),
        max_duration_s=int(_caps.get("max_duration_s") or _m.max_duration_s),
        supports_end_frame=bool(_caps.get(
            "supports_end_frame", _m.supports_end_frame)),
    )

ALIASES: dict[str, str] = {}
for _m in MODELS.values():
    for _a in (_m.key, _m.name, *_m.aliases):
        ALIASES.setdefault(_a, _m.key)


def normalize_model(name: str) -> str:
    raw = (name or "").strip()
    if raw in ALIASES:
        return ALIASES[raw]
    low = raw.lower()
    for alias, key in ALIASES.items():
        if alias.lower() == low:
            return key
    return ""


def get(name: str) -> VideoModel | None:
    return MODELS.get(normalize_model(name))


def is_video(name: str) -> bool:
    return bool(normalize_model(name))


def public_models(include_experimental: bool = False) -> list[dict]:
    """对外清单：只给能路由的字段，**不含 model_req_key**。

    `experimental` 的默认不下发 —— 与 `postedit.public_models` 同一原则：
    **清单里出现，就必须真能提交**。它们只确认了上游有配置，没逐个验证。
    """
    return [{
        "id": m.key, "name": m.name, "kind": "video",
        "durations": list(m.durations), "resolutions": list(m.resolutions),
        "max_duration": m.max_duration_s, "ratios": list(ASPECT_RATIOS),
        # `text` 只需 prompt；`text+image` 还可传 1~2 张图（首帧 / 首帧+尾帧）
        "input": "text+image",
        # 首/尾帧固定最多 2 张；参考图是**另一条通道**（`reference` 字段）
        "max_images": 2,
        "reference": {"images": m.ref_images, "videos": m.ref_videos,
                      "audios": m.ref_audios, "total": m.ref_total},
        # 实测单价；0 表示没测过（不编数字）
        "credits_per_second": m.credits_per_second or None,
    } for m in MODELS.values()
      if include_experimental or not m.experimental]


def panel_models() -> list[dict]:
    """面板用：含 `model_req_key`（运维要靠它对上游日志）。"""
    return [{
        "id": m.key, "name": m.name, "model_req_key": m.model_req_key,
        "durations": list(m.durations), "resolutions": list(m.resolutions),
        "max_duration": m.max_duration_s,
        "aliases": list(m.aliases), "notes": m.notes,
        "ref_images": m.ref_images, "ref_videos": m.ref_videos,
        "ref_audios": m.ref_audios, "ref_total": m.ref_total,
        "credits_per_second": m.credits_per_second or None,
    } for m in MODELS.values()]


def frame_node(uri: str, width: int = 0, height: int = 0,
               fmt: str = "") -> dict:
    """首/尾帧。前端构造是**扁平**的 `{width,height,image_uri,format}`，
    不是图片侧那种完整 image node —— 别套错。"""
    node: dict = {"image_uri": uri, "width": int(width or 0),
                  "height": int(height or 0)}
    if fmt:
        node["format"] = fmt
    return node


#: 统一编辑（全能参考）的最小客户端版本：`FeaturesMinVersion.VideoUnifiedEdit`
#: （`lib-agreement-1` 里是 `3.3.9`）。低于它的草稿，老客户端打开会丢参考素材。
MIN_VERSION_UNIFIED_EDIT = "3.3.9"
#: 根草稿的 feature 标记；与 `MinFeatures.AIGC_Video_UnifiedEdit` 同字面量
MIN_FEATURE_UNIFIED_EDIT = "AIGC_Video_UnifiedEdit"


def reference_node(uri: str, width: int = 0, height: int = 0,
                   name: str = "") -> dict:
    """全能参考里的单张图 —— **完整 image node**（`DAImageResource`）。

    注意与 `frame_node` 的区别：参考图是 `unified_edit_input.material_list[].
    image_info`，走 `DAImageResource` 的 8 个序列化字段；首帧是扁平对象。
    两种形态混用不会报错，只会静默无效。
    """
    return {
        "type": "image", "id": uid(), "source_from": "upload", "platform_type": 1,
        "name": name, "image_uri": uri,
        "width": int(width or 0), "height": int(height or 0),
        "format": "", "uri": uri,
    }


def build_unified_edit_input(prompt: str, references: list[dict]) -> dict:
    """`video_gen_inputs[0].unified_edit_input`（全能参考）。

    结构来自 `DAUnifiedEditInput` 的 `serializable()`：

    ```
    material_list[]  DAUnifiedEditMaterial{material_type, image_info}
    meta_list[]      DAUnifiedEditMeta{meta_type, text, material_ref}
    ```

    实测对齐的是网页端 `omni_reference` 提交路径：**素材在 material_list，
    prompt 只放一条 text meta**（`meta_list=[{metaType:"text",text}]`）。不要
    自己造 `material_ref` 排列 —— 那套是编辑器里的 `@图N` chip，语义未取证。
    """
    materials = [{
        "type": "", "id": uid(), "material_type": "image", "image_info": ref,
    } for ref in references]
    return {
        "type": "", "id": uid(),
        "material_list": materials,
        # 至少一条 text meta 是硬要求；没有它上游按参数错误处理
        "meta_list": [{"type": "", "id": uid(), "meta_type": "text",
                       "text": prompt}],
    }


def _gen_input(*, prompt: str, duration_ms: int, resolution: str,
               first_frame: dict | None = None,
               end_frame: dict | None = None,
               references: list[dict] | None = None) -> dict:
    node = {
        "type": "", "id": uid(),
        # 全能参考的文本走 `unified_edit_input.meta_list`；网页端此时把
        # `prompt` 留空（抓到的 omni_reference 提交体就是 `prompt: ""`），
        # 两处都塞会让上游按哪一份为准变得不可预期。
        "prompt": "" if references else prompt,
        "video_mode": VIDEO_MODE,
        "fps": 24,
        "duration_ms": int(duration_ms),
        "resolution": resolution,
    }
    if first_frame:
        node["first_frame_image"] = first_frame
    if end_frame:
        node["end_frame_image"] = end_frame
    if references:
        node["unified_edit_input"] = build_unified_edit_input(prompt, references)
    return node


def build_draft(model: VideoModel, *, prompt: str, duration_ms: int,
                resolution: str, aspect_ratio: str,
                first_frame: dict | None = None,
                end_frame: dict | None = None,
                references: list[dict] | None = None) -> str:
    """构造 `draft_content`。字段名照抄前端 `serializable()`。

    ⚠️ 首/尾帧与全能参考是**两种任务**，上游对混用的行为未定义（网页端
    是互斥的表单模式）。这里直接拒，避免"两张图同时当首帧和参考图"。
    """
    if references and (first_frame or end_frame):
        raise ValueError("首/尾帧与全能参考互斥，不能同时提交")
    min_version = MIN_VERSION_UNIFIED_EDIT if references else "3.0.2"
    min_features = [MIN_FEATURE_UNIFIED_EDIT] if references else []
    comp_id = uid()
    draft = {
        "type": "draft", "id": uid(), "min_version": min_version,
        "min_features": min_features, "is_from_tsn": True, "version": "3.3.40",
        "main_component_id": comp_id,
        "component_list": [{
            "type": "video_base_component", "id": comp_id,
            "min_version": min_version, "aigc_mode": "workbench",
            "generate_type": GENERATE_TYPE,
            "process_type": PROCESS_TYPE,
            "abilities": {
                "type": "", "id": uid(),
                "gen_video": {
                    "type": "", "id": uid(),
                    "text_to_video_params": {
                        "type": "", "id": uid(),
                        "video_gen_inputs": [_gen_input(
                            prompt=prompt, duration_ms=duration_ms,
                            resolution=resolution,
                            first_frame=first_frame, end_frame=end_frame,
                            references=references)],
                        "video_aspect_ratio": aspect_ratio,
                        "model_req_key": model.model_req_key,
                        "priority": 0,
                    },
                },
            },
        }],
    }
    return json.dumps(draft, ensure_ascii=False, separators=(",", ":"))


def build_submit_body(model: VideoModel, *, submit_id: str, prompt: str,
                      duration_ms: int, resolution: str,
                      aspect_ratio: str, aid: str = "",
                      first_frame: dict | None = None,
                      end_frame: dict | None = None,
                      references: list[dict] | None = None) -> dict:
    """提交体。`extend.root_model` = model_req_key（视频侧就是这么推的）。"""
    return {
        "extend": {"root_model": model.model_req_key, "workspace_id": 0},
        "submit_id": submit_id,
        "metrics_extra": json.dumps(
            {"promptSource": "custom", "generateCount": 1}),
        "draft_content": build_draft(
            model, prompt=prompt, duration_ms=duration_ms,
            resolution=resolution, aspect_ratio=aspect_ratio,
            first_frame=first_frame, end_frame=end_frame,
            references=references),
        "http_common_info": {"aid": aid or ""},
    }
