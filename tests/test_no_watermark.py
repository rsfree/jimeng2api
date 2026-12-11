# -*- coding: utf-8 -*-
"""交付去水印：把预览流换成下载档（`app/upstream/download.py`）。

这里钉住的是**判据**，不是实现细节：
1. 视频按 `bitrate` 取最高档，且只认 `logo_type` 为空的；
2. `watermark_type > 1` 说明下载档也带水印（非会员），必须原样回退；
3. 图片只认不带 `aigc_resize_mark` 模板的地址；
4. 任何上游异常都回退原值 —— 任务已经生成成功，不能因为换个地址而失败。
"""
from __future__ import annotations

import base64
import json

import pytest

from app.upstream import download

CLEAN_V4 = "https://v11-default.365yg.com/clean-720p-high.mp4"
CLEAN_V3 = "https://v11-default.365yg.com/clean-720p-low.mp4"
CLEAN_IMG = "https://p9-dreamina-sign.byteimg.com/x~tplv-aigc_resize:0:0.png"
MARK_IMG = "https://p9-dreamina-sign.byteimg.com/x~tplv-aigc_resize_mark:2048:2048.png"


def _b64(url: str) -> str:
    return base64.b64encode(url.encode()).decode()


def _video_node(*, watermark_type: int = 1, logo_type: str = "") -> dict:
    return {
        "common_attr": {"id": "111"},
        "video": {
            "watermark_type": watermark_type,
            "video_model": json.dumps({
                "video_list": {
                    "video_3": {"bitrate": 2441023, "vheight": 720,
                                "logo_type": logo_type, "main_url": _b64(CLEAN_V3)},
                    "video_4": {"bitrate": 14979555, "vheight": 720,
                                "logo_type": logo_type, "main_url": _b64(CLEAN_V4)},
                }
            }),
        },
    }


class FakeClient:
    """只实现 `post_json`：本模块与上游的唯一接触面。"""

    def __init__(self, data: dict | Exception):
        self.data = data
        self.calls: list[tuple[str, dict]] = []

    def post_json(self, path: str, body: dict) -> dict:
        self.calls.append((path, body))
        if isinstance(self.data, Exception):
            raise self.data
        return {"ret": 0, "data": self.data}


def _preview_video(url: str = "https://v3-artist.vlabvod.com/preview.mp4") -> dict:
    return {"url": url, "type": "video", "item_id": "111"}


def test_video_picks_highest_bitrate_clean_url():
    client = FakeClient({"item_list": [_video_node()]})
    out = download.upgrade(client, [_preview_video()])

    assert out[0]["url"] == CLEAN_V4
    assert out[0]["preview_url"] == "https://v3-artist.vlabvod.com/preview.mp4"
    assert out[0]["watermark"] is False
    path, body = client.calls[0]
    assert path == "/mweb/v1/get_local_item_list"
    assert body["is_for_video_download"] is True
    assert body["item_id_list"] == ["111"]


def test_video_falls_back_when_download_tier_still_watermarked():
    """非会员账号：下载档 `watermark_type=3`，换过去也不会更干净。"""
    client = FakeClient({"item_list": [_video_node(watermark_type=3)]})
    preview = _preview_video(
        "https://v3-artist.vlabvod.com/x/?lr=display_watermark_aigc")
    out = download.upgrade(client, [preview])

    assert out[0]["url"] == preview["url"]
    assert out[0].get("preview_url") is None
    assert out[0]["watermark"] is True


def test_video_ignores_entries_carrying_logo_type():
    client = FakeClient({"item_list": [_video_node(logo_type="display_watermark_aigc")]})
    preview = _preview_video()
    out = download.upgrade(client, [preview])

    assert out[0]["url"] == preview["url"]


def test_image_strips_mark_template():
    node = {"common_attr": {"id": "222"},
            "image": {"large_images": [{"image_url": MARK_IMG, "width": 1024, "height": 1024},
                                       {"image_url": CLEAN_IMG, "width": 2048, "height": 2048}]}}
    client = FakeClient({"item_list": [node]})
    out = download.upgrade(client, [{"url": MARK_IMG, "type": "image", "item_id": "222"}])

    assert out[0]["url"] == CLEAN_IMG
    assert out[0]["watermark"] is False
    assert client.calls[0][1]["is_for_image_download"] is True


def test_image_keeps_marked_url_when_no_clean_candidate():
    node = {"common_attr": {"id": "222"},
            "image": {"large_images": [{"image_url": MARK_IMG}]}}
    client = FakeClient({"item_list": [node]})
    out = download.upgrade(client, [{"url": MARK_IMG, "type": "image", "item_id": "222"}])

    assert out[0]["url"] == MARK_IMG
    assert out[0]["watermark"] is True


def test_upstream_failure_falls_back_and_does_not_raise():
    client = FakeClient(RuntimeError("boom"))
    preview = _preview_video()
    out = download.upgrade(client, [preview])

    assert out[0]["url"] == preview["url"]
    assert out[0].get("preview_url") is None


def test_one_call_per_kind_for_mixed_batch():
    client = FakeClient({"item_list": [_video_node()]})
    items = [
        {"url": "https://v/looks-like-preview.mp4", "type": "video", "item_id": "111"},
        {"url": "https://p/x.jpeg", "type": "image", "item_id": "222"},
    ]
    download.upgrade(client, items)

    assert len(client.calls) == 2
    flags = {("video" if c[1].get("is_for_video_download") else "image") for c in client.calls}
    assert flags == {"video", "image"}


def test_items_without_item_id_are_left_alone():
    client = FakeClient({"item_list": []})
    item = {"url": "https://p/x.jpeg", "type": "image"}
    out = download.upgrade(client, [item])

    assert out[0]["url"] == "https://p/x.jpeg"
    assert client.calls == []


@pytest.mark.parametrize("url,expected", [
    ("https://p/x~tplv-aigc_resize_mark:2048:2048.png", True),
    ("https://v/x.mp4?lr=display_watermark_aigc", True),
    ("https://p/x~tplv-aigc_resize:0:0.png", False),
    ("https://v/x.mp4?lr=default", False),
])
def test_is_watermarked_url(url, expected):
    assert download.is_watermarked_url(url) is expected


# ------------------------------------------------------------------ 接线验证
# 上面测的是「怎么挑地址」，这里测「轮询成功时到底有没有用上」。
def _running_task(monkeypatch):
    from app import db, repo, service

    aid = repo.add_account("s" * 64, "去水印接线")
    repo.update_account(aid, status="ok", credits=100)
    task = service.create_task(api_key_id=None, model="seedream-5.5",
                               prompt="猫", size="2048x2048", count=1)
    monkeypatch.setattr(service, "_submit", lambda a, t, u: t["id"])
    service.submit_task(repo.get_task(task["id"]))
    db.execute("UPDATE tasks SET next_poll_at = 0 WHERE id = ?", (task["id"],))
    return aid, task["id"]


def _stub_upstream(monkeypatch, preview_url: str, item_id: str):
    from app.upstream.client import JimengClient

    def fake_fetch(self, ids):
        return {ids[0]: {
            "submit_id": ids[0], "status": 50, "status_name": "success",
            "finished": True, "ok": True, "failed": False, "progress": "1/1",
            "model": "jm_image_model_gg_bp_21", "cost": 1, "fail_message": "",
            "images": [{"url": preview_url, "type": "image", "width": 2048,
                        "height": 2048, "format": "png", "uri": "tos-cn-i-x/1",
                        "item_id": item_id}]}}

    monkeypatch.setattr(JimengClient, "fetch_many", fake_fetch)

    def fake_post(self, path, body):
        assert path == download.PATH_LOCAL_ITEMS
        return {"ret": 0, "data": {"item_list": [{
            "common_attr": {"id": item_id},
            "image": {"large_images": [{"image_url": CLEAN_IMG,
                                        "width": 2048, "height": 2048}]},
        }]}}

    monkeypatch.setattr(JimengClient, "post_json", fake_post)


def test_poll_delivers_clean_url(monkeypatch):
    from dataclasses import replace

    from app import repo, service

    # 基线是关的（见 conftest），这条用例专门验证打开后的行为。
    monkeypatch.setattr(service, "settings", replace(service.settings, no_watermark=True))
    _aid, tid = _running_task(monkeypatch)
    _stub_upstream(monkeypatch, MARK_IMG, "i1")
    service.poll_once()

    row = repo.get_task(tid)
    assert row["status"] == "succeeded"
    assert row["images"][0]["url"] == CLEAN_IMG
    assert row["images"][0]["watermark"] is False
    assert row["images"][0]["preview_url"] == MARK_IMG


def test_poll_keeps_preview_when_switch_off(monkeypatch):
    from dataclasses import replace

    from app import repo, service

    _aid, tid = _running_task(monkeypatch)
    monkeypatch.setattr(service, "settings", replace(service.settings, no_watermark=False))
    calls: list[str] = []
    _stub_upstream(monkeypatch, MARK_IMG, "i1")
    from app.upstream.client import JimengClient

    original = JimengClient.post_json

    def counting(self, path, body):
        calls.append(path)
        return original(self, path, body)

    monkeypatch.setattr(JimengClient, "post_json", counting)
    service.poll_once()

    row = repo.get_task(tid)
    assert row["status"] == "succeeded"
    assert row["images"][0]["url"] == MARK_IMG
    assert "preview_url" not in row["images"][0]
    assert calls == []

