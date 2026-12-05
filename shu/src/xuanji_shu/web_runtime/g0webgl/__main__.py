"""G0 探针收集器 CLI：python -m xuanji_shu.web_runtime.g0webgl"""

from __future__ import annotations

import argparse
from pathlib import Path

from .collector import run


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m xuanji_shu.web_runtime.g0webgl",
        description="托管 G0 WebGL 探针页并收集端侧探测报告（默认仅绑定 loopback）",
    )
    parser.add_argument("--host", default="127.0.0.1",
                        help="监听地址（默认 127.0.0.1；QEMU guest 经 10.0.2.2 可达）")
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--out", default="output/g0-probe",
                        help="报告输出目录（默认 output/g0-probe）")
    args = parser.parse_args()
    run(args.host, args.port, Path(args.out))


if __name__ == "__main__":
    main()
