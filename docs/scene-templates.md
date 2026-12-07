# 场景模板与 scene_spec 契约

> 2026-12-05 规划更新：三维工作台与后续场景生产路径采用**受信场景模板 +
> 数据型 scene_spec**；任意模型 HTML 保留为受控研发能力，不是生产默认。
> 相关：[路线图](roadmap.md) · [开发调试指南](development.md) · [架构](architecture.md)

## 1. 为什么是模板而不是任意生成 HTML

| | 任意生成 HTML | 场景模板 + scene_spec |
|---|---|---|
| 交互/诊断 | 依赖模型逐页实现契约，漏项即静默失败 | 受信模板代码保证拾取/联动/爆炸与标记 |
| 可验证性 | 只能靠整屏像素差异 | 运行时标记 + 屏幕像素双重证据，可离线回归 |
| 安全边界 | 设备执行任意模型代码，行为与内容难以约束 | 设备执行受信代码 + 数据，spec 严格校验 |
| 场景扩展 | 每次重新生成整页 | 新场景 = 新模板 + 新 spec |

模板只解决**场景类**表达：三维装置、部件、联动面板、遥测/时间线、爆炸
布局。图表、文档等非场景富页面继续走 `page_draft.html`。

## 2. 运行链路

```
模型决策 ── scene_spec ──> validate_scene_spec() ──> build_scene_page_html()
                                                        │ 受信运行时 JS + spec(JSON)
                                                        ▼
                                            page-<run_id> 制品（单文件 HTML）
                                                        │
PageView src ◄── /artifacts/page-<run>/v<N> ────────────┘
        │
        └─ 页面内 `await import('../threejs-engine/v<N>')`（锁定引擎，唯一外部依赖）
```

- 模板运行时与 spec 内联进同一页面制品：制品哈希覆盖二者，修改轮天然
  产生新内容；引擎仍是独立的版本化锁定制品。
- spec 以 JSON 嵌入脚本前转义 `<` / U+2028 / U+2029；引擎 import 只接受
  http(s) 或制品相对 URL，拒绝引号/空白/控制字符。
- 页面制品上限 512 KiB，spec 上限 256 KiB。

## 3. scene_spec（数据型）

实现：`shu/src/xuanji_shu/web_runtime/threejs/scene_template.py`。

模板的纯数据资产随包发布并与代码分离：`template.json`（身份、schema/默认/
示例文件名、逻辑引擎声明）、`scene_spec.schema.json`（注入 envelope 的
schema）、`default_spec.json`（参考实例）、`examples/industrial-ops.json`
（机房运维示例，经 `load_example()` 读取，不自动注入 envelope）。schema 只约束模型输出；本地
`validate_scene_spec()` 仍是安全边界。引擎声明只含 id/artifact_id/revision/
features，不含 import URL——import 说明符由已发布制品引用在运行时解析。

顶层字段：

| 字段 | 说明 |
|---|---|
| `title` / `style` | 标题；`console`（青色全息）或 `schematic`（琥珀蓝图） |
| `selected` / `initiallyExploded` | 初始选中部件；初始是否爆炸 |
| `parts[]` | 可拾取部件：`id`、`label`、`geometry`、`position`、`color`，可选 `rotation`、`emissive`、`metalness`、`roughness`、`opacity`、`wireframe`、`unlit`、`additive`、`fixed`、`explode`、`labelOffset` |
| `panels.parts` | 每个部件的 `status` + `metrics[{label,value,unit}]` + 可选 `telemetrySeed` |
| `panels.timeline` | 事件时间线 `[{tag,text}]` |
| `explode.factor` | 爆炸位移系数 |
| `decorations` | 可选网格/粒子/地面环/线框壳 |

几何元语：`box / cylinder / cone / sphere / icosahedron / torus / tube`。
校验严格拒绝未知字段、重复 id、非法颜色、非有限数值、控制字符、超限
数量（≤48 部件、≤12 时间线事件、≤8 地面环）以及任何 `html/script/url`
之类的代码字段。**spec 只允许数据，永不被执行。**

爆炸位移：未提供 `explode` 时按部件相对场景中心的径向方向移动；`fixed`
与贴地部件（`position.y < 0.01`）保持不动。

## 4. 页面运行时契约

- 拖动旋转、滚轮/双指缩放、点击拾取与高亮、联动面板、爆炸切换（由
  `pointerup` 驱动；Cog kiosk 下合成 `click` 不可靠），空闲不跑定时动画。
- 采集参数：`?style=`、`?sel=`、`?explode=`、`?debug=1`（状态栏回显最近
  指针/按键事件）。
- 机器可读标记：页面同时 `console.log` 并 `postMessage` 给壳；壳只接受
  当前 PageView iframe 发来的、匹配固定白名单语法的短标记，写入
  `/run/xuanji/diagnostics.json` 的 `page_markers`（带单调 `marker_seq`）。
  Cog/WPE 下 iframe console 不落 `/tmp/cog.log`，因此以壳中继为准。

| 标记 | 语义 |
|---|---|
| `XUANJI_PAGE_READY` | 首帧渲染完成 |
| `XUANJI_PICK:<id>` | 指针点击拾取到部件（先于 PANEL） |
| `XUANJI_PANEL:<id>` | 该部件的联动面板完成渲染 |
| `XUANJI_PART:<id>:<x>,<y>` | 部件在页面视口内的投影坐标（首帧上报，供 e2e 稳定点选） |
| `XUANJI_EXPLODE:0\|1` | 首帧与每次爆炸切换后的状态 |
| `XUANJI_CONTROL:explode:<x>,<y>,<w>,<h>` | 爆炸控件在 iframe 视口内的矩形 |

e2e 用 shell 诊断里的 `page_view_bounds`（PageView iframe 内容盒）把页面
坐标映射到屏幕坐标后注入点击，并用 `page_markers` 中 `marker_seq` 大于
本轮游标的标记作为运行时证据。PageView 作为业务树根时 shell 进入全屏
页面模式（无壳层边框/留白）；模板按 `XUANJI_PART` 上报的部件投影坐标
点选，初始爆炸或任意布局都能稳定命中。

- 面板数值与曲线目前来自 spec 静态值和 `telemetrySeed` 的**本地模拟**，不是
  实时采集。采集值进入页面的订阅、宿主中继与 `scene_spec` 数据绑定是待实现
  方案，见[页面实时数据链路（草案）](page-data-feed.md)。

## 5. 生成通道

- 仅当 `allowed_tools` 含 `page.render` 且引擎制品可发布时，envelope 注入
  `page_template`（`name/version/spec_schema/example_spec`）与
  `page_engine`。
- `example_spec` 是参考实例（既有能量核心工作台），**不是固定模板**：
  请求相同时模型会贴近其部件结构、标签、相对位置、配色与面板布局；同一
  场景类别的不同装置/布局则由模型改写部件数量、几何、位置、配色、面板与
  时间线。模板运行时不包含任何具体装置逻辑，只执行数据。
- 模型优先输出 `scene_spec`；本地校验失败回退 `page_draft.html`，再失败
  回退纯文本。模型证据日志记录 `page_kind: scene|html|none`（不记内容）。
- 离线模式：命中工作台命令关键词时发布默认 spec 的模板页（修改类请求
  使用 `initiallyExploded + 异常部件` 变体），无需模型即可回归整条交互
  链路。

## 6. 模板扩展点与部署边界

- 模板通过 `TEMPLATES` 注册表/配置接入：身份与纯数据资产由 `template.json`
  声明（name/version/schema/default_spec/逻辑引擎），新增场景模板 = manifest
  + schema + 参考 spec + 运行时构建函数，不需要改动 shu core；后续可迁移为
  独立版本化制品。
- **跨场景示例（同一模板）**：`web_runtime/threejs/examples/industrial-ops.json`
  通过 `scene_template.load_example("industrial-ops")` 读取
  描述机房运维诊断（两排机柜、UPS、精密空调、桥架、冷却管路、红色异常
  机柜、负载/温度/功耗/告警面板与告警时间线）。经验证：同一
  `assembly-workbench` 模板可直接渲染并在端侧完成拾取/联动/爆炸验收。
- **自动取景**：模板按部件包围球自动调整相机距离（参考能量场景保持原
  距离），机房等广域装配体不会被裁切。
- 设备只执行受信模板代码 + 数据型 spec。任意模型 HTML 仅作为受控研发
  能力保留，不作为生产默认。
- 生成提示词、场景模板与评测资产作为独立数据资产维护，不混入 shu core
  的代码路径（见[路线图](roadmap.md)）。
- 生成配置（Profile）、生成契约与页面制品的生命周期边界——包括 provenance
  旁路记录、Profile 不可原地编辑、以及被页面引用的引擎版本不参与配额回收
  ——见[枢参考架构 §3.4.2](shu-deployment-reference.md#342-生成配置生成契约与页面制品的生命周期)。
- A2UI、`Scene3D` 宿主组件与视频/overlay 的分层与边界见
  [显示组合架构（草案）](display-composition.md)。

## 7. 非目标（当前阶段）

- 通用场景编辑器/DSL、多模板自动选择、模板授权/计费。
- 用模板替代所有富页面生成；非场景页面仍走 `page_draft.html`。
- 模板内的任意第三方脚本或外部资源。
