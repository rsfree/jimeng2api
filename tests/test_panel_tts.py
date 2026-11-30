#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面板语音合成页签：说明数据与试听端点（离线，零网络）。

判据不是「页面能开」，而是：
* 字段说明表里的取值与 `tts` 常量逐一一致（改了能力矩阵，文档不会落后）；
* 试听在参数校验失败时**不碰上游也不选号**；
* 上游的限流 / 超时 / 其它失败分别映射为 429 / 504 / 502。
"""
from __future__ import annotations

import pytest

from app import audio_api, service
from app.upstream import tts

MP3 = b"ID3\x03\x00\x00\x00" + b"\x00" * 32


@pytest.fixture
def ok(monkeypatch):
    """固定成功结果 + 固定选号；`box` 可改写。"""
    box = {"content": MP3, "media": "audio/mpeg", "ext": "mp3"}

    def fake_speech(**_kw):
        return tts.Audio(content=box["content"], media_type=box["media"],
                         extension=box["ext"])

    monkeypatch.setattr(audio_api, "_pick_runtime", lambda: {"id": 7})
    monkeypatch.setattr(service, "speech", fake_speech)
    return box


def post(client, auth, **body):
    payload = {"input": "你好", "voice": "huopo", "confirm": True}
    payload.update(body)
    return client.post("/panel/api/tts/preview", json=payload, headers=auth)


# ------------------------------------------------------------------ 说明数据
def test_requires_admin(client):
    assert client.get("/panel/api/tts").status_code == 401
    assert client.post("/panel/api/tts/reload").status_code == 401


def test_overview_shape(client, auth):
    d = client.get("/panel/api/tts", headers=auth).json()
    cap = d["capabilities"]
    assert d["endpoint"]["path"] == "/v1/audio/speech"
    assert d["endpoint"]["method"] == "POST"
    assert len(d["voices"]) == cap["voice_count"] >= 100
    assert d["sources"]["unique_ids"] <= cap["voice_count"]
    for dim in ("gender", "age", "accent", "category", "style"):
        assert dim in d["facets"] and d["facets"][dim]
    for v in d["voices"]:
        assert v["id"].isdigit()
        assert {"name", "gender", "age", "accent", "category", "style"} <= set(v)


def test_field_docs_track_capabilities(client, auth):
    """说明表必须由常量生成：任一能力值改了，这里立刻能发现文档没跟上。"""
    d = client.get("/panel/api/tts", headers=auth).json()
    cap = d["capabilities"]
    field = {f["name"]: f for f in d["fields"]}

    for value in cap["sample_rates"]:
        assert str(value) in field["sample_rate"]["values"]
    for value in cap["formats"]:
        assert value in field["response_format"]["values"]
    assert str(cap["speed"]["min"]) in field["speed"]["values"]
    assert str(cap["speed"]["max"]) in field["speed"]["values"]
    assert str(cap["max_chars"]) in field["input"]["values"]
    assert field["voice"]["default"] == cap["default_voice"]
    # 明确声明「不支持」的字段也必须在表里，否则调用方会以为可以传
    assert "instructions" in field and "流式" in " ".join(x["item"] for x in d["limits"])


def test_response_docs_match_formats(client, auth):
    d = client.get("/panel/api/tts", headers=auth).json()
    listed = {x["format"]: x["content_type"] for x in d["responses"]}
    assert listed == {k: v[1] for k, v in tts.FORMATS.items()}


def test_errors_cover_public_statuses(client, auth):
    d = client.get("/panel/api/tts", headers=auth).json()
    statuses = {x["status"] for x in d["errors"]}
    assert {400, 401, 413, 429, 502, 504} <= statuses


# -------------------------------------------------------------------- 试听
def test_preview_requires_confirm(client, auth, ok):
    r = client.post("/panel/api/tts/preview",
                    json={"input": "你好"}, headers=auth)
    assert r.status_code == 400
    assert "确认" in r.json()["error"]["message"]


def test_preview_success_headers(client, auth, ok):
    r = post(client, auth)
    assert r.status_code == 200
    assert r.content == MP3
    assert r.headers["content-type"].startswith("audio/mpeg")
    assert 'filename="preview.mp3"' in r.headers["content-disposition"]
    assert r.headers["x-tts-voice-id"] == tts.VOICES["huopo"]
    assert r.headers["x-tts-model"] == tts.NATIVE_MODEL
    assert r.headers["x-tts-format"] == "mp3"
    assert r.headers["x-tts-bytes"] == str(len(MP3))
    assert r.headers["x-tts-account"] == "7"


def test_preview_wav_extension(client, auth, ok):
    ok.update(content=b"RIFF" + b"\x00" * 32, media="audio/wav", ext="wav")
    r = post(client, auth, response_format="wav")
    assert r.status_code == 200
    assert 'filename="preview.wav"' in r.headers["content-disposition"]


def test_preview_validates_before_picking_account(client, auth, monkeypatch):
    """参数错误必须在选号/调用上游之前返回 —— 否则一次误操作就是一次真实请求。"""
    called = {"n": 0}

    def pick():
        called["n"] += 1
        return {"id": 1}

    monkeypatch.setattr(audio_api, "_pick_runtime", pick)
    r = post(client, auth, voice="不存在的音色")
    assert r.status_code == 400
    assert "voice" in r.json()["error"]["message"]
    assert called["n"] == 0


@pytest.mark.parametrize("body,keyword", [
    ({"speed": 3}, "0.5"),
    ({"speed": 0.1}, "0.5"),
    ({"sample_rate": 12345}, "sample_rate"),
    ({"response_format": "ogg"}, "response_format"),
    ({"input": "   "}, "input"),
    ({"input": "字" * 1001}, "1000"),
])
def test_preview_rejects_bad_params(client, auth, ok, body, keyword):
    r = post(client, auth, **body)
    assert r.status_code == 400
    assert keyword in r.json()["error"]["message"]


def test_preview_without_account_is_502(client, auth, monkeypatch):
    monkeypatch.setattr(audio_api, "_pick_runtime", lambda: None)
    assert post(client, auth).status_code == 502


@pytest.mark.parametrize("flags,status", [
    ({"timeout": True}, 504),
    ({"rate": True}, 429),
    ({}, 502),
])
def test_preview_maps_upstream_errors(client, auth, monkeypatch, flags, status):
    monkeypatch.setattr(audio_api, "_pick_runtime", lambda: {"id": 7})

    def boom(**_kw):
        raise tts.TtsUpstreamError("上游失败", **flags)

    monkeypatch.setattr(service, "speech", boom)
    assert post(client, auth).status_code == status


# ---------------------------------------------------------------- 音色重载
def test_reload_reports_no_change(client, auth):
    before = len(tts.VOICES)
    r = client.post("/panel/api/tts/reload", headers=auth).json()
    assert r["ok"] and r["count"] == before
    assert r["added"] == [] and r["removed"] == []
    assert len(tts.VOICES) == before


def test_voice_list_orders_general_first(client):
    """通用音色优先、中文名优先：字母序会把 anime_role 与 bill 顶到最前，
    运营在面板第一屏找不到「紫薇」这类常用音色。"""
    items = client.get("/v1/audio/voices").json()["data"]
    assert items[0]["category"] == "general"
    assert "\u4e00" <= items[0]["name"][0] <= "\u9fff"
