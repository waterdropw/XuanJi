"""e2e 宿主↔容器环境变量契约。

``scripts/e2e-shu.sh`` 在宿主运行，driver 在 ``xuanji-build`` 容器内运行；
配置经白名单 + 兜底透传拼进 ``env`` 命令行传入容器。若 driver 新读了一个
环境变量而脚本没有转发，driver 会**静默回退内置默认值**——曾导致
``SHU_WORKBENCH_REQUEST`` 未透传、模型照默认请求生成能量核心而非请求
场景（2026-12-07）。本契约锁定两条约定，让这类问题在本地单测即红，
不必跑数分钟 e2e 才发现：

1. driver 只读 ``SHU_`` 前缀环境变量（模型凭据等宿主秘密不入容器）；
2. ``e2e-shu.sh`` 保留 ``SHU_*`` 兜底自动透传，且位于显式白名单之后
   （白名单负责 ``/work``、``/output`` 等容器内路径翻译，兜底不得覆盖）。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DRIVER = ROOT / "scripts/e2e-shu-driver.py"
SHELL = ROOT / "scripts/e2e-shu.sh"

# e2e-shu.sh 兜底循环中用于枚举宿主 SHU_* 变量的 sed 表达式。
FALLBACK_SED = r"s/^\(SHU_[A-Za-z0-9_]*\)=.*/\1/p"


def _read(path: Path) -> str:
    assert path.is_file(), f"missing expected script: {path}"
    return path.read_text(encoding="utf-8")


def test_driver_reads_only_shu_prefixed_env_vars():
    src = _read(DRIVER)
    names = set(re.findall(
        r"environ(?:\.get)?\(\s*['\"]([A-Za-z0-9_]+)['\"]", src))
    shu = {name for name in names if name.startswith("SHU_")}
    assert shu, "driver should read SHU_* configuration variables"
    others = names - shu
    assert not others, (
        "driver reads non-SHU_ env vars; they will never reach the "
        f"container: {sorted(others)}")


def test_e2e_shell_keeps_shu_autoforward_fallback():
    src = _read(SHELL)
    assert FALLBACK_SED in src, (
        "e2e-shu.sh lost the SHU_* autoforward fallback; new driver env "
        "vars would silently fall back to built-in defaults")
    # 兜底循环必须先于最终 driver 命令拼装，且在显式白名单之后：
    # 白名单负责路径翻译（SHU_ARTIFACTS/SHU_DB_PATH 等映射为容器内路径），
    # 兜底只补充未转发键，不得覆盖翻译结果。
    fallback_at = src.index(FALLBACK_SED)
    assemble_at = src.index("DRIVER_COMMAND+='python3 /work/scripts/e2e-shu-driver.py'")
    assert fallback_at < assemble_at
    explicit_first = src.index('for variable in SHU_QEMU_ACCEL')
    assert explicit_first < fallback_at
