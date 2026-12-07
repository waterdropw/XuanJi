# Generation Lab（生成侧开发调试工作台）

> 2026-12-06：原 `scripts/prompt_lab.py` 单文件工具已重构为
> `shu/src/xuanji_shu/lab/` 包。**定位是本地开发调试工作台，不是生产控制面。**
> 生产 profile 的发布、灰度与回滚应走独立发布链路
> （见[枢参考架构 §3.4.2](shu-deployment-reference.md#342-生成配置生成契约与页面制品的生命周期)）。

## 1. 定位与边界

| | Generation Lab | 生产控制面（未建设） |
|---|---|---|
| 使用者 | 生成侧开发者/调试者 | 发布与运维 |
| 运行位置 | 本机 loopback | 受控服务 |
| 制品库 | 独立 `xuanji-artifacts-lab/` | 枢生产制品库 |
| 权限 | 本地 token；不持有生产凭证 | RBAC/审计/审批 |
| 产物 | draft、运行记录、QEMU 日志 | profile 发布、灰度、回滚 |

Lab 不写生产 profile、不直接写生产制品库；它的产物是 draft 和证据，
发布是另一步。

## 2. 启动

```bash
# 脚本入口（开发仓库）
uv run --project shu python scripts/prompt_lab.py --port 8080

# 或安装后的 console script
uv run --project shu xuanji-lab --port 8080
```

参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `--host` | `127.0.0.1` | 非 loopback 需要 `XUANJI_LAB_ALLOW_REMOTE=1` + `XUANJI_LAB_TOKEN` |
| `--port` | `8080` | 同时用于 provider 发布回环地址 |
| `--artifact-dir` | `xuanji-artifacts-lab` | 开发制品库、运行历史与 provenance |
| `--qemu-base-url` | `http://10.0.2.2:<port>` | QEMU guest 可达的制品地址 |

## 3. 能力

- **Profile 浏览**：列出随包 profile，查看名称/描述/内容哈希，一键把
  `system.md` 加载到编辑器；未编辑时直接使用所选 profile pin。
- **Prompt lint**：检查 `{components}` 占位符与 `component`、`page_draft`、
  `page_engine`、`page_template`、`scene_spec` 等协议关键词，并估算 token。
  只是提示，不替代运行时校验。
- **生产同构生成**：provider → `POST /v1/artifacts` → `/artifacts/<id>/v<N>`；
  页面里的 `../threejs-engine/vN` 与生产解析一致。
- **沙箱预览**：生成页在 `sandbox="allow-scripts allow-pointer-lock"` 的
  iframe 中渲染，无 `allow-same-origin`，读不到 Lab 的 token 和密钥输入。
- **运行历史**：SQLite 记录 prompt、system prompt、profile pin、模型、延迟、
  outcome/page_kind/降级原因、制品引用与 provenance 摘要；点击可回填。
- **provenance**：provider 写入 `<artifact-dir>/provenance.jsonl`，Lab 按
  `run_id` 合并到运行记录。
- **QEMU 验证**：把当前制品发送到 `make e2e-shu`，返回 job id、日志路径与
  状态；同一时间只允许一个任务。
- **Spec 编辑器**：对 `scene_spec` 做可视化检查与草稿编辑（见下节）。

## 4. Spec 编辑器（scene_spec 可视化）

界面上方切换到「Spec 编辑器」：

```
┌──────────────┬──────────────────────────┬────────────────────┐
│ 来源/部件树   │ 沙箱 3D 预览              │ 属性检查器          │
│ default      │ 点击部件选中              │ 几何/位置/颜色       │
│ examples     │ 拖动旋转 / 缩放            │ 材质/标记           │
│ drafts       │ 应用后重建页面制品         │ 面板 status/metrics │
│ 时间线        │                          │ 完整 JSON（高级）    │
└──────────────┴──────────────────────────┴────────────────────┘
```

- 来源：随包 `default`、模板示例（如 `industrial-ops`）、以及 Lab 草稿。
- 编辑：部件增删/复制、几何类型与常用参数、位置/颜色/材质/标记、
  `status`/`metrics`、时间线；完整 JSON 作为高级回退。
- 预览：draft JSON → `validate_scene_spec` → `build_scene_page_html` →
  发布 `spec-<name>` 制品 → 沙箱 iframe；点击部件经页面
  `XUANJI_PICK:<id>` 标记回传并选中。
- 保存：草稿写入 `<artifact-dir>/specs/<name>.json`，与随包示例分离；
  支持导出 JSON。草稿名限小写字母/数字/连字符，且不能占用 `default`
  或示例名。
- 边界：这是现有 `assembly-workbench` 模板的 **spec 检查器/草稿编辑器**，
  不是通用场景 DSL/编辑器；模板运行时是受信代码，不在浏览器内可视化编辑。

## 5. 安全模型

- 所有 `/api/*` 请求要求 `X-Lab-Token`（每次启动生成，嵌入页面）。
- 非 loopback 绑定默认拒绝；显式开启后仍要求固定 `XUANJI_LAB_TOKEN`。
- 生成页 iframe 无 same-origin；API Key/Auth Token 只存在于 Lab 页面，
  不进入预览 origin，不写入运行历史，不进入日志。
- `/v1/artifacts` 是 provider 的发布契约：拒绝带 `Origin` 的浏览器请求，
  只接受服务端发布；制品内容在 Lab origin 内公开并带 CORS，供沙箱页面
  import 锁定引擎。
- 生成失败只返回异常类名，不把提示词、URL 或密钥回显给客户端。
- 预览是开发用途：制品内容对同机可见，不要把 Lab 暴露到不可信网络。

## 6. 与生产发布的关系

```
Lab draft（profile 提示词/模板/spec 调优）
   → 运行历史 + provenance + QEMU 证据
   → 评审/CI
   → 发布新 profile 版本（manifest + 内容哈希）
   → 枢侧按 XUANJI_GEN_PROFILE 固定版本运行
```

Lab 不提供发布按钮；多版本/A-B/热更新仍等第二个真实 profile 出现后再建设。

## 7. 尚未实现

- 批量评测集、确定性回放/录制、多模型并排与 token/成本统计。
- 把模型生成的 `scene_spec` 直接捕获进编辑器（当前 provider 不暴露原始
  spec；需要调试钩子或制品内嵌 JSON 解析）。
- 模板 manifest 表单、制品版本 diff、截图与 `page_markers` 联动。
- 用户/权限/评审/审批（属于生产控制面，不放进 Lab）。
- 页面实时数据链路（见[草案](page-data-feed.md)）。

## 8. 关联文档

- [场景模板与 scene_spec](scene-templates.md)
- [枢参考架构 §3.4.2](shu-deployment-reference.md#342-生成配置生成契约与页面制品的生命周期)
- [开发调试指南](development.md)
- [页面实时数据链路（草案）](page-data-feed.md)
- [显示组合架构（草案）](display-composition.md)
