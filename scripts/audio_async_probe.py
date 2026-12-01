#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""实测：文本朗读（异步）闭环。提交 → 轮询 → 产物。单次预算 ≤10 积分。"""
import json
import sqlite3
import sys
import time

from app import service
from app.config import settings
from app.upstream.client import JimengClient

MODE = (sys.argv[1] if len(sys.argv) > 1 else "tts")
TEXT = "你好，欢迎使用语音合成。"


def client() -> JimengClient:
    sid = sqlite3.connect("data/jimeng2api.db").execute(
        "select sessionid from accounts where id=1").fetchone()[0]
    return JimengClient(
        sid, base=settings.base_url, origin=settings.site_origin,
        aid=settings.aid, da_version=settings.da_version,
        web_version=settings.web_version, appvr=settings.appvr,
        pf=settings.pf, app_sdk_version=settings.app_sdk_version,
        ua=settings.user_agent, timeout=60)


def balance(c) -> str:
    try:
        d = c.credits()
        return json.dumps(d, ensure_ascii=False)[:200]
    except Exception as e:  # noqa: BLE001
        return f"ERR {e}"


def main() -> None:
    c = client()
    print("BEFORE", balance(c))
    task = service.create_audio_task(
        api_key_id=None, model="jimeng-tts", mode=MODE, text=TEXT,
        voice="活泼女声", response_format="mp3", sample_rate=24000,
        speed=1.0, max_seconds=10)
    print("TASK", task["id"], task["mode"], task["model"],
          json.dumps(task.get("extras"), ensure_ascii=False))
    service.submit_task(task)
    tid = task["id"]
    for i in range(60):
        time.sleep(2)
        row = service.repo.get_task(tid)
        st = row["status"]
        print(f"[{i}] {st} {row.get('upstream_status')} {row.get('progress')!r} "
              f"items={len(row.get('images') or [])}")
        if st in ("succeeded", "failed"):
            print(json.dumps(row.get("images"), ensure_ascii=False, indent=1)[:1500])
            print("ERROR", row.get("error"))
            break
    print("AFTER", balance(c))
    c.close()


if __name__ == "__main__":
    main()
