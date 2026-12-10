# -*- coding: utf-8 -*-
"""视频：第三套草稿结构（video_base_component + gen_video）。

契约来源与实测见 `docs/UPSTREAM-VIDEO.md`。这里钉住三件事：
1. 草稿形状与前端 `serializable()` 一致；
2. 参数吸附（时长/分辨率/比例）不静默；
3. 产物解析认 `video.transcoded_video`（图片那条路解析不到视频）。
"""
from __future__ import annotations

import json

import pytest

from app import service
from app.upstream import protocol, video
from app.upstream.errors import JimengParamError


def test_default_model_is_seedance_20_mini():
    """默认视频模型与 UI 一致（`default_model_idx=3` → seadance_40_mini）。"""
    m = video.get("视频生成")
    assert m is not None
    assert m.key == "jimeng-video"
    assert m.model_req_key == "dreamina_seedance_40_mini"
    assert video.normalize_model("视频") == "jimeng-video"
    assert video.normalize_model("seedance-mini") == "jimeng-video"


def test_draft_matches_frontend_serializable():
    """字段名照抄前端装饰器：`generate_type` 是字符串、`process_type` 数字。"""
    body = video.build_submit_body(
        video.get("视频生成"), submit_id="sid-1", prompt="橘猫",
        duration_ms=5000, resolution="720p", aspect_ratio="16:9", aid="513695")
    draft = json.loads(body["draft_content"])
    comp = draft["component_list"][0]

    assert comp["type"] == "video_base_component"
    assert comp["generate_type"] == "gen_video"
    assert comp["process_type"] == 1
    assert set(comp["abilities"]) == {"type", "id", "gen_video"}

    tvp = comp["abilities"]["gen_video"]["text_to_video_params"]
    assert tvp["model_req_key"] == "dreamina_seedance_40_mini"
    assert tvp["video_aspect_ratio"] == "16:9"
    assert set(tvp["video_gen_inputs"][0]) >= {
        "prompt", "video_mode", "fps", "duration_ms", "resolution"}
    # root_model 由 model_req_key 推出（视频侧就是这么算的）
    assert body["extend"]["root_model"] == "dreamina_seedance_40_mini"


def test_public_models_hide_upstream_key():
    for m in video.public_models():
        assert "model_req_key" not in m
        assert not str(m.get("id", "")).startswith("dreamina")


def test_duration_and_ratio_are_clamped_with_reason():
    # 2.0 mini 的 live config 只有 480p/720p（2026-12-10 抓取）：
    # 1080p 要落到 720p，而不是排在第一的 480p。
    t = service.create_task(
        api_key_id=None, model="视频生成", prompt="猫", size="", count=1,
        duration=99, resolution="1080p", ratio="21:9")
    assert t["mode"] == "video"
    assert t["resolution"] == "720p"
    assert t["extras"]["video"]["duration_s"] == 15      # 上限
    assert any("最长 15s" in d for d in t["degradations"])
    assert any("无 1080p 档" in d and "改用 720p" in d for d in t["degradations"])


def test_video_requires_prompt():
    with pytest.raises(JimengParamError) as e:
        service.create_task(api_key_id=None, model="视频生成", prompt="  ",
                            size="", count=1)
    assert "prompt" in str(e.value)


def test_parse_video_product():
    """视频产物在 `video.transcoded_video[档]`，取最高分辨率那一档。"""
    node = {
        "task": {"status": 50},
        "history_record_id": "51869467820556",
        "total_image_count": 1,
        "finished_image_count": 1,
        "item_list": [{
            "common_attr": {"id": "7710070900703661337",
                            "cover_url": "https://cdn/cover.jpeg"},
            "video": {
                "video_id": "v02870g10004dbvqq327dld",
                "duration": 5,
                "transcoded_video": {
                    "360p": {"video_url": "https://cdn/360.mp4", "width": 640,
                             "height": 360, "fps": 24},
                    "720p": {"video_url": "https://cdn/720.mp4", "width": 1280,
                             "height": 720, "fps": 24},
                },
            },
        }],
    }
    st = protocol.parse_task("sid-v", node)
    assert st["ok"] and st["history_id"] == "51869467820556"
    assert len(st["images"]) == 1
    it = st["images"][0]
    assert it["type"] == "video"
    assert it["url"] == "https://cdn/720.mp4"      # 取最大档
    assert it["resolution"] == "720p"
    assert it["format"] == "mp4"
    assert it["duration"] == 5
    assert it["cover_url"] == "https://cdn/cover.jpeg"
    assert it["item_id"] == "7710070900703661337"


def test_image_products_still_tagged():
    """图片项也要带 `type=image`，否则客户端只能靠"有没有 duration"反推。"""
    node = {
        "task": {"status": 50}, "total_image_count": 1,
        "finished_image_count": 1,
        "item_list": [{
            "image": {"large_images": [{"image_url": "https://cdn/a.png",
                                        "width": 1024, "height": 1024,
                                        "format": "png"}]},
            "common_attr": {"id": 111},
        }],
    }
    st = protocol.parse_task("sid-i", node)
    assert st["images"][0]["type"] == "image"


def test_submit_wires_video_params(monkeypatch):
    """建任务 → `_submit` 的接线：视频参数必须原样进提交体。

    不跑真实提交（24 积分/发），用 spy 验形状；端到端那一步已单独实测过
    （见 docs/UPSTREAM-VIDEO.md §0）。
    """
    from app import pool as pool_mod

    task = service.create_task(
        api_key_id=None, model="视频生成", prompt="橘猫伸懒腰", size="", count=1,
        duration=7, resolution="1080p", ratio="9:16")
    seen = {}

    class FakeClient:
        def submit_video(self, **kw):
            seen.update(kw)
            return "sid-v"

    class FakeRT:
        client = FakeClient()

    monkeypatch.setattr(pool_mod.pool, "runtime", lambda aid: FakeRT())
    service._submit(1, task, [])

    assert seen["model"].key == "jimeng-video"
    assert seen["duration_ms"] == 7000
    assert seen["resolution"] == "720p"      # mini 的 live config 不含 1080p
    assert seen["aspect_ratio"] == "9:16"
    assert seen["prompt"] == "橘猫伸懒腰"


def test_first_frame_is_flat_node_not_image_component():
    """首帧是**扁平** `{width,height,image_uri,format}`，不是图片侧的 image node。

    这两种形态在项目里都出现过（`origin_image` 是完整 node），套错不会报错，
    只会在上游静默失效 —— 所以单独钉一条。
    """
    fn = video.frame_node("tos-cn-i-x", 1024, 768, "png")
    assert fn == {"image_uri": "tos-cn-i-x", "width": 1024, "height": 768,
                  "format": "png"}
    # 不传 format 时不该出现空串键
    assert "format" not in video.frame_node("tos-a", 1, 1)

    body = video.build_submit_body(
        video.get("视频生成"), submit_id="s", prompt="动起来",
        duration_ms=5000, resolution="720p", aspect_ratio="16:9",
        first_frame=fn, end_frame=video.frame_node("tos-cn-i-y", 1024, 768, "png"))
    gi = json.loads(body["draft_content"])["component_list"][0]["abilities"][
        "gen_video"]["text_to_video_params"]["video_gen_inputs"][0]
    assert gi["first_frame_image"]["image_uri"] == "tos-cn-i-x"
    assert gi["end_frame_image"]["image_uri"] == "tos-cn-i-y"


def test_end_frame_is_model_dependent():
    """1.0 系列没有 end_frame 输入，两张图必须在建任务时拒。"""
    with pytest.raises(JimengParamError) as e:
        service.create_task(
            api_key_id=None, model="视频1.0", prompt="首尾帧", size="", count=1,
            images=["https://a/1.png", "https://a/2.png"])
    assert "不支持尾帧" in str(e.value)


def test_video_accepts_at_most_two_images():
    t = service.create_task(
        api_key_id=None, model="视频生成", prompt="猫", size="", count=1,
        images=["https://a/1.png", "https://a/2.png"])
    assert t["image_uris"] == ["https://a/1.png", "https://a/2.png"]
    with pytest.raises(JimengParamError) as e:
        service.create_task(
            api_key_id=None, model="视频生成", prompt="猫", size="", count=1,
            images=["https://a/1.png", "https://a/2.png", "https://a/3.png"])
    assert "最多两张" in str(e.value)


def test_submit_wires_frames(monkeypatch):
    """`_submit` 要把前两张图分别接成首帧/尾帧。"""
    from app import pool as pool_mod

    task = service.create_task(
        api_key_id=None, model="视频生成", prompt="猫", size="", count=1,
        images=["https://a/1.png", "https://a/2.png"])
    seen = {}
    calls = []

    def fake_upload(account_id, ref):
        calls.append(ref)
        return f"tos-{len(calls)}", 1024, 768

    class FakeClient:
        def submit_video(self, **kw):
            seen.update(kw)
            return "sid"

    class FakeRT:
        client = FakeClient()

    monkeypatch.setattr(pool_mod.pool, "runtime", lambda aid: FakeRT())
    monkeypatch.setattr(service, "_upload_one", fake_upload)
    service._submit(1, task, task["image_uris"])

    assert calls == ["https://a/1.png", "https://a/2.png"]
    assert seen["first_frame"]["image_uri"] == "tos-1"
    assert seen["end_frame"]["image_uri"] == "tos-2"
    assert seen["first_frame"]["width"] == 1024


# ---------------------------------------------------------------- 全能参考 (R2V)

def test_reference_draft_uses_unified_edit_input():
    """参考图走 `unified_edit_input`，不是首帧 —— 两条通道的 node 形态不同。

    钉住四件事：
    1. `material_list[].image_info` 是完整 image node（8 字段）；
    2. `meta_list` 只有 text meta（网页端 omni_reference 提交体就是这样）；
    3. 此时 `video_gen_inputs[0].prompt` 必须为空（文本在 meta_list 里）；
    4. min_version 抬到 3.3.9，否则老客户端会丢参考素材。
    """
    refs = [
        video.reference_node("tos-cn-i-a", 1024, 768, "图1"),
        video.reference_node("tos-cn-i-b", 1024, 768, "图2"),
    ]
    body = video.build_submit_body(
        video.get("视频生成"), submit_id="s", prompt="让图1的人物走进图2的场景",
        duration_ms=5000, resolution="720p", aspect_ratio="16:9",
        references=refs)
    draft = json.loads(body["draft_content"])
    comp = draft["component_list"][0]

    assert draft["min_version"] == "3.3.9"
    assert draft["min_features"] == ["AIGC_Video_UnifiedEdit"]
    assert comp["min_version"] == "3.3.9"

    gi = comp["abilities"]["gen_video"]["text_to_video_params"][
        "video_gen_inputs"][0]
    assert gi["prompt"] == ""
    assert "first_frame_image" not in gi
    ue = gi["unified_edit_input"]
    assert len(ue["material_list"]) == 2
    assert ue["material_list"][0]["material_type"] == "image"
    info = ue["material_list"][0]["image_info"]
    assert info["image_uri"] == "tos-cn-i-a" and info["uri"] == "tos-cn-i-a"
    assert info["source_from"] == "upload" and info["platform_type"] == 1
    assert (info["width"], info["height"]) == (1024, 768)
    assert len(ue["meta_list"]) == 1
    assert ue["meta_list"][0]["meta_type"] == "text"
    assert ue["meta_list"][0]["text"] == "让图1的人物走进图2的场景"


def test_reference_caps_follow_model():
    """上限来自 live config：2.0 mini=9、2.5 Flash=10、2.5=30。"""
    assert video.get("视频生成").ref_images == 9
    assert video.get("视频2.5快速").ref_images == 10
    assert video.get("视频2.5").ref_images == 30
    assert video.get("视频1.0").ref_images == 0      # 1.0 没有统一编辑
    # HappyWan：50 图 / 10 视频 / 10 音频（总 70），先以 experimental 进表
    hw = video.get("happywan")
    assert hw is not None and hw.ref_total == 70
    assert hw.resolutions == ("480p", "720p", "1080p")
    assert hw.max_duration_s == 45
    assert hw.experimental is False              # 已真实提交验证
    assert video.get("happywan-prime").experimental is True
    assert video.get("happywan-prime").model_req_key == "dreamina_happywan_prime"
    ids = {m["id"] for m in video.public_models()}
    assert "jimeng-video-happywan" in ids
    assert "jimeng-video-happywan-prime" not in ids

    nine = [f"https://a/{i}.png" for i in range(9)]
    t = service.create_task(
        api_key_id=None, model="视频生成", prompt="参考这些图", size="", count=1,
        reference=nine)
    assert t["extras"]["video"]["references"] == nine
    with pytest.raises(JimengParamError) as e:
        service.create_task(
            api_key_id=None, model="视频生成", prompt="多一张", size="", count=1,
            reference=nine + ["https://a/9.png"])
    assert "最多 9 张参考图" in str(e.value)


def test_happywan_uses_its_own_duration_ceiling():
    """HappyWan 的模型级滑杆是 4–45s，不能被全局 15s 砍掉。"""
    t = service.create_task(
        api_key_id=None, model="happywan", prompt="猫", size="", count=1,
        duration=60, resolution="1080p", ratio="16:9")
    assert t["extras"]["video"]["duration_s"] == 45
    assert any("最长 45s" in d for d in t["degradations"])
    assert t["resolution"] == "1080p"


def test_reference_is_video_only():
    """图片模型收到 reference 必须 400，不能静默忽略。"""
    with pytest.raises(JimengParamError) as e:
        service.create_task(
            api_key_id=None, model="seedream-5.5", prompt="猫", size="2048x2048",
            count=1, reference=["https://a/1.png"])
    assert "仅视频模型支持" in str(e.value)


def test_frames_and_references_are_mutually_exclusive():
    with pytest.raises(JimengParamError) as e:
        service.create_task(
            api_key_id=None, model="视频生成", prompt="混用", size="", count=1,
            images=["https://a/first.png"],
            reference=["https://a/ref.png"])
    assert "互斥" in str(e.value)


def test_reference_model_without_unified_edit_is_rejected():
    with pytest.raises(JimengParamError) as e:
        service.create_task(
            api_key_id=None, model="视频1.0", prompt="参考", size="", count=1,
            reference=["https://a/1.png"])
    assert "不支持全能参考" in str(e.value)


def test_submit_wires_references(monkeypatch):
    """`_submit` 要把参考图逐张上传成完整 node，并传给 submit_video。"""
    from app import pool as pool_mod

    task = service.create_task(
        api_key_id=None, model="视频2.5", prompt="图1在跳舞", size="", count=1,
        reference=["https://a/1.png", "https://a/2.png"])
    seen = {}
    calls = []

    def fake_upload(account_id, ref):
        calls.append(ref)
        return f"tos-{len(calls)}", 1280, 720

    class FakeClient:
        def submit_video(self, **kw):
            seen.update(kw)
            return "sid"

    class FakeRT:
        client = FakeClient()

    monkeypatch.setattr(pool_mod.pool, "runtime", lambda aid: FakeRT())
    monkeypatch.setattr(service, "_upload_one", fake_upload)
    service._submit(1, task, [])

    assert calls == ["https://a/1.png", "https://a/2.png"]
    ref_nodes = seen["references"]
    assert [n["image_uri"] for n in ref_nodes] == ["tos-1", "tos-2"]
    assert [n["name"] for n in ref_nodes] == ["图1", "图2"]
    assert seen["first_frame"] is None and seen["end_frame"] is None
