#!/usr/bin/env python
"""从文件读一段文本，调用 Mem0 add() 写入（方便在 SSH 非交互场景传递中文）。

用法：
    python add_from_file.py /path/to/text.txt [user_id]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import config


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python add_from_file.py <text-file> [user_id]", file=sys.stderr)
        return 2
    text = Path(sys.argv[1]).read_text(encoding="utf-8").strip()
    uid = sys.argv[2] if len(sys.argv) > 2 else config.USER_ID
    memory = config.build_memory()
    result = memory.add(text, user_id=uid)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
