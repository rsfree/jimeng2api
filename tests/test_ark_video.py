# -*- coding: utf-8 -*-
"""方舟视频协议出口：`/v1/contents/generations/tasks`。

钉住四类事：
1. 创建响应只有 `id`（200，不是 201/202）；
2. `content[].role` 的三类场景互斥，混用 400；
3. 查询对象六态 + `content` / `error` 的**存在性**规则；
4. 不支持的字段显式 400（带 warnings），不静默丢。
"""
from __future__ import annotations

from app import repo

CREATE = "/v1/contents/generations/tasks"


def _create(client, auth, **body):
    body.setdefault("model", "视频生成")
    body.setdefault("content", [{"type": "text", "text": "一只猫在奔跑"}])
    return client.post(CREATE, headers=auth, json=body)


def test_create_text_only_returns_id_only(client, auth):
    r = _create(client, auth)
    assert r.status_code == 200
    assert set(r.json()) == {"id"}          # 方舟：没有 status / content
    task = repo.get_task(r.json()["id"])
    assert task["mode"] == "video"
    assert task["status"] == "queued"
    assert task["prompt"] == "一只猫在奔跑"


def test_create_exposes_v3_alias(client, auth):
    r = client.post("/api/v3/contents/generations/tasks", headers=auth, json={
        "model": "视频生成",
        "content": [{"type": "text", "text": "猫"}],
    })
    assert r.status_code == 200 and r.json()["id"]


def test_first_and_last_frame_are_positional(client, auth):
    r = _create(client, auth, content=[
        {"type": "text", "text": "从白天到黑夜"},
        {"type": "image_url", "image_url": {"url": "https://a/first.png"},
         "role": "first_frame"},
        {"type": "image_url", "image_url": {"url": "https://a/last.png"},
         "role": "last_frame"},
    ])
    task = repo.get_task(r.json()["id"])
    assert task["image_uris"] == ["https://a/first.png", "https://a/last.png"]
    assert task["extras"]["video"]["references"] == []


def test_single_image_without_role_is_first_frame(client, auth):
    r = _create(client, auth, content=[
        {"type": "text", "text": "动起来"},
        {"type": "image_url", "image_url": {"url": "https://a/only.png"}},
    ])
    task = repo.get_task(r.json()["id"])
    assert task["image_uris"] == ["https://a/only.png"]


def test_reference_images_go_to_the_reference_channel(client, auth):
    r = _create(client, auth, model="视频2.5", content=[
        {"type": "text", "text": "图1 和 图2 同框"},
        {"type": "image_url", "image_url": {"url": "https://a/1.png"},
         "role": "reference_image"},
        {"type": "image_url", "image_url": {"url": "https://a/2.png"},
         "role": "reference_image"},
    ])
    task = repo.get_task(r.json()["id"])
    assert task["image_uris"] == []
    assert task["extras"]["video"]["references"] == [
        "https://a/1.png", "https://a/2.png"]


def test_end_frame_is_rejected_where_model_does_not_support_it(client, auth):
    r = _create(client, auth, model="视频1.0", content=[
        {"type": "text", "text": "首尾帧"},
        {"type": "image_url", "image_url": {"url": "https://a/1.png"},
         "role": "first_frame"},
        {"type": "image_url", "image_url": {"url": "https://a/2.png"},
         "role": "last_frame"},
    ])
    assert r.status_code == 400
    assert "不支持尾帧" in r.json()["error"]["message"]


def test_mixing_reference_and_frame_is_rejected(client, auth):
    r = _create(client, auth, content=[
        {"type": "text", "text": "混用"},
        {"type": "image_url", "image_url": {"url": "https://a/1.png"},
         "role": "reference_image"},
        {"type": "image_url", "image_url": {"url": "https://a/2.png"},
         "role": "first_frame"},
    ])
    assert r.status_code == 400
    err = r.json()["error"]
    assert err["code"] == "InvalidParameter"
    assert err["param"] == "content[].role"
    assert err["type"] == "BadRequest"


def test_asset_url_is_rejected_before_queueing(client, auth):
    r = _create(client, auth, content=[
        {"type": "text", "text": "猫"},
        {"type": "image_url", "image_url": {"url": "asset://img-123"},
         "role": "first_frame"},
    ])
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "InvalidImageURL.InvalidFormat"


def test_two_images_without_roles_are_rejected(client, auth):
    r = _create(client, auth, content=[
        {"type": "text", "text": "两张图但没说角色"},
        {"type": "image_url", "image_url": {"url": "https://a/1.png"}},
        {"type": "image_url", "image_url": {"url": "https://a/2.png"}},
    ])
    assert r.status_code == 400
    assert "无法判定场景" in r.json()["error"]["message"]


def test_content_is_checked_before_unsupported_fields(client, auth):
    """skill §2.1：判定顺序决定 param，不能把"content 为空"报成"字段不支持"。"""
    r = client.post(CREATE, headers=auth, json={
        "model": "视频生成", "content": [], "callback_url": "https://x/cb"})
    assert r.status_code == 400
    assert r.json()["error"]["param"] == "content"


def test_empty_content_and_model_errors(client, auth):
    r = client.post(CREATE, headers=auth, json={"model": "视频生成",
                                                "content": []})
    assert r.status_code == 400
    assert r.json()["error"]["param"] == "content"

    r = client.post(CREATE, headers=auth, json={
        "model": "  ", "content": [{"type": "text", "text": "猫"}]})
    assert r.status_code == 400
    assert r.json()["error"]["param"] == "model"

    r = client.post(CREATE, headers=auth, json={
        "model": "不存在", "content": [{"type": "text", "text": "猫"}]})
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "InvalidEndpointOrModel.NotFound"


def test_unsupported_fields_are_loud(client, auth):
    r = _create(client, auth, generate_audio=False, callback_url="https://x/cb")
    assert r.status_code == 400
    err = r.json()["error"]
    assert err["code"] == "InvalidParameter.UnsupportedParameter"
    assert set(err["warnings"]) == {"generate_audio", "callback_url"}
    assert "暂不支持" in err["message"]


def test_watermark_true_and_false_both_accepted(client, auth):
    """上游草稿没有水印入参、产物本身不带水印 ⇒ false 无需拒绝。

    这个字段只做类型校验：真要按布尔用，`"false"` / `0` 会被静默误判。
    """
    for value in (True, False):
        r = _create(client, auth, watermark=value)
        assert r.status_code == 200, r.text
        assert r.json()["id"]

    r = _create(client, auth, watermark="false")
    assert r.status_code == 400
    assert r.json()["error"]["param"] == "watermark"


def test_prompt_suffix_equals_structured_fields(client, auth):
    """`--rs/--rt/--dur` 与结构化字段等价，且正文里不残留后缀。"""
    r = client.post(CREATE, headers=auth, json={
        "model": "视频生成",
        "content": [{"type": "text",
                     "text": "一只猫在奔跑 --rs 480p --rt 3:4 --dur 4"}],
    })
    assert r.status_code == 200, r.text
    task = repo.get_task(r.json()["id"])
    assert task["prompt"] == "一只猫在奔跑"
    assert task["resolution"] == "480p"      # 默认是 720p，能证明后缀生效
    vx = task["extras"]["video"]
    assert vx["aspect_ratio"] == "3:4"       # 默认是 16:9
    assert vx["duration_s"] == 4             # 默认是 5


def test_structured_field_wins_over_suffix(client, auth):
    """冲突时结构化字段优先，被丢弃的后缀要落库（否则事后无法解释）。"""
    r = client.post(CREATE, headers=auth, json={
        "model": "视频生成", "resolution": "720p",
        "content": [{"type": "text", "text": "猫 --rs 480p"}],
    })
    task = repo.get_task(r.json()["id"])
    assert task["resolution"] == "720p"
    assert task["extras"]["ark"]["dropped_suffix"] == ["resolution"]
    assert task["prompt"] == "猫"


def test_unknown_suffix_stays_in_prompt(client, auth):
    """判定 4：无法识别的 `--xxx` 不吞，原样留在正文里。"""
    r = client.post(CREATE, headers=auth, json={
        "model": "视频生成",
        "content": [{"type": "text", "text": "猫 --foo bar"}],
    })
    task = repo.get_task(r.json()["id"])
    assert task["prompt"] == "猫 --foo bar"


def test_unsupported_suffix_is_loud(client, auth):
    """`--cf` 是方舟合法后缀，但本部署没实现 camera_fixed → 与结构化字段同样 400。"""
    r = client.post(CREATE, headers=auth, json={
        "model": "视频生成",
        "content": [{"type": "text", "text": "猫 --cf true"}],
    })
    assert r.status_code == 400
    assert r.json()["error"]["warnings"] == ["camera_fixed"]


def test_duration_and_resolution_are_not_silently_clamped(client, auth):
    r = _create(client, auth, duration=20)           # mini 上限 15s
    assert r.status_code == 400
    assert r.json()["error"]["param"] == "duration"

    r = _create(client, auth, model="视频2.5快速", resolution="1080p")
    assert r.status_code == 400
    assert r.json()["error"]["param"] == "resolution"

    r = _create(client, auth, ratio="adaptive")
    assert r.status_code == 400
    assert r.json()["error"]["param"] == "ratio"


def test_happywan_accepts_longer_duration(client, auth):
    r = _create(client, auth, model="happywan", duration=20)
    assert r.status_code == 200
    task = repo.get_task(r.json()["id"])
    assert task["extras"]["video"]["duration_s"] == 20


def test_reference_caps_and_model_support(client, auth):
    refs = [{"type": "image_url",
             "image_url": {"url": f"https://a/{i}.png"},
             "role": "reference_image"} for i in range(10)]
    r = _create(client, auth, content=[{"type": "text", "text": "猫"}] + refs)
    assert r.status_code == 400                  # mini 上限 9 张
    assert "最多 9 张" in r.json()["error"]["message"]

    r = _create(client, auth, model="视频1.0", content=[
        {"type": "text", "text": "猫"},
        {"type": "image_url", "image_url": {"url": "https://a/1.png"},
         "role": "reference_image"},
    ])
    assert r.status_code == 400
    assert "不支持参考图" in r.json()["error"]["message"]


def test_poll_queued_has_no_content_or_error(client, auth):
    r = _create(client, auth)
    tid = r.json()["id"]

    got = client.get(f"{CREATE}/{tid}", headers=auth).json()
    assert got["id"] == tid
    assert got["status"] == "queued"
    assert got["model"] == "视频生成"
    assert "content" not in got and "error" not in got


def test_safety_identifier_is_echoed(client, auth):
    r = _create(client, auth, safety_identifier="user-hash-42")
    tid = r.json()["id"]
    got = client.get(f"{CREATE}/{tid}", headers=auth).json()
    assert got["safety_identifier"] == "user-hash-42"


def test_poll_succeeded_returns_video_url(client, auth):
    r = _create(client, auth)
    tid = r.json()["id"]
    repo.finish_task(tid, images=[{
        "type": "video", "url": "https://cdn/x.mp4", "format": "mp4",
        "width": 1280, "height": 720, "duration": 5, "fps": 24,
    }], forecast=24)

    got = client.get(f"{CREATE}/{tid}", headers=auth).json()
    assert got["status"] == "succeeded"
    assert got["content"]["video_url"] == "https://cdn/x.mp4"
    assert got["duration"] == 5
    assert got["resolution"] == "720p"
    assert got["ratio"] == "16:9"
    assert got["framespersecond"] == 24
    # skill §2.3：终态参数回显要齐；这四个是本部署的确定常量
    assert got["output_format"] == "mp4"
    assert got["service_tier"] == "default"
    assert got["priority"] == 0
    assert got["seed"] == -1
    assert got["draft"] is False
    assert "generate_audio" not in got      # 音轨由上游决定，不编
    assert "error" not in got


def test_poll_failed_maps_error_code(client, auth):
    r = _create(client, auth)
    tid = r.json()["id"]
    repo.mark_task_failed(tid, "内容审核未通过", "content")

    got = client.get(f"{CREATE}/{tid}", headers=auth).json()
    assert got["status"] == "failed"
    assert got["error"]["code"].startswith("OutputVideoSensitiveContentDetected")
    assert got["error"]["message"] == "内容审核未通过"
    assert got["error"]["type"] == "BadRequest"


def test_timeout_maps_to_expired(client, auth):
    r = _create(client, auth)
    tid = r.json()["id"]
    repo.mark_task_failed(tid, "任务超时（上游未在预算内完成）", "timeout")
    assert client.get(f"{CREATE}/{tid}", headers=auth).json()["status"] == "expired"


def test_poll_is_credential_bound(client, auth):
    r = _create(client, auth)
    tid = r.json()["id"]
    other = repo.create_key("另一个 Key")
    headers = {"Authorization": f"Bearer {other}"}
    assert client.get(f"{CREATE}/{tid}", headers=headers).status_code == 404
    # 图片任务也不能从这个视频端点查
    assert client.get(f"{CREATE}/no-such-task", headers=auth).status_code == 404
