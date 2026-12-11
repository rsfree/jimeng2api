#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交付前去水印：把「预览流」换成「下载档」。

为什么需要这一层（2026-12-11 实测，见 `docs/UPSTREAM-VIDEO.md` §5.4）
--------------------------------------------------------------------
`get_history_by_ids` 回的是**预览流**，`AI生成` 标识已经烧进文件：

* 视频：带水印与不带水印是**两个不同对象**（objid 不同），URL 上的
  `lr=display_watermark_aigc` 只是标签，改它没用；
* 图片：**同一个 objid**，差别只在 CDN 处理模板 —— 预览是
  `~tplv-…-aigc_resize_mark`，下载是 `~tplv-…-aigc_resize`。

干净档只能按 `item_id` 现取，且只有约 1 小时有效期。所以本模块的定位是
**交付那一刻的转换器**，不是缓存、也不是持久化。

三条纪律
--------
1. **绝不拖垮交付**：任何异常都原样返回预览档 —— 任务已经生成成功了，
   换个地址失败不该让它变成失败任务。
2. **只信字段，不猜**：视频看 `watermark_type` / `logo_type`，图片看模板名；
   拿不到干净档就显式标 `watermark=True`，不把带水印的地址冒充干净。
3. **不改变既有形状**：只替换 `url`，另补 `preview_url` 留痕；调用方
   （`deliverable_url` / 方舟信封 / 面板）无需改动。
"""
from __future__ import annotations

import base64
import json
import logging
from typing import Any

log = logging.getLogger(__name__)

PATH_LOCAL_ITEMS = "/mweb/v1/get_local_item_list"

#: 命中任一即认为「带可见标识」。宁可回退，也不把疑似带水印的地址当干净的交出去。
_WM_URL_MARKERS = (
    "aigc_resize_mark", "display_watermark", "video_gen_watermark",
    "watermark_aigc", "aigc_wm",
)

#: 下载档里 `watermark_type` 的取值：≤1 表示无可见水印（1=仅隐式标识，0=无）。
_WM_TYPE_CLEAN = (0, 1)


def is_watermarked_url(url: str) -> bool:
    """仅凭 URL 判断是否带可见水印 —— 兜底判据，不用于替代字段判断。"""
    if not isinstance(url, str):
        return False
    low = url.lower()
    return any(m in low for m in _WM_URL_MARKERS)


def _decode_url(raw: Any) -> str | None:
    """`main_url` 可能是明文，也可能是 base64 —— 两种都要认。"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    val = raw.strip()
    if val.startswith("http"):
        return val
    try:
        dec = base64.b64decode(val + "=" * (-len(val) % 4)).decode("utf-8").strip()
    except Exception:  # noqa: BLE001 —— 不是 base64 就当没有
        return None
    return dec if dec.startswith("http") else None


def _pick_video(node: dict) -> str | None:
    """从下载档节点里取最高码率的干净视频直链。"""
    vid = node.get("video") or {}
    if not isinstance(vid, dict) or not vid:
        return None
    wm_type = vid.get("watermark_type")
    try:
        wm_type = int(wm_type) if wm_type is not None else None
    except (TypeError, ValueError):
        wm_type = None
    # 下载档仍是带水印的（非会员账号）—— 换过去也不会更干净，直接放弃。
    if wm_type is not None and wm_type not in _WM_TYPE_CLEAN:
        return None

    best: tuple[int, int, str] | None = None
    model = vid.get("video_model")
    if isinstance(model, str):
        try:
            model = json.loads(model)
        except json.JSONDecodeError:
            model = {}
    if isinstance(model, dict):
        for ent in (model.get("video_list") or {}).values():
            if not isinstance(ent, dict) or ent.get("logo_type"):
                continue
            for field in ("main_url", "backup_url_1", "backup_url_2"):
                url = _decode_url(ent.get(field))
                if url and not is_watermarked_url(url):
                    score = (int(ent.get("bitrate") or 0), int(ent.get("vheight") or 0))
                    if best is None or score > best[:2]:
                        best = (score[0], score[1], url)
                    break
    if best:
        return best[2]

    # 兜底：`transcoded_video` 里 `logo_type` 为空的那几档也是干净的。
    for ent in (vid.get("transcoded_video") or {}).values():
        if not isinstance(ent, dict) or ent.get("logo_type"):
            continue
        url = str(ent.get("video_url") or "").strip()
        if not url or is_watermarked_url(url):
            continue
        score = (0, int(ent.get("height") or 0))
        if best is None or score > best[:2]:
            best = (0, score[1], url)
    return best[2] if best else None


def _pick_image(node: dict) -> str | None:
    """从下载档节点里取分辨率最高的干净图片直链。"""
    img = node.get("image") or {}
    if not isinstance(img, dict):
        return None
    entries: list[dict] = []
    for key in ("large_images", "image_infos", "origin_image", "image_list"):
        val = img.get(key)
        if isinstance(val, dict):
            val = [val]
        if isinstance(val, list):
            entries.extend(x for x in val if isinstance(x, dict))
    best: tuple[int, str] | None = None
    for ent in entries:
        url = str(ent.get("image_url") or ent.get("url") or "").strip()
        if not url or is_watermarked_url(url):
            continue
        pixels = int(ent.get("width") or 0) * int(ent.get("height") or 0)
        if best is None or pixels > best[0]:
            best = (pixels, url)
    return best[1] if best else None


def _fetch(client: Any, ids: list[str], kind: str) -> dict[str, dict]:
    body: dict[str, Any] = {
        "item_id_list": ids,
        "pack_item_opt": {"scene": 1, "need_data_integrity": True},
    }
    body["is_for_video_download" if kind == "video" else "is_for_image_download"] = True
    data = client.post_json(PATH_LOCAL_ITEMS, body).get("data") or {}
    out: dict[str, dict] = {}
    for node in data.get("item_list") or []:
        if not isinstance(node, dict):
            continue
        iid = str((node.get("common_attr") or {}).get("id") or "").strip()
        if iid:
            out[iid] = node
    return out


def upgrade(client: Any, items: list[dict]) -> list[dict]:
    """把产物里的预览地址换成无水印下载档。**只读、零成本、失败即回退。**

    `items` 是 `protocol.parse_task` 的产物，按 `type` 分流；同一类只发一次
    请求（多产物共用一个 `item_id_list`）。返回新列表，不改原对象。
    """
    if not items:
        return items

    groups: dict[str, list[str]] = {"video": [], "image": []}
    for it in items:
        if not isinstance(it, dict):
            continue
        kind = "video" if it.get("type") == "video" else "image"
        # 音频（TTS/音乐）没有可见水印，`is_for_image_download` 也不认它的 id ——
        # 不为它多发一次注定失败的请求。
        if it.get("type") not in (None, "image", "video"):
            continue
        iid = str(it.get("item_id") or "").strip()
        if not iid:
            continue
        groups[kind].append(iid)

    resolved: dict[str, str] = {}
    for kind, ids in groups.items():
        if not ids:
            continue
        try:
            found = _fetch(client, sorted(set(ids)), kind)
        except Exception as e:  # noqa: BLE001 —— 交付优先，失败只记日志
            log.warning("去水印解析失败 kind=%s items=%s err=%s", kind, ids, e)
            continue
        for iid, node in found.items():
            url = _pick_video(node) if kind == "video" else _pick_image(node)
            if url:
                resolved[iid] = url

    out: list[dict] = []
    for it in items:
        if not isinstance(it, dict):
            out.append(it)
            continue
        iid = str(it.get("item_id") or "").strip()
        url = resolved.get(iid)
        row = dict(it)
        if url and url != it.get("url"):
            row["preview_url"] = it.get("url") or ""
            row["url"] = url
            row["watermark"] = False
        elif is_watermarked_url(it.get("url") or ""):
            row["watermark"] = True
        out.append(row)
    return out
