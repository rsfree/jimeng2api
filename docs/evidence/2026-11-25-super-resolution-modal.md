# 智能超清弹窗的真实请求（2026-11-25 11:27 UTC+8 抓取）

## 结论

**即梦 Web 端「AI 工具 → 智能超清」弹窗，走的就是 `aigc_draft/generate` 的 `pro_hd` ability。**
与网关的 `jimeng-pro-hd` 是同一条链路、同一套草稿结构 —— 不存在独立的「同步超分接口」被这个 UI 使用。

`metrics_extra.tool_entry.modal_tool_key = "super_resolution"` 只是**前端埋点标识**，
不代表请求打到 `/mweb/v1/super_resolution`。

## 抓取方式

Playwright 打开首页 → 「AI 工具」→ 用 React props 触发卡片 `onClick`（卡片在隐藏轮播轨道里，
坐标点击无效）→ `set_input_files` 上传 1024² PNG → 点「生成」时 `route.abort()` 拦截（零计费）。

## 请求

`POST /mweb/v1/aigc_draft/generate`

```json
{
  "extend": {"workspace_id": 25021979891212},
  "submit_id": "4604dc83-…",
  "metrics_extra": "{\"sceneOptions\":\"[{\\\"type\\\":\\\"image\\\",\\\"scene\\\":\\\"ImageProHD\\\",\\\"proHDResolutionType\\\":\\\"2k\\\"}]\",\"tool_entry\":{\"modal_tool_key\":\"super_resolution\",\"item_code\":\"23142474280460\",\"panel_key\":\"home_banner_default_experiment\"},\"enterFrom\":\"ai_feature_banner\"}",
  "draft_content": "{\"type\":\"draft\",\"min_version\":\"3.2.8\",\"min_features\":[\"AIGC_GenerateType_ProHD\"],\"version\":\"3.3.40\",\"component_list\":[{\"type\":\"image_base_component\",\"generate_type\":\"pro_hd\",\"abilities\":{\"pro_hd\":{\"resolution_type\":\"2k\",\"hd_scene_type\":\"auto\",\"original_image_strength\":0.65,\"detail_strength\":0.5,\"postedit_param\":{\"generate_type\":35,\"origin_image\":{\"image_uri\":\"tos-cn-i-tb4s082cfz/…\",\"width\":1024,\"height\":1024}}}}}]}",
  "http_common_info": {"aid": 513695}
}
```

三个对得上网关实现的细节：

| 字段 | 值 | 网关 `jimeng-pro-hd` |
|---|---|---|
| `generate_type` | `pro_hd` | 一致 |
| `postedit_param.generate_type` | `35` | 一致（`gen_type=35`） |
| 强度参数 | `original_image_strength=0.65`、`detail_strength=0.5`、`hd_scene_type=auto` | 一致（`PROHD_DEFAULTS`） |
| `resolution_type` | `2k` | 一致（`resolutions[0]`） |

## `/mweb/v1/super_resolution` 的探测结论

这个端点**存在但不是给这个 UI 用的**：

| 事实 | 证据 |
|---|---|
| 存在 | `POST` 返回 200 + `ret=1000`（同批 `image/super_resolution`、`upscale`、`image_process` 全部 404） |
| 只接受 POST | `GET` 返回 404 |
| 不是 protobuf | `Content-Type: application/x-protobuf` + 空 body 仍返回 JSON 的 `ret=1000` |
| 无子路径 | `/generate`、`/submit`、`/create`、`/query` 等全 404 |
| **不在前端调用链** | 175 个 JS chunk 全量下载，148 个 `/mweb/v1/*` 字面量里**没有它**；搜 `super_resolution` 的 27 处命中全是枚举/proto 定义 |
| 参数无解 | 28 组结构全部 `ret=1000`：`image_uri_list` / `image_uri` / `uris` / `origin_image`（对象）/ `postedit_param` / `src` / `images` / `imageUri`（camelCase）/ `tool_key` / `modal_tool_key` / `resolution_type` / `scene` |

判定：**遗留端点或非图片超分用途（如 App 端视频超分），不接入。**
以后不要重复挖它 —— 前端不调用，参数无从取证。
