#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针：即梦 scene=1（VOD）上传通道 —— 只做 Apply，不上传字节、不扣费。"""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx

from app.config import settings
from app.upstream.client import JimengClient
from app.upstream.upload import aws4_sign

VIDEO = "/tmp/test3s.mp4"


def main() -> None:
    sid = sqlite3.connect("data/jimeng2api.db").execute(
        "select sessionid from accounts where id=1").fetchone()[0]
    c = JimengClient(sid, base=settings.base_url, origin=settings.site_origin,
                     aid=settings.aid, da_version=settings.da_version,
                     web_version=settings.web_version, appvr=settings.appvr,
                     pf=settings.pf, app_sdk_version=settings.app_sdk_version,
                     ua=settings.user_agent, timeout=30)
    tok = c.upload_token(scene=1)
    print("token:", {k: tok.get(k) for k in ("space_name", "upload_domain", "region")})
    size = Path(VIDEO).stat().st_size
    host = tok.get("upload_domain") or "vod.bytedanceapi.com"

    for version, action in (("2023-01-01", "ApplyUploadInfo"),
                            ("2021-01-01", "ApplyUploadInfo"),
                            ("2020-11-19", "ApplyUploadInfo")):
        for extra in ({}, {"FileType": "mp4"}):
            query = {"Action": action, "Version": version,
                     "SpaceName": tok["space_name"], "FileSize": str(size)} | extra
            headers = aws4_sign(
                method="GET", host=host, path="/", query=query,
                access_key=tok["access_key_id"],
                secret_key=tok["secret_access_key"],
                session_token=tok["session_token"], payload=b"",
                signed_headers=("host", "x-amz-date", "x-amz-security-token"),
                region=tok.get("region") or "cn-north-1", service="vod")
            url = f"https://{host}/?" + "&".join(f"{k}={v}" for k, v in query.items())
            try:
                r = httpx.get(url, headers=headers, timeout=20)
                body = r.text[:400]
                print(f"[{version} {extra}] HTTP {r.status_code} {body}")
                if r.status_code == 200 and "UploadAddress" in body:
                    print("HIT", version, extra)
                    return
            except Exception as exc:  # noqa: BLE001
                print(f"[{version} {extra}] ERR {type(exc).__name__} {exc}")
    c.close()


if __name__ == "__main__":
    main()
