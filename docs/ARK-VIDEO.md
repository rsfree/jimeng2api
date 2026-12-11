# 方舟视频协议出口（`contents/generations/tasks`）

> 状态：**已实现，未部署**（2026-12-10）。契约方向以 skill `video-adapter` 的
> canonical 为准：方舟原生协议就是目标，不是自造的中间格式。
> 旧的 `/v1/images/generations` 视频入口保留，不做破坏性下线。

## 1. 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/v1/contents/generations/tasks` | 创建任务，**只回 `{"id"}`** |
| `GET` | `/v1/contents/generations/tasks/{id}` | 查询任务（六态对象） |
| `POST/GET` | `/api/v3/contents/generations/tasks...` | 同一实现的别名，兼容方舟原生 base URL |

列表 / 取消删除 / 回调**未实现**：路由 404，不返回空列表、不假装接受
`callback_url`（传了就是 400）。

## 2. 创建请求

```bash
curl -s https://jimengcn.1task.cn/v1/contents/generations/tasks \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{
    "model": "视频2.5",
    "content": [{"type":"text","text":"图1 的人物走进图2 的场景"}],
    "resolution": "720p", "ratio": "16:9", "duration": 5
  }'
```

响应（HTTP **200**，不是 201/202）：

```json
{"id": "5f0c…"}
```

### 2.1 `content[].role` 的三类场景（互斥）

| 场景 | 写法 | 落到内部 |
|---|---|---|
| 首帧 | 1 张 `first_frame`，或单图省略 `role` | `image_uris=[url]` |
| 首尾帧 | 两张都显式：`first_frame` + `last_frame` | `image_uris=[first,last]` |
| 全能参考 | 每张都 `reference_image` | `reference=[...]` |

混用（参考图 + 首/尾帧）→ 400 `param=content[].role`；
两张图都省略 role → 400（语义含糊，不猜）。

```json
{
  "model": "视频2.5",
  "content": [
    {"type":"text","text":"让两个主体同框"},
    {"type":"image_url","image_url":{"url":"https://…/a.jpg"},"role":"reference_image"},
    {"type":"image_url","image_url":{"url":"https://…/b.jpg"},"role":"reference_image"}
  ]
}
```

## 3. 支持面（与 canonical 的差异全部显式 400）

| 字段 | 处置 |
|---|---|
| `model` / `content` / `resolution` / `ratio` / `duration` | ✅ 支持；取值按模型能力表校验，**越界 400，不吸附** |
| `seed` | 仅 `-1`（随机）；固定种子未实现 |
| `priority` | 仅 `0`；插队未实现 |
| `service_tier` | 仅 `default`；`flex` 未实现 |
| `output_format` | 仅 `mp4`；`mov` 未实现 |
| `watermark` | ✅ 接收 `true` / `false`（只校验类型）；上游草稿无此入参，产物本身不带水印，`false` 天然满足，`true` 也不会额外加水印 |
| `omni_reference_task_type` | 仅 `auto`；`reference/edit/extend` 未实现 |
| `safety_identifier` | ✅ 接收、落库、查询时回显；不改变生成 |
| `generate_audio` / `frames` / `camera_fixed` / `return_last_frame` / `draft` / `tools` / `execution_expires_after` / `callback_url` | ❌ 400 `InvalidParameter.UnsupportedParameter`，`error.warnings[]` 列出全部未支持项 |
| 未知 vendor extras | ❌ 400：方舟允许透传，但本部署的上游草稿没有对应字段，静默丢等于假能力 |
| `content[].type` | 仅 `text` + `image_url`；`video_url` / `audio_url` / `draft_task` 未实现 |
| `ratio=adaptive` | ❌ 400（网页草稿只认固定比例；静默换比例会改画面与账单） |
| `duration=-1` | ❌ 400（本部署要求明确时长） |

**文本是必需的**：本部署的网页上游草稿要求 prompt，`content` 里至少要有一项
非空 `text`。方舟 canonical 允许「纯图无文」，这里属于部署限制，不是协议规定。

### 3.1 参数双载体（prompt 后缀 = 结构化字段）

方舟允许把参数写在 prompt 末尾，两套写法等价。本部署已归一：

```json
{"content":[{"type":"text","text":"一只猫在奔跑 --rs 480p --rt 3:4 --dur 4"}]}
```

等价于 `{"resolution":"480p","ratio":"3:4","duration":4}`；后缀会从 prompt 里剥离，
**不会出现在画面里**。

| 后缀 | 别名 | 目标字段 |
|---|---|---|
| `--rs` | `--resolution` | `resolution` |
| `--rt` | `--ratio` | `ratio` |
| `--dur` | `--duration` | `duration` |
| `--seed` | — | `seed` |
| `--cf` | `--camerafixed` | `camera_fixed`（本部署未实现 → 400） |
| `--wm` | `--watermark` | `watermark` |

四条判定：

1. 只从 `text` 里剥离，不碰图片 URL；
2. 只在**末尾**逐组回退，遇到第一组不匹配就停 —— 正文里的破折号不会被吃掉；
3. **冲突时结构化字段优先**，被丢弃的后缀记进任务 `extras.ark.dropped_suffix`；
4. 无法识别的 `--xxx`（或值写错，如 `--dur abc`）**不吞**，原样留在 prompt 里。

**2.5 的 30s+ 长视频未接**：官方走独立的 `long_video_input`（30–180s），
与普通 4–15s 不是同一套参数；本部署对 2.5 的 `duration` 上限仍是 15s，
传 30 会 400，不会悄悄降成 15s。

## 4. 查询响应

```json
{
  "id": "5f0c…",
  "model": "视频2.5",
  "status": "succeeded",
  "content": {"video_url": "https://…/x.mp4"},
  "created_at": 1796900000,
  "updated_at": 1796900180,
  "duration": 5,
  "resolution": "720p",
  "ratio": "16:9",
  "framespersecond": 24,
  "output_format": "mp4",
  "service_tier": "default",
  "priority": 0,
  "seed": -1,
  "draft": false,
  "usage": {"credits": 76}
}
```

| 规则 | 实现 |
|---|---|
| `content` | **仅 `succeeded` 存在**；非终态/失败是键缺失，不是 `null` |
| `error` | **仅 `failed` 存在**；成功时键缺失 |
| `usage` | 本部署拿不到上游 token 用量，只回真实积分 `usage.credits`（vendor 扩展），**不编 token** |
| 时长 | 终态回产物实际时长（上游会把 4s 取整成 5s） |
| `model` | 回显客户端原名（别名不换成上游 key） |
| 常量回显 | 终态补 `output_format=mp4` / `service_tier=default` / `priority=0` / `seed=-1` / `draft=false` —— 都是本部署的确定值，不是从上游读的。`generate_audio` **故意不回**：音轨由上游决定，回 true/false 都是编的 |
| `content.video_url` 寿命 | 上游临时地址，约 **24 小时**；本部署**不转存**，过期 404。调用方要在有效期内下载或自行落盘 |

### 4.1 状态映射

| 内部 | 方舟 |
|---|---|
| `queued` / `submitting` | `queued` |
| `running` | `running` |
| `succeeded` | `succeeded` |
| `failed` | `failed` |
| `failed` + `error_kind=timeout` | `expired` |

### 4.2 失败码映射

| 内部 `error_kind` | 方舟 `error.code` | HTTP 语义 |
|---|---|---|
| `content` | `OutputVideoSensitiveContentDetected.PolicyViolation` | 客户端改提示词/素材 |
| `param` | `InvalidParameter` | 客户端改请求 |
| `quota` | `AccountOverdueError` | 服务方额度 |
| `auth` | `AuthenticationError` | 服务方凭证 |
| `rate` | `RateLimitExceeded` | 退避重试 |
| 其它 | `InternalServiceError` + `error.upstream` 原样归因 | 上游故障，不丢原始码 |

查询 `failed` 的任务仍返回 **HTTP 200**（任务对象里带 `error`）——
方舟的 HTTP 码表达「查询是否成功」，不表达「任务是否成功」。

### 4.3 图生视频实测（2026-12-11）

通过本端点、用**公网图片 URL** 作首帧跑通一次：

| 项 | 值 |
|---|---|
| 请求 | `model=视频生成`（2.0 mini）/ `role=first_frame` / 720p / 1:1 / 4s |
| 输入 | `https://q1.qlogo.cn/g?b=qq&nk=10001&s=640`（640×639 JPEG） |
| 网关处理 | 下载 77 KB → 上传 TOS → `first_frame_image` |
| 结果 | `ret=0`，约 4 分钟 `success`；产物 **960×960、4.1s、24fps** |
| 扣费 | **24 积分** |
| 首帧校验 | 抽第 1 帧与输入对比：企鹅、围巾、眼镜、花、船位一致（仅轻微推近） |

说明公网 URL 形态（`http(s)`）可用；`asset://` 仍会被入口 400。

### 4.4 全能参考实测（2026-12-11）—— 强证据

| 项 | 值 |
|---|---|
| 请求 | `视频生成`（2.0 mini）/ 两张 `reference_image` / 720p / 1:1 / 4s |
| 参考 1 | 红圆 + 蓝三角（白底，扁平） |
| 参考 2 | 戴红围巾/眼镜、拿花的企鹅（暖色插画） |
| prompt | 「让图1和图2中的主体自然同框互动，镜头缓慢环绕」——**不含任何主体描述** |
| 结果 | `success`，产物 960×960、4.1s；抽帧同时出现企鹅与红圆/蓝三角 |
| 扣费 | **24 积分** |

因为 prompt 没有写企鹅 / 圆形 / 三角形，产物却同时出现两张参考图的主体，
且被重新组织成同一场景（统一成 3D 风格、镜头环绕）——这不是「照 prompt 画」，
而是 `unified_edit_input.material_list` 的两张参考确实被消费。**全能参考生效。**

边界：只测了 2 张图；9 张（2.0）/ 30 张（2.5）/ 50 张（HappyWan）的上限
是 config 值，未逐档实测。

### 4.5 八张参考图实测（2026-12-11）

| 项 | 值 |
|---|---|
| 请求 | `视频生成`（2.0 mini，上限 9）/ **8 张** `reference_image` / 720p / 1:1 / 4s |
| 参考图 | 8 张 512×512 PNG：彩色数字 1–8（红/橙/黄/绿/青/蓝/紫/品红），白底 |
| prompt | 「把图1到图8中的数字按顺序排成两排，每个数字保持原来的颜色，纯白背景，镜头缓慢推近」——**没有说有哪些数字、什么颜色** |
| 结果 | `success`，产物 960×960、4.1s，扣 **24 积分** |
| 画面 | 上排 **1 2 3 4**，下排 **5 6 7 8**；颜色逐一对上（1 红、2 橙、3 黄、4 绿、5 青、6 蓝、7 紫、8 品红） |

这是比 2 张更强的证据：8 张图**全部**被消费，且顺序与颜色都精确复现。
prompt 只给了排版指令，不可能凭空猜出 1–8 与这组颜色。

边界：8 张已验证；9 张（2.0）是配置上限，未再测；2.5 的 30 张 /
HappyWan 的 50 张未验证。

可直接跑的脱敏脚本：[`docs/examples/ark-8-references.sh`](examples/ark-8-references.sh)
（把 8 个 `URL1…URL8` 换成自己的公网图即可）。

## 5. 与 `video-adapter` skill 的对拍（2026-12-10）

已按 skill 的 canonical 实现并通过其自带校验器：

| 检查 | 结果 |
|---|---|
| `createResponse`（只有 `id`） | ✅ schema OK |
| `videoTask` 的 queued / running / succeeded / failed / expired | ✅ 六个样本全部 schema OK |
| `videoRequest` 的文生 / 首帧 / 首尾帧 / 参考图样本 | ✅ 全部 schema OK |
| 判定顺序 `content → model → 场景互斥 → 取值域` | ✅ 已按此顺序，错误 `param` 指向正确字段 |
| 不支持字段的码 | ✅ `InvalidParameter.UnsupportedParameter` + `warnings[]` |

**未实现 / 有意差异**（不是"忘了"，是这条上游做不到，全部显式 400 或文档化）：

| 项 | 状态 |
|---|---|
| 列表 / 取消删除 / 回调 | 未实现；路由 404，回调参数 400 |
| `video_url` / `audio_url` / `draft_task` 参考 | 未实现（只收 text + image_url） |
| 纯图无文 | 不支持（上游草稿要求 prompt） |
| `generate_audio` / `frames` / `camera_fixed` / `return_last_frame` / `draft` / `tools` / `execution_expires_after` | 未实现，400 |
| `seed≠-1` / `priority≠0` / `service_tier=flex` / `output_format=mov` / `ratio=adaptive` / `duration=-1` | 未实现，400 |
| `usage` token 用量 | 上游网页不返回，只回 `usage.credits`；不编 token |
| **产物转存** | **按部署决定不做**：`content.video_url` 直接回上游临时地址（约 24h），客户端需在有效期内取走；不是缺陷，是这条部署的产品选择 |
| 重复 `POST` 指纹告警 | 未做；客户端重复提交仍会建两个任务（上游无幂等键） |

## 6. 与旧入口的关系

| 入口 | 适合 |
|---|---|
| `/v1/contents/generations/tasks` | 方舟 / Seedance SDK、标准视频客户端（**推荐**） |
| `/v1/images/generations` + `image` / `reference` | 已有调用方、把视频塞进图片任务表的场景（保留） |

两者共用同一个任务队列、同一个账号池、同一套计费对账。
