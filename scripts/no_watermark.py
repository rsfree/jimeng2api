#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""取即梦产物的**无水印下载直链**（只读，零成本）。

背景（2026-12-11 实测）
---------------------
`get_history_by_ids` 返回的 `video.transcoded_video[*].video_url` 是**预览流**，
「AI生成」标识已烧进文件；URL 上的 `lr=display_watermark_aigc` 只是标签，
改它、删它、换 CDN 边缘都一样（同 ETag / 同 content-length），不存在参数级后门。

真正的下载级产物在另一条只读接口：

    POST /mweb/v1/get_local_item_list
    {"item_id_list": [...], "pack_item_opt": {"scene": 1, "need_data_integrity": true},
     "is_for_video_download": true}

返回的 `video.video_model`（JSON 字符串）里，`video_list` 是 dict，
每档的 `main_url` / `backup_url_*` 是 **base64 编码**的直链，`logo_type` 为空；
图片同理走 `is_for_image_download`，直链模板是 `aigc_resize` 而不是 `aigc_resize_mark`。

注意
----
* 直链 **约 1 小时过期**（`video_model.url_expire`）—— 只能现取现用，不要落库。
* 只能查**本账号名下**的作品；跨号会返回别的作品或空（item_id 是账号内命名空间）。
* 未发布的作品也能取；`get_item_info`（公开分享）那条路只对已发布作品有效。
* 非会员账号可能拿不到干净档：本脚本按 `logo_type` 与码率排序，
  拿不到干净的就显式标注 `watermark`，不静默冒充。

用法
----
    uv run python scripts/no_watermark.py --task f69e685d-5ba5-4011-9643-0100128a2a8a
    uv run python scripts/no_watermark.py --item 7717920452127034649 --download out.mp4
    uv run python scripts/no_watermark.py --task <id> --kind image --json
"""
from __future__ import annotations

import argparse
import base64
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

from app.config import settings  # noqa: E402
from app.upstream.client import JimengClient  # noqa: E402

PATH_LOCAL_ITEMS = "/mweb/v1/get_local_item_list"
DB = Path(__file__).resolve().parent.parent / "data" / "jimeng2api.db"


# --------------------------------------------------------------------- 客户端
def build_client(account_id: int) -> JimengClient:
    with sqlite3.connect(DB) as conn:
        row = conn.execute(
            "select sessionid from accounts where id=?", (account_id,)).fetchone()
    if not row:
        sys.exit(f"账号 {account_id} 不存在")
    return JimengClient(
        row[0], base=settings.base_url, origin=settings.site_origin,
        aid=settings.aid, da_version=settings.da_version,
        web_version=settings.web_version, appvr=settings.appvr,
        pf=settings.pf, app_sdk_version=settings.app_sdk_version,
        ua=settings.user_agent, timeout=60)


# ------------------------------------------------------------------ item 解析
def item_ids_from_task(task_id: str, kind: str) -> list[str]:
    """从任务记录里取产物 item_id。`item:` 引用与下载接口用的是同一个。"""
    with sqlite3.connect(DB) as conn:
        row = conn.execute(
            "select images from tasks where id like ?", (task_id + "%",)).fetchone()
    if not row:
        sys.exit(f"任务 {task_id} 不存在")
    out = []
    for obj in json.loads(row[0] or "[]"):
        if str(obj.get("type") or "image") != kind:
            continue
        iid = obj.get("item_id")
        if iid:
            out.append(str(iid))
    if not out:
        sys.exit(f"任务 {task_id} 里没有 {kind} 产物（可能还在生成）")
    return out


def _decode_url(raw: str) -> str | None:
    """直链可能是明文，也可能是 base64 —— 两种都要认。"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    val = raw.strip()
    if val.startswith("http"):
        return val
    try:
        dec = base64.b64decode(val + "=" * (-len(val) % 4)).decode("utf-8").strip()
    except Exception:  # noqa: BLE001
        return None
    return dec if dec.startswith("http") else None


# ------------------------------------------------------------------- 候选提取
def video_candidates(item: dict) -> list[dict]:
    """优先 video_model 里的下载档（高清无水印），回退 transcoded_video。"""
    vid = item.get("video") or {}
    out: list[dict] = []
    raw = vid.get("video_model")
    if isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            model = json.loads(raw)
        except json.JSONDecodeError:
            model = {}
        vlist = model.get("video_list") or {}
        if isinstance(vlist, dict):
            for key, ent in vlist.items():
                if not isinstance(ent, dict):
                    continue
                for field in ("main_url", "backup_url_1", "backup_url_2"):
                    url = _decode_url(ent.get(field))
                    if not url:
                        continue
                    out.append({
                        "url": url,
                        "logo_type": str(ent.get("logo_type") or ""),
                        "bitrate": int(ent.get("bitrate") or 0),
                        "height": int(ent.get("vheight") or ent.get("height") or 0),
                        "tier": key, "source": f"video_model.{field}",
                        "expire": int(model.get("url_expire") or 0),
                    })
                    break
    for key, ent in (vid.get("transcoded_video") or {}).items():
        if not isinstance(ent, dict):
            continue
        url = (ent.get("video_url") or "").strip()
        if not url:
            continue
        out.append({
            "url": url, "logo_type": str(ent.get("logo_type") or ""),
            "bitrate": 0, "height": int(ent.get("height") or 0),
            "tier": key, "source": f"transcoded_video.{key}",
            "expire": 0,
        })
    return out


def image_candidates(item: dict) -> list[dict]:
    out: list[dict] = []
    img = item.get("image") or {}
    for ent in (img.get("large_images") or []):
        if not isinstance(ent, dict) or not ent.get("image_url"):
            continue
        url = ent["image_url"]
        out.append({
            "url": url, "logo_type": "",
            "height": int(ent.get("height") or 0),
            "width": int(ent.get("width") or 0),
            "tier": ent.get("format") or "", "source": "image.large_images",
            "watermarked": "aigc_resize_mark" in url,
        })
    return out


def rank(rows: list[dict]) -> list[dict]:
    """干净优先，其次码率/分辨率。`watermarked` 显式标出来，不猜。"""
    for r in rows:
        r.setdefault("watermarked",
                     bool(r.get("logo_type")) or "display_watermark" in r["url"])
    rows.sort(key=lambda r: (r["watermarked"], -int(r.get("bitrate") or 0),
                             -int(r.get("height") or 0)))
    return rows


# ---------------------------------------------------------------------- 主流程
def fetch(client: JimengClient, ids: list[str], kind: str) -> list[dict]:
    body = {
        "item_id_list": ids,
        "pack_item_opt": {"scene": 1, "need_data_integrity": True},
    }
    if kind == "video":
        body["is_for_video_download"] = True
    else:
        body["is_for_image_download"] = True
    r = client.post_json(PATH_LOCAL_ITEMS, body)
    items = (r.get("data") or {}).get("item_list") or []
    result = []
    for it in items:
        iid = str((it.get("common_attr") or {}).get("id") or "")
        cands = video_candidates(it) if kind == "video" else image_candidates(it)
        result.append({"item_id": iid, "candidates": rank(cands)})
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description="取即梦产物无水印直链")
    ap.add_argument("--task", action="append", default=[], help="项目任务 ID（可多次）")
    ap.add_argument("--item", action="append", default=[], help="上游 item_id（可多次）")
    ap.add_argument("--kind", choices=("video", "image"), default="video")
    ap.add_argument("--account", type=int, default=1)
    ap.add_argument("--download", help="把（干净优先的）首条结果下到该路径")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    ids = [str(i) for i in args.item]
    for tid in args.task:
        ids += item_ids_from_task(tid, args.kind)
    if not ids:
        ap.error("至少给一个 --task 或 --item")

    client = build_client(args.account)
    try:
        groups = fetch(client, ids, args.kind)
    finally:
        client.close()

    if args.json:
        print(json.dumps(groups, ensure_ascii=False, indent=2))
    else:
        for g in groups:
            print(f"\nitem {g['item_id']}")
            if not g["candidates"]:
                print("  没有可用候选（可能还在转码，或账号无下载权限）")
                continue
            for i, c in enumerate(g["candidates"], 1):
                flag = "带水印" if c["watermarked"] else "无水印"
                size = f"{c.get('width', 0)}x{c.get('height', 0)}" if args.kind == "image" \
                    else f"h={c.get('height', 0)}"
                br = f"{c.get('bitrate', 0) // 1000} kbps" if c.get("bitrate") else ""
                print(f"  [{i}] {flag} {size} {br} ← {c['source']}")
                print(f"      {c['url']}")
                if c.get("expire"):
                    print(f"      过期时间戳 {c['expire']}（约 1 小时）")

    if args.download:
        best = next((c for g in groups for c in g["candidates"] if not c["watermarked"]), None)
        if not best:
            sys.exit("没有无水印候选，拒绝下载")
        with httpx.stream("GET", best["url"], follow_redirects=True,
                          timeout=httpx.Timeout(300, connect=20)) as r:
            r.raise_for_status()
            total = int(r.headers.get("content-length") or 0)
            got = 0
            with open(args.download, "wb") as f:
                for chunk in r.iter_bytes(1 << 16):
                    f.write(chunk)
                    got += len(chunk)
        print(f"\n已保存 {args.download}（{got} 字节"
              f"{'' if not total else f'，预期 {total}'}）")


if __name__ == "__main__":
    main()
