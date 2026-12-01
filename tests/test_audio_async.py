#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""异步音频：草稿构造、模式校验、产物解析、北向 202/查询（离线，零网络）。

判据不是"能跑通一次"（那已经用真实提交验过了，见 docs/UPSTREAM-AUDIO-ASYNC.md），
而是"结构一旦被改坏，测试立刻红"。
"""
from __future__ import annotations

import json

import pytest

from app import audio_api, repo, service
from app.upstream import audio_async as A
from app.upstream import protocol


# ------------------------------------------------------------------ 草稿结构
def _draft(**kw):
    m, md = A.resolve(kw.pop("model", "jimeng-tts"), kw.pop("mode", "tts"))
    body = A.build_submit_body(model=m, mode=md, submit_id="sid-1",
                               aid="513695", **kw)
    return body, json.loads(body["draft_content"])


def test_tts_draft_matches_capture():
    """字段集合必须与 2026-11-30 抓包一致（顺序无关，结构不能少不能多）。"""
    body, draft = _draft(text="你好", voice_id="7366933865698431515",
                         voice_name="活泼女声", max_seconds=10)
    comp = draft["component_list"][0]
    assert comp["type"] == "audio_base_component"
    assert comp["generate_type"] == "generate_tts"
    ab = comp["abilities"]["text_to_speech"]
    assert set(ab) == {"type", "id", "min_version", "text", "id_info",
                       "audio_config", "voice_name", "mode", "model_req_key"}
    assert ab["mode"] == "tts" and ab["model_req_key"] == "seed_audio_1.5"
    assert ab["id_info"] == {"id": "7366933865698431515", "item_platform": 4}
    assert ab["audio_config"]["sample_rate"] == 24000
    assert isinstance(body["draft_content"], str)      # 双重编码
    assert body["http_common_info"] == {"aid": 513695}


def test_dubbing_has_no_voice_and_uses_meta_list():
    """全能配音不需要音色：抓包里连 id_info 都没有，声音由模型生成。"""
    assert A.needs_voice("dubbing") is False
    _, draft = _draft(mode="dubbing", text="欢迎光临")
    ab = draft["component_list"][0]["abilities"]["text_to_speech"]
    assert ab["mode"] == "unified_edit"
    assert "id_info" not in ab and "audio_config" not in ab
    assert ab["unified_edit_input"]["meta_list"][0]["text"] == "欢迎光临"


def test_music_draft_uses_generate_song():
    _, draft = _draft(model="jimeng-music", mode="music", text="海边民谣")
    comp = draft["component_list"][0]
    assert comp["generate_type"] == "generate_song"
    gs = comp["abilities"]["generate_song"]
    assert set(gs) == {"type", "id", "prompt", "duration", "tags",
                       "model_req_key"}
    assert gs["prompt"] == "海边民谣" and gs["model_req_key"] == "seed_music_1.0"


def test_billing_amount_is_capped_by_max_seconds():
    """预扣上限由调用方声明 —— 页面默认 360 秒，不允许网关照抄。"""
    body, _ = _draft(model="jimeng-music", mode="music", text="x")
    assert body["extend"]["m_video_commerce_info_list"][0]["amount"] == 1
    body, _ = _draft(text="x", max_seconds=12)
    assert body["extend"]["m_video_commerce_info_list"][0]["amount"] == 12
    assert body["extend"]["root_model"] == "seed_audio_1.5"


# ------------------------------------------------------------------ 模式校验
def test_unsupported_mode_rejected():
    with pytest.raises(A.AudioParamError) as exc:
        A.resolve("jimeng-tts-minimax-28hd", "dubbing")
    assert exc.value.param == "mode"


def test_separation_is_open_and_translation_is_not():
    """分离已实测（用已有音频的 vid 即可）；翻译仍缺视频素材来源。"""
    _, md = A.resolve("jimeng-tts", "separate")
    assert md == "separate"
    with pytest.raises(A.AudioParamError) as exc:
        A.resolve("jimeng-tts", "translate")
    assert "暂未开放" in str(exc.value)


def test_separation_draft_carries_source_material():
    """素材是结构化对象（material_type + audio_info），不是 URL。"""
    mat = A.build_material(kind=A.MATERIAL_AUDIO, vid="v0287", duration_ms=150000,
                           name="song.wav")
    assert mat["material_type"] == "audio"
    assert mat["audio_info"]["vid"] == "v0287"
    assert mat["audio_info"]["duration"] == 150000
    m, md = A.resolve("jimeng-tts", "separate")
    body = A.build_submit_body(model=m, mode=md, submit_id="s", aid="1",
                               text="分离人声", max_seconds=60,
                               source_material=mat, prompt="分离人声")
    comp = json.loads(body["draft_content"])["component_list"][0]
    ab = comp["abilities"]["text_to_speech"]
    assert ab["mode"] == "audio_separation"
    param = ab["audio_separation_param"]
    assert param["source_material"]["audio_info"]["vid"] == "v0287"
    assert param["prompt"] == "分离人声"


def test_default_mode_is_enabled_one():
    _, md = A.resolve("jimeng-tts")
    assert md in A.ENABLED_MODES


# ------------------------------------------------------------------ 产物解析
def _node(item_list, status=50, finish=1):
    return {"task": {"status": status, "finish_time": finish},
            "item_list": item_list, "history_record_id": "53163143575564"}


def test_parse_audio_item():
    node = _node([{"audio": {"origin_audio": {
        "url": "https://x/a.mp3", "duration_ms": 2691, "format": "mp3"}},
        "common_attr": {"id": "771"}}])
    st = protocol.parse_task("sid", node)
    assert st["ok"] and st["failed"] is False
    it = st["images"][0]
    assert it["type"] == "audio" and it["url"] == "https://x/a.mp3"
    assert it["duration_s"] == 2.691
    assert it["item_id"] == "771" and it["history_id"] == "53163143575564"


def test_parse_audio_keeps_vid():
    """`audio.vid` 是 VOD 媒资 ID：克隆音色要的是它，不是会过期的 URL。"""
    node = _node([{"audio": {"vid": "v0287", "origin_audio": {
        "url": "https://x/a.mp3", "vid": "v0287", "duration_ms": 1000}}}])
    it = protocol.parse_task("sid", node)["images"][0]
    assert it["vid"] == "v0287"


def test_audio_without_url_not_counted_as_image():
    """生成中的音频只有 duration 没有 url：不能掉进图片分支，也不能判成功。"""
    node = _node([{"audio": {"origin_audio": {"duration_ms": 1000}},
                   "common_attr": {"id": "771"}}])
    st = protocol.parse_task("sid", node)
    assert st["images"] == []
    assert st["ok"] is False          # 状态说成功但无产物 ⇒ 不给空数组交付


def test_audio_falls_back_to_item_urls():
    node = _node([{"audio": {"duration_ms": 500},
                   "common_attr": {"id": "1", "item_urls": ["https://x/b.wav"]}}])
    it = protocol.parse_task("sid", node)["images"][0]
    assert it["url"] == "https://x/b.wav"
    assert "item_urls" in it["note"]


# ------------------------------------------------------------------ 北向契约
@pytest.fixture
def ok(monkeypatch):
    """同步 TTS 的上游替身：只验证"走的是同步分支"，不关心音频内容。"""
    from app.upstream import tts as _tts

    def fake_speech(**_kw):
        return _tts.Audio(content=b"ID3\x03\x00", media_type="audio/mpeg",
                          extension="mp3")

    monkeypatch.setattr(audio_api, "_pick_runtime", lambda: {"id": 1})
    monkeypatch.setattr(service, "speech", fake_speech)


@pytest.fixture
def created(monkeypatch):
    """异步建任务只落库，不碰上游 —— 测试里把提交函数替身掉。"""
    box = {}

    def fake_create(**kw):
        box.update(kw)
        return repo.create_task(
            task_id="t-audio-1", api_key_id=kw.get("api_key_id"),
            mode="audio", model="jimeng-music", prompt=kw.get("text") or "",
            negative_prompt="", size="", width=0, height=0, resolution="",
            count=1, seed=None, image_uris=[], mask_uri="",
            extras={"audio": {"mode": "music"}})

    monkeypatch.setattr(service, "create_audio_task", fake_create)
    return box


def test_async_returns_202(client, auth, created):
    r = client.post("/v1/audio/speech", headers=auth, json={
        "model": "jimeng-music", "input": "海边民谣", "async": True})
    assert r.status_code == 202
    body = r.json()
    assert body["object"] == "audio.generation"
    assert body["status"] == "queued"
    assert body["poll_url"].endswith("/t-audio-1")


def test_async_triggered_by_model_name(client, auth, created):
    r = client.post("/v1/audio/speech", headers=auth, json={
        "model": "jimeng-tts", "input": "你好", "voice": "活泼女声"})
    assert r.status_code == 202
    assert created["mode"] == ""


def test_sync_wins_for_legacy_names(client, auth, ok):
    """`seed_audio` 同时是同步别名和 Seed Audio 1.0 的 key：同步必须赢。"""
    r = client.post("/v1/audio/speech", headers=auth,
                    json={"model": "seed_audio", "input": "你好", "voice": "huopo"})
    assert r.status_code == 200


def test_async_only_fields_rejected_on_sync(client, auth, ok):
    r = client.post("/v1/audio/speech", headers=auth, json={
        "model": "seed-audio", "input": "你好", "voice": "huopo",
        "max_seconds": 30})
    assert r.status_code == 400
    assert r.json()["error"]["param"] == "max_seconds"


def test_poll_endpoint_returns_view(client, auth, created):
    client.post("/v1/audio/speech", headers=auth, json={
        "model": "jimeng-music", "input": "海边民谣", "async": True})
    r = client.get("/v1/audio/speech/t-audio-1", headers=auth)
    assert r.status_code == 200
    assert r.json()["id"] == "t-audio-1"


def test_poll_endpoint_404_for_unknown(client, auth):
    r = client.get("/v1/audio/speech/nope", headers=auth)
    assert r.status_code == 404
    assert r.json()["error"]["type"] == "not_found_error"


def test_capabilities_publish_async_face(client):
    body = client.get("/v1/audio/capabilities").json()
    assert body["upstream"] == "sync"                 # 老字段不变
    assert body["async"]["upstream"] == "async"
    assert "translate" in body["async"]["disabled_modes"]
    assert any(m["id"] == "jimeng-music" for m in body["async"]["async_models"])


def test_audio_models_listed_in_v1_models(client):
    body = client.get("/v1/models").json()
    ids = {m["id"] for m in body["audio"]}
    assert {"jimeng-tts", "jimeng-music"} <= ids
