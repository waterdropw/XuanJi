"""G2 三维分析工作台参考页（场景模板 + 默认 spec）。

这是 :mod:`scene_template` 的第一个消费者：参考页用**内置默认规格**
（能量核心 / 立柱 / 管路 / 顶盖）渲染受信模板运行时，作为 G0 采集与
交互/视觉契约的样张。生成通道使用同一运行时，只是把 spec 换成模型
生成的数据（见 ``model_provider`` 的 scene_spec 路径）。

两种明显不同的场景组织（``?style=``）：

* ``console``：青色全息控制台，面板分列两侧；
* ``schematic``：琥珀色蓝图示意图，遥测带在底部、默认线框更强。

采集/自动化参数（运行时同时提供机器可读标记）：

* ``?style=console|schematic``  视觉风格；
* ``?sel=<part-id>``            预选部件（core/base/pylon-a/pipe-1/...）；
* ``?explode=1``                初始为爆炸视图；
* ``?debug=1``                  状态栏回显最近一次指针/按键事件（采集排查）；
* ``?spin=0``                   兼容既有采集约定（本页本就静止）。

页面只允许两个外部资源：``engine_url`` / ``renderer_url`` 分别指向锁定
three.js 引擎与 A2UI 渲染器制品的精确版本 URL（场景结构以内嵌编译 wire
经页面侧官方 MessageProcessor 校验后投影，页面本身不消费 spec）。
"""

from __future__ import annotations

from . import scene_template

WORKBENCH_ARTIFACT_ID = "threejs-workbench"


def workbench_page_html(engine_url: str, renderer_url: str) -> str:
    if not engine_url.startswith(("http://", "https://")):
        raise ValueError("engine_url must be an http(s) URL")
    if not renderer_url.startswith(("http://", "https://")):
        raise ValueError("renderer_url must be an http(s) URL")
    return scene_template.build_scene_page_html(engine_url, renderer_url,
                                                scene_template.DEFAULT_SPEC)
