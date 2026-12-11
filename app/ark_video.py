#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""方舟视频协议出口：`POST/GET /contents/generations/tasks`。

本模块只做**协议转换**，不碰上游：

* 请求：方舟 canonical（`model` + `content[]` + `resolution/ratio/duration`）
  → 内部的 `service.create_task(mode=video)`；
* 响应：内部任务行 → 方舟任务对象（六态 / `content.video_url` / `error`）。

为什么不是把字段塞进 `/v1/images/generations`：方舟的 `content[].role` 是
**语义位置**（首帧 / 尾帧 / 参考图），与图片端的 `image[]` 不是一个维度。
把 role 折进数组下标，就会出现「首尾帧变成参考图」那类静默事故。

部署取舍（与 canonical 的差异，全部**显式 400**，不静默）：

* 只支持 `text` + `image_url`；`video_url` / `audio_url` / `draft_task` 未接；
* `text` 至少一项非空 —— 网页上游的草稿要求 prompt；
* `generate_audio` / `callback_url` / `frames` / `return_last_frame` 等
  暂不支持，传了就是 400（`warnings[]` 列出全部未支持项）；
* `watermark` 只做类型校验、不改上游：上游草稿没有这个入参，产物本身
  不带水印，所以 `false` 天然满足；传 `true` 也接受，但不会额外加水印；
* 输出固定 mp4，`output_format=mov` 不接受。
"""
from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import repo, security, service
from .upstream import video
from .upstream.errors import JimengParamError

router = APIRouter()

#: 方舟错误信封：`{error:{code,message,type,param?,warnings?}}`
#: `code` 是客户端分支依据；`type` 只做粗分类。
class ArkError(Exception):
    def __init__(self, status: int, code: str, type_: str, message: str,
                 *, param: str | None = None,
                 warnings: list[str] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.type = type_
        self.message = message
        self.param = param
        self.warnings = warnings or []

    def body(self) -> dict:
        err: dict[str, Any] = {
            "code": self.code, "message": self.message, "type": self.type,
        }
        if self.param:
            err["param"] = self.param
        if self.warnings:
            err["warnings"] = self.warnings
        return {"error": err}


def _bad(message: str, *, param: str | None = None,
         warnings: list[str] | None = None) -> ArkError:
    return ArkError(400, "InvalidParameter", "BadRequest", message,
                    param=param, warnings=warnings)


def _unsupported(fields: list[str], *, param: str | None = None,
                 message: str = "") -> ArkError:
    names = ", ".join(fields)
    return ArkError(
        400, "InvalidParameter.UnsupportedParameter", "BadRequest",
        message or f"本部署暂不支持这些参数：{names}",
        param=param or (fields[0] if fields else None), warnings=fields)


def _auth(request: Request) -> dict:
    """复用网关 Key 鉴权，但把 401/403 翻成方舟错误码。"""
    try:
        return security.require_key(request)
    except StarletteHTTPException as exc:
        code, type_ = {
            401: ("AuthenticationError", "Unauthorized"),
            402: ("AccountOverdueError", "Forbidden"),
            403: ("AccessDenied", "Forbidden"),
        }.get(exc.status_code, ("InvalidParameter", "BadRequest"))
        raise ArkError(exc.status_code, code, type_, str(exc.detail)) from exc


#: 明确支持的字段。其余键一律 400 —— 方舟允许 vendor extras 透传，
#: 但本部署透传不了（网页草稿没有对应字段），静默丢等于假能力。
_ALLOWED = {
    "model", "content", "resolution", "ratio", "duration", "seed",
    "safety_identifier", "priority", "output_format", "service_tier",
    "watermark", "omni_reference_task_type",
}

_ROLES = ("first_frame", "last_frame", "reference_image")


def _check_flags(body: dict) -> None:
    """取值必须与部署能力一致；不一致就 400，不悄悄改。"""
    checks = (
        ("seed", -1, "seed 只支持 -1（随机）；固定种子本部署未实现"),
        ("priority", 0, "priority 只支持 0；插队本部署未实现"),
        ("service_tier", "default", "service_tier 只支持 default；flex 未实现"),
        ("output_format", "mp4", "output_format 只支持 mp4；mov 未实现"),
        ("omni_reference_task_type", "auto",
         "omni_reference_task_type 只支持 auto；reference/edit/extend 未实现"),
    )
    for key, expected, message in checks:
        if key in body and body[key] != expected:
            raise _unsupported([key], param=key, message=message)

    # `watermark` 不做取值约束（上游无对应入参，产物本身不带水印），
    # 但类型必须对：`"false"` / `0` 这类字符串/数字按布尔用会静默误判。
    wm = body.get("watermark")
    if wm is not None and not isinstance(wm, bool):
        raise _bad("watermark 必须是布尔值", param="watermark")

    sid = body.get("safety_identifier")
    if sid is not None:
        if not isinstance(sid, str) or len(sid) > 64:
            raise _bad("safety_identifier 必须是 ≤64 字符的字符串",
                       param="safety_identifier")


#: 方舟的**参数双载体**：prompt 末尾的 `--rs 720p` 与结构化字段等价（官方
#: 两套写法同义）。别名表即官方后缀表；`--camerafixed` 与 `--cf` 同理。
_SUFFIX_FIELDS = {
    "--rs": "resolution", "--resolution": "resolution",
    "--rt": "ratio", "--ratio": "ratio",
    "--dur": "duration", "--duration": "duration",
    "--seed": "seed",
    "--cf": "camera_fixed", "--camerafixed": "camera_fixed",
    "--wm": "watermark", "--watermark": "watermark",
}

_TRUE = ("true", "1", "yes")
_FALSE = ("false", "0", "no")


def _coerce_suffix(field: str, raw: str) -> tuple[Any, bool]:
    """后缀值 → Python 值。解析不了就返回 `ok=False`（当作正文，不当参数）。"""
    if field in ("duration", "seed"):
        try:
            return int(raw), True
        except ValueError:
            return None, False
    if field in ("watermark", "camera_fixed"):
        low = raw.lower()
        if low in _TRUE:
            return True, True
        if low in _FALSE:
            return False, True
        return None, False
    return raw, True


def _strip_suffix(text: str) -> tuple[str, dict, list[str]]:
    """剥离 prompt 末尾的 `--key value` 组，返回 `(正文, 参数, 被丢弃的键)`。

    四条判定照 skill §2.1：

    1. 只扫 `text`（合并后）末尾，不碰图片 URL；
    2. 从尾部逐组回退，**遇到第一组不匹配就停** —— 正文里的破折号不当参数；
    3. 同一键出现两次时以最靠右（最靠近结尾）的为准，多出来的记丢弃；
    4. 无法识别的 `--xxx` **不吞**：整个解析停下，原样留在正文里。
    """
    params: dict[str, Any] = {}
    dropped: list[str] = []
    rest = text.rstrip()
    while True:
        m = re.search(r"(?:^|\s)(--[A-Za-z]+)\s+(\S+)$", rest)
        if not m:
            break
        field = _SUFFIX_FIELDS.get(m.group(1).lower())
        if field is None:                       # 判定 4：不是参数，留着
            break
        value, ok = _coerce_suffix(field, m.group(2))
        if not ok:                              # 值写错 → 同样不当参数
            break
        if field in params:
            dropped.append(field)               # 判定 3：更靠右的优先
        else:
            params[field] = value
        rest = rest[:m.start()].rstrip()
    # 同一键写了三次只记一次，`dropped_suffix` 里出现重复项像是 bug
    return rest, params, list(dict.fromkeys(dropped))


def _parse_content(content: Any) -> tuple[str, list[tuple[str, str]]]:
    """返回 `(text, [(image_url, role)])`；空 text 项按契约删除。"""
    if not isinstance(content, list) or not content:
        raise _bad("content 必须是非空数组", param="content")

    texts: list[str] = []
    images: list[tuple[str, str]] = []
    for i, item in enumerate(content):
        if not isinstance(item, dict):
            raise _bad(f"content[{i}] 必须是对象", param=f"content[{i}]")
        kind = item.get("type")
        if kind == "text":
            text = item.get("text")
            if text is None:
                continue
            if not isinstance(text, str):
                raise _bad(f"content[{i}].text 必须是字符串",
                           param=f"content[{i}].text")
            if text.strip():
                texts.append(text)
        elif kind == "image_url":
            payload = item.get("image_url")
            url = payload.get("url") if isinstance(payload, dict) else None
            if not isinstance(url, str) or not url.strip():
                raise _bad(f"content[{i}].image_url.url 不能为空",
                           param=f"content[{i}].image_url.url")
            url = url.strip()
            # 上游只认公网 URL / data URI / 内部 tos；asset:// 不是 URL，
            # 放进下载器只会把任务拖到运行期才失败（多一次计费风险）。
            if not (url.startswith(("http://", "https://", "data:image/"))
                    or url.startswith("tos-")):
                raise ArkError(
                    400, "InvalidImageURL.InvalidFormat", "BadRequest",
                    "image_url 只支持 http(s) / data:image/ / tos- 引用",
                    param=f"content[{i}].image_url.url")
            role = item.get("role") or ""
            if role not in ("", *_ROLES):
                raise _bad(f"content[{i}].role 非法：{role!r}",
                           param=f"content[{i}].role")
            images.append((url.strip(), role))
        elif kind in ("video_url", "audio_url", "draft_task"):
            raise _unsupported(
                [f"content[].type={kind}"], param=f"content[{i}].type",
                message="本部署暂不支持视频/音频/样片参考（只收 text + image_url）")
        else:
            raise _bad(f"content[{i}].type 未知：{kind!r}",
                       param=f"content[{i}].type")

    text = "\n".join(texts).strip()
    if not text:
        raise _bad("本部署要求 content 至少包含一项非空 text", param="content")
    return text, images


def _split_images(images: list[tuple[str, str]], vm: video.VideoModel
                  ) -> tuple[list[str], list[str]]:
    """图片 → (首/尾帧, 参考图)。三类场景互斥，混用即 400。"""
    roles = [role for _, role in images]
    if any(role == "reference_image" for role in roles):
        if any(role != "reference_image" for role in roles):
            raise _bad("reference_image 不能与 first_frame/last_frame 混用",
                       param="content[].role")
        if vm.ref_images <= 0:
            raise _bad(f"{vm.name} 不支持参考图", param="content[].role")
        if len(images) > vm.ref_images:
            raise _bad(f"{vm.name} 最多 {vm.ref_images} 张参考图"
                       f"（传了 {len(images)} 张）", param="content")
        return [], [url for url, _ in images]

    if not images:
        return [], []
    if len(images) == 1 and roles[0] in ("", "first_frame"):
        return [images[0][0]], []
    if len(images) == 2 and set(roles) == {"first_frame", "last_frame"}:
        if not vm.supports_end_frame:
            raise _bad(f"{vm.name} 不支持尾帧（last_frame）",
                       param="content[].role")
        first = [url for url, role in images if role == "first_frame"]
        last = [url for url, role in images if role == "last_frame"]
        return first + last, []
    raise _bad(
        "图片组合无法判定场景：单图用 first_frame（或省略 role），"
        "首尾帧必须显式 first_frame + last_frame，参考图全部用 reference_image",
        param="content[].role")


def _resolve_model(name: Any) -> tuple[str, video.VideoModel]:
    if not isinstance(name, str) or not name.strip():
        raise _bad("model 不能为空", param="model")
    raw = name.strip()
    model = service.resolve_redirect(raw)
    vm = video.get(model)
    if vm is None:
        raise ArkError(404, "InvalidEndpointOrModel.NotFound", "NotFound",
                       f"未知视频模型：{raw}", param="model")
    return raw, vm


def build_create_kwargs(body: Any, *, api_key_id: int | None) -> dict:
    """纯函数：canonical body → `service.create_task` 的关键字参数。"""
    if not isinstance(body, dict):
        raise _bad("请求体必须是 JSON 对象")

    # 判定顺序照 skill §2.1：content → model → 场景互斥 → 取值域。
    # 顺序决定 `param` 指向谁；反过来会把"内容为空"报成"字段不支持"。
    text, images = _parse_content(body.get("content"))
    raw_model, vm = _resolve_model(body.get("model"))
    frames, refs = _split_images(images, vm)

    # 双载体归一（skill §2.1）：`--rs 720p` 这类后缀等价于结构化字段。
    # 冲突时**结构化字段优先**，后缀那份记进 extras —— 否则「设了 5 秒
    # 得到 4 秒」这种事在日志里查不出来。
    text, suffixes, dropped = _strip_suffix(text)
    if not text:
        raise _bad("content 的文本只有参数后缀，剥离后为空", param="content")
    effective = dict(body)
    for key, value in suffixes.items():
        if key in body:
            dropped.append(key)
        else:
            effective[key] = value

    # 结构性错误报完之后，再谈"这个部署不支持哪些可选字段"
    unknown = [k for k in effective if k not in _ALLOWED]
    if unknown:
        raise _unsupported(unknown)
    _check_flags(effective)

    duration = effective.get("duration", vm.durations[0] if vm.durations else 5)
    if isinstance(duration, bool) or not isinstance(duration, int):
        raise _bad("duration 必须是整数秒", param="duration")
    if duration == -1:
        raise _unsupported(["duration=-1"], param="duration",
                           message="duration=-1（模型自选）本部署未实现")
    if duration < video.DURATION_MIN_MS // 1000 or duration > vm.max_duration_s:
        raise _bad(
            f"{vm.name} 的 duration 取值 {video.DURATION_MIN_MS // 1000}"
            f"–{vm.max_duration_s} 秒（传了 {duration}）", param="duration")

    resolution = effective.get("resolution")
    if resolution is None:
        resolution = "720p" if "720p" in vm.resolutions else vm.resolutions[-1]
    if not isinstance(resolution, str):
        raise _bad("resolution 必须是字符串", param="resolution")
    resolution = resolution.strip().lower()
    if resolution not in vm.resolutions:
        raise _bad(f"{vm.name} 不支持 {resolution}，可选 {list(vm.resolutions)}",
                   param="resolution")

    ratio = effective.get("ratio", "16:9")
    if not isinstance(ratio, str):
        raise _bad("ratio 必须是字符串", param="ratio")
    ratio = ratio.strip()
    if ratio == "adaptive":
        raise _unsupported(["ratio=adaptive"], param="ratio",
                           message="ratio=adaptive 本部署未实现，请显式给比例")
    if ratio not in video.ASPECT_RATIOS:
        raise _bad(f"ratio 不支持 {ratio}，可选 {list(video.ASPECT_RATIOS)}",
                   param="ratio")

    extras = {
        "requested_model": raw_model, "channel": "ark",
        "ark": {"image_roles": [role for _, role in images],
                "dropped_suffix": dropped},
    }
    sid = effective.get("safety_identifier")
    if sid:
        extras["safety_identifier"] = sid

    return {
        "api_key_id": api_key_id, "model": vm.key, "prompt": text,
        "size": "", "count": 1, "resolution": resolution,
        "duration": duration, "ratio": ratio,
        "images": frames, "reference": refs, "extras": extras,
    }


#: 内部 status → 方舟六态。`submitting` 还没被上游消费，仍是 queued。
def _status(task: dict) -> str:
    status = task.get("status") or "queued"
    if status == "failed" and (task.get("error_kind") or "") == "timeout":
        return "expired"
    return {
        "queued": "queued", "submitting": "queued", "running": "running",
        "succeeded": "succeeded", "failed": "failed",
    }.get(status, "running")


def _task_error(task: dict) -> dict:
    kind = task.get("error_kind") or ""
    message = task.get("error") or "视频生成失败"
    mapping = {
        "content": ("OutputVideoSensitiveContentDetected.PolicyViolation",
                    "BadRequest"),
        "param": ("InvalidParameter", "BadRequest"),
        "quota": ("AccountOverdueError", "Forbidden"),
        "auth": ("AuthenticationError", "Unauthorized"),
        "rate": ("RateLimitExceeded", "TooManyRequests"),
    }
    code, type_ = mapping.get(kind, ("InternalServiceError",
                                     "InternalServerError"))
    err: dict[str, Any] = {"code": code, "message": message, "type": type_}
    if kind not in mapping:
        # 方舟没有对应码：保留上游归因，但只放在非稳定的 upstream 里
        err["upstream"] = {"vendor": "jimeng", "code": kind, "message": message}
    return err


def task_object(task: dict) -> dict:
    """内部任务行 → 方舟任务对象（查询 / 回调同一份）。"""
    ex = task.get("extras") or {}
    vx = ex.get("video") or {}
    status = _status(task)
    obj: dict[str, Any] = {
        "id": task["id"],
        "model": ex.get("requested_model") or task.get("model") or "",
        "status": status,
        "created_at": int(task.get("created_at") or 0),
        "updated_at": int(task.get("updated_at") or 0),
    }
    if ex.get("safety_identifier"):
        obj["safety_identifier"] = ex["safety_identifier"]

    if status == "succeeded":
        items = task.get("images") or []
        item = next((i for i in items if i.get("type") == "video"),
                    items[0] if items else {})
        url = item.get("url") if isinstance(item, dict) else ""
        if not url:
            # 上游报成功但没产物：宁可标失败，也不给一个空 content 的 success
            obj["status"] = "failed"
            obj["error"] = {
                "code": "InternalServiceError",
                "message": "上游返回成功但没有视频产物",
                "type": "InternalServerError",
            }
        else:
            content = {"video_url": url}
            if item.get("last_frame_url"):
                content["last_frame_url"] = item["last_frame_url"]
            obj["content"] = content
            obj["duration"] = int(item.get("duration") or vx.get("duration_s")
                                  or 5)
            obj["resolution"] = task.get("resolution") or ""
            obj["ratio"] = vx.get("aspect_ratio") or ""
            obj["framespersecond"] = int(item.get("fps") or 24)
            # skill §2.3：终态参数回显要齐。下面四个是本部署的**确定常量**
            # （不是从上游读的）：输出只有 mp4、只有 default 档、不插队、
            # 种子只有 -1（随机）。`generate_audio` 故意不回 —— 音轨由
            # 上游决定，网关既没开也没关，回 true/false 都是编的。
            obj["output_format"] = "mp4"
            obj["service_tier"] = "default"
            obj["priority"] = 0
            obj["seed"] = -1
            obj["draft"] = False
            charged = task.get("charged_credits")
            if charged is not None:
                # 方舟的 usage 是 token；本部署只能给出真实积分，
                # 不编 token（编了会让客户端按假 token 算成本）。
                obj["usage"] = {"credits": int(charged)}
    elif status == "failed":
        obj["error"] = _task_error(task)
    return obj


def _fetch_owned(task_id: str, key: dict) -> dict:
    task = repo.get_task(task_id)
    if not task or task.get("mode") != "video":
        raise ArkError(404, "NotFound", "NotFound", "任务不存在")
    if task.get("api_key_id") != key["id"] and not key.get("is_admin"):
        # 凭证绑定：不属于你的任务一律 404，不泄露"存在但无权"
        raise ArkError(404, "NotFound", "NotFound", "任务不存在")
    return task


@router.post("/v1/contents/generations/tasks")
@router.post("/api/v3/contents/generations/tasks", include_in_schema=False)
async def create_generation_task(request: Request) -> JSONResponse:
    key = _auth(request)
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError) as exc:
        raise _bad("请求体不是合法 JSON") from exc

    kwargs = build_create_kwargs(body, api_key_id=key["id"])
    try:
        task = service.create_task(**kwargs)
    except JimengParamError as exc:
        raise _bad(str(exc)) from exc

    # 方舟创建响应只有 id，HTTP 200；不是 201/202，也不含 status
    return JSONResponse(status_code=200, content={"id": task["id"]})


@router.get("/v1/contents/generations/tasks/{task_id}")
@router.get("/api/v3/contents/generations/tasks/{task_id}",
            include_in_schema=False)
def get_generation_task(task_id: str, request: Request) -> JSONResponse:
    key = _auth(request)
    task = _fetch_owned(task_id, key)
    return JSONResponse(status_code=200, content=task_object(task))
