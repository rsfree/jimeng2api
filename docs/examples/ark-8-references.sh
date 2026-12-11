#!/usr/bin/env bash
# 方舟视频协议：8 张参考图的创建请求（脱敏示例）。
#
#   export KEY=sk-你的网关Key
#   export URL1=https://.../ref-1.png ... URL8=https://.../ref-8.png
#   bash docs/examples/ark-8-references.sh
#
# 8 张图都标 reference_image；模型 `视频生成`（Seedance 2.0 mini）上限是 9 图。
# 参考图按数组顺序命名为「图1」…「图8」，prompt 里用这个名字指代。
# 创建响应只有 {"id": "..."}；用 GET 同一个路径轮询。
set -euo pipefail

: "${KEY:?请先 export KEY=你的网关 Key}"

BASE="${BASE:-https://jimengcn.1task.cn}"

# 换成你自己的 8 个公网图片地址（http/https；也支持 data:image/ 与内部 tos-）
URL1="${URL1:-https://your-cdn.example/ref-1.png}"
URL2="${URL2:-https://your-cdn.example/ref-2.png}"
URL3="${URL3:-https://your-cdn.example/ref-3.png}"
URL4="${URL4:-https://your-cdn.example/ref-4.png}"
URL5="${URL5:-https://your-cdn.example/ref-5.png}"
URL6="${URL6:-https://your-cdn.example/ref-6.png}"
URL7="${URL7:-https://your-cdn.example/ref-7.png}"
URL8="${URL8:-https://your-cdn.example/ref-8.png}"

curl -sS "$BASE/v1/contents/generations/tasks" \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d @- <<JSON
{
  "model": "视频生成",
  "content": [
    {"type":"text","text":"把图1到图8中的主体自然排成两排，保持各自外观，纯白背景，镜头缓慢推近"},
    {"type":"image_url","image_url":{"url":"$URL1"},"role":"reference_image"},
    {"type":"image_url","image_url":{"url":"$URL2"},"role":"reference_image"},
    {"type":"image_url","image_url":{"url":"$URL3"},"role":"reference_image"},
    {"type":"image_url","image_url":{"url":"$URL4"},"role":"reference_image"},
    {"type":"image_url","image_url":{"url":"$URL5"},"role":"reference_image"},
    {"type":"image_url","image_url":{"url":"$URL6"},"role":"reference_image"},
    {"type":"image_url","image_url":{"url":"$URL7"},"role":"reference_image"},
    {"type":"image_url","image_url":{"url":"$URL8"},"role":"reference_image"}
  ],
  "resolution": "720p",
  "ratio": "1:1",
  "duration": 4
}
JSON

# 响应示例：{"id":"6cb0bac5-..."}
# 轮询：
#   curl -sS "$BASE/v1/contents/generations/tasks/$ID" \
#     -H "Authorization: Bearer $KEY"
