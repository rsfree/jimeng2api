#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面板「语音合成」页签：音色枚举、接口契约与在线试听。

为什么单独一个模块：`panel_api.py` 已经承担账号池 / 密钥 / 模型重定向，
再塞进一套 TTS 文档会让两边都难读。这里只做三件事：

* `GET  /panel/api/tts`          能力矩阵 + 音色清单 + 字段/错误码说明
* `POST /panel/api/tts/preview`  用池子里的账号真实合成一段（返回音频字节）
* `POST /panel/api/tts/reload`   热重载 `data/voices.json`，不必重启进程

**说明表由后端常量生成，不写死在前端。** `tts.FORMATS` / `SPEED_MIN` /
`SAMPLE_RATES` / `MAX_CHARS` 改一处，面板文档跟着变 —— 前端只负责排版。
否则最常见的腐坏方式就是「代码支持 6 档采样率，面板还印着 3 档」。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from . import audio_api, repo, service
from .security import require_admin
from .upstream import tts
from .upstream.errors import JimengError

router = APIRouter(prefix="/panel/api", dependencies=[Depends(require_admin)])


# --------------------------------------------------------------- 说明数据
def field_docs() -> list[dict]:
    """请求字段表。取值一律从适配器常量拼出，不在这里重复数字。"""
    caps = tts.capabilities()
    return [
        {"name": "model", "type": "string", "required": True,
         "values": " / ".join(caps["models"]), "default": "—",
         "note": "全部别名映射到同一个上游合成模型；未知值 400"},
        {"name": "input", "type": "string", "required": True,
         "values": f"≤ {caps['max_chars']} 字", "default": "—",
         "note": "不得为空 / 纯空白 / 纯标点；超长返回 400，需调用方切段"},
        {"name": "voice", "type": "string", "required": False,
         "values": f"音色名 / 数字 ID（{len(tts.VOICES)} 条）",
         "default": caps["default_voice"],
         "note": "支持中文音色名、别名 huopo / lively-female、上游 10–20 位数字 ID"},
        {"name": "response_format", "type": "string", "required": False,
         "values": " / ".join(caps["formats"]),
         "default": caps["default_format"],
         "note": "返回真实编码的字节；pcm 是裸流（无容器），浏览器不能直接播放"},
        {"name": "speed", "type": "number", "required": False,
         "values": f"{caps['speed']['min']} – {caps['speed']['max']}（倍率）",
         "default": caps["speed"]["default"],
         "note": "上游是百分比，本网关换算；越界 400，不钳位"},
        {"name": "sample_rate", "type": "int", "required": False,
         "values": " / ".join(str(x) for x in caps["sample_rates"]),
         "default": tts.DEFAULT_SAMPLE_RATE,
         "note": "逐档 WAV 头验证过；不在表内 400"},
        {"name": "instructions", "type": "string", "required": False,
         "values": "必须为空", "default": "—",
         "note": "本部署不支持风格指令，传非空即 400"},
        {"name": "stream_format", "type": "string", "required": False,
         "values": "audio", "default": "audio",
         "note": "只接受 audio；sse 等值 400"},
        {"name": "其他任意字段", "type": "—", "required": False,
         "values": "—", "default": "—",
         "note": "一律 400，error.param 指向该字段名（不静默吞掉）"},
    ]


#: 响应格式 → 媒体类型。直接来自 `tts.FORMATS`，不另抄一份。
def response_docs() -> list[dict]:
    return [{"format": k, "content_type": v[1],
             "note": "pcm 为裸 PCM，无容器" if k == "pcm" else "可直接落盘 / 播放"}
            for k, v in tts.FORMATS.items()]


#: 错误码表（与 `audio_api._error` 的映射一致）。
ERROR_DOCS: tuple[tuple, ...] = (
    (400, "invalid_request_error", "字段缺失 / 越界 / 未知字段 / 畸形 JSON", "出错字段名"),
    (401, "authentication_error", "缺失或无效 Key（code=invalid_api_key）", "null"),
    (413, "invalid_request_error", "请求体 > 1 MiB（code=request_too_large）", "null"),
    (429, "rate_limit_error", "上游限流（code=rate_limit_exceeded，带 Retry-After）", "null"),
    (502, "api_error", "上游失败，或账号池没有可用账号", "null"),
    (504, "api_error", "上游超时，结果未知，不要盲目重试", "null"),
)

#: 已知限制。每条都对应实测结论，不写「暂不支持」这种没有边界的话。
LIMITS: tuple[tuple[str, str], ...] = (
    ("pitch（音高）", "固定 0，不可调 —— 上游只接受 0"),
    ("instructions（风格指令）", "不支持，传非空值即 400"),
    ("流式（SSE / chunked）", "不支持，一次性返回完整音频"),
    ("ogg / aac / flac / opus", "上游直接拒收，本部署不承诺"),
    ("单次文本", f"≤ {tts.MAX_CHARS} 字；上游 1500 附近不稳定，故收窄"),
    ("声道 / 采样率", "采样率按 sample_rate 逐档生效；接口不提供声道参数"),
)

#: 相关端点（面板可见，便于调用方自检）。
RELATED: tuple[dict, ...] = (
    {"method": "GET", "path": "/v1/audio/capabilities", "auth": "免鉴权",
     "note": "本部署取值面（模型 / 音色 / 编码 / 采样率 / speed 区间）"},
    {"method": "GET", "path": "/v1/audio/voices", "auth": "免鉴权",
     "note": "音色清单 + 元数据，支持 gender/age/accent/category/style/q 筛选"},
)


def _source_info() -> dict:
    """音色文件的位置与修改时间 —— 排查「改了文件没生效」的第一手信息。"""
    def stat(path) -> tuple[str, int | None]:
        try:
            return str(path), int(path.stat().st_mtime)
        except OSError:
            return str(path), None

    voice_path, voice_mtime = stat(tts.VOICES_FILE)
    meta_path, meta_mtime = stat(tts.VOICE_META_FILE)
    return {
        "voice_file": voice_path, "voice_file_mtime": voice_mtime,
        "meta_file": meta_path, "meta_file_mtime": meta_mtime,
        "meta_count": len(tts.load_voice_meta()),
        "unique_ids": len(set(tts.VOICES.values())),
    }


# ------------------------------------------------------------------ 端点
@router.get("/tts")
def tts_overview() -> dict:
    """一次拿够：能力矩阵、音色清单、筛选维度、字段与错误码说明。"""
    caps = tts.capabilities()
    acc = repo.account_stats()
    return {
        "endpoint": {
            "method": "POST", "path": "/v1/audio/speech",
            "auth": "Authorization: Bearer <key>",
            "request": "application/json",
            "response": "二进制音频字节（Content-Type 与真实编码一致）",
            "sync": True,
        },
        "capabilities": caps | {"voice_count": len(tts.VOICES)},
        "voices": tts.list_voices(),
        "facets": tts.voice_facets(),
        "sources": _source_info(),
        "fields": field_docs(),
        "responses": response_docs(),
        "errors": [{"status": s, "type": t, "when": w, "param": p}
                   for s, t, w, p in ERROR_DOCS],
        "limits": [{"item": i, "detail": d} for i, d in LIMITS],
        "related": list(RELATED),
        "accounts": {"total": acc["total"], "ok": acc["ok"],
                     "credits": acc["credits"]},
        "billing": "free",
        "upstream_path": tts.PATH_TTS,
    }


class PreviewReq(BaseModel):
    input: str = ""
    voice: str = ""
    model: str = "seed-audio"
    response_format: str = ""
    sample_rate: int = tts.DEFAULT_SAMPLE_RATE
    speed: float = 1.0
    confirm: bool = False


@router.post("/tts/preview")
def preview(req: PreviewReq):
    """真实合成一段，直接返回音频字节。

    为什么不做 dry-run：TTS 的调试对象就是**声音本身**（音色像不像、语速顺不顺），
    没有可离线校验的中间态。所以这里只做一件事：要求显式 `confirm=true`，
    并把耗时 / 字节数 / 实际音色 ID 放进响应头，便于对照。
    """
    if not req.confirm:
        raise HTTPException(400, "试听会真实调用上游账号，请先勾选确认")

    try:
        model = tts.resolve_model(req.model)
        text = tts.check_text(req.input)
        voice_id = tts.resolve_voice(req.voice or tts.DEFAULT_VOICE)
        fmt, _media = tts.resolve_format(
            req.response_format or tts.DEFAULT_FORMAT)
        tts.speed_to_rate(req.speed)                    # 只做校验
        if int(req.sample_rate) not in tts.SAMPLE_RATES:
            raise HTTPException(
                400, f"不支持的 sample_rate，可用：{list(tts.SAMPLE_RATES)}")
    except tts.TtsParamError as exc:
        raise HTTPException(400, str(exc)) from exc

    # 与北向端点共用同一套选号逻辑；monkeypatch 在测试里替换的就是它
    account = audio_api._pick_runtime()
    if account is None:
        raise HTTPException(502, "账号池没有可用账号，无法试听")

    started = time.monotonic()
    try:
        audio = service.speech(
            account_id=int(account["id"]), model=model, text=text,
            voice_id=voice_id, fmt=fmt,
            sample_rate=int(req.sample_rate), speed=float(req.speed))
    except JimengError as exc:
        raise HTTPException(502, f"账号不可用：{exc}") from exc
    except tts.TtsUpstreamError as exc:
        status = 429 if getattr(exc, "rate", False) else (
            504 if getattr(exc, "timeout", False) else 502)
        raise HTTPException(status, str(exc)) from exc
    elapsed = int((time.monotonic() - started) * 1000)

    return Response(
        content=audio.content,
        media_type=audio.media_type,
        headers={
            "Content-Disposition": f'inline; filename="preview.{audio.extension}"',
            "Cache-Control": "no-store",
            # 调试信息走响应头：不污染音频字节，前端也不用再发一次请求
            "X-TTS-Model": model,
            "X-TTS-Voice-Id": voice_id,
            "X-TTS-Format": audio.extension,
            "X-TTS-Sample-Rate": str(int(req.sample_rate)),
            "X-TTS-Speed": f"{float(req.speed):g}",
            "X-TTS-Elapsed-Ms": str(elapsed),
            "X-TTS-Bytes": str(len(audio.content)),
            "X-TTS-Account": str(account.get("id")),
        },
    )


@router.post("/tts/reload")
def reload_voices() -> dict:
    """热重载 `data/voices.json`。返回增删明细，避免「重载了但不知道变没变」。"""
    before = set(tts.VOICES)
    after = tts.reload_voices()
    return {
        "ok": True,
        "count": len(after),
        "unique_ids": len(set(after.values())),
        "added": sorted(set(after) - before),
        "removed": sorted(before - set(after)),
        "sources": _source_info(),
    }
