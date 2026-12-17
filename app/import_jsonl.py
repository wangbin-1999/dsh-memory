#!/usr/bin/env python
"""把 memories.jsonl 导入当前 Mem0 存储（保留原文，不调用 LLM 抽取）。

用法：
    python import_jsonl.py [jsonl_path]

默认路径是 <MEM0_HOME>/export/memories.jsonl；已存在的同文本记忆会跳过。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import config


def main() -> int:
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else (config.EXPORT_DIR / "memories.jsonl")
    if not src.exists():
        print(f"[FAIL] 找不到 {src}", file=sys.stderr)
        return 1

    memory = config.build_memory()
    rows = memory.get_all(filters={"user_id": config.USER_ID}, top_k=100000)
    items = rows.get("results", []) if isinstance(rows, dict) else rows
    existing = {r.get("memory") for r in items}

    imported = skipped = 0
    for line in src.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        text = item.get("memory") or item.get("data")
        if not text:
            continue
        if text in existing:
            skipped += 1
            continue
        memory.add(text, user_id=config.USER_ID, infer=False)
        existing.add(text)
        imported += 1

    print(f"imported={imported} skipped={skipped} total={len(existing)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
