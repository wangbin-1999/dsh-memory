#!/usr/bin/env python
"""Mem0 的 stdio MCP 服务（兼容 mcp 2.x，MCPServer）。

被 DSH / Claude Code / Cursor 等客户端以子进程方式启动：
    python mem0_mcp.py

暴露三个工具：
    search_memories(query, limit, user_id)
    add_memory(text, user_id)
    list_memories(limit, user_id)

注意：stdout 是 JSON-RPC 专用通道，任何调试输出都必须走 stderr。
"""

from __future__ import annotations

import contextlib
import json
import os
import sys

if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

import config

_memory = None


def _memory_instance():
    global _memory
    if _memory is None:
        with contextlib.redirect_stdout(sys.stderr):
            _memory = config.build_memory()
    return _memory


def _quiet(fn, *args, **kwargs):
    """执行时把任何 print 重定向到 stderr，避免污染协议流。"""
    with contextlib.redirect_stdout(sys.stderr):
        return fn(*args, **kwargs)


def _uid(user_id: str) -> str:
    return (user_id or "").strip() or config.USER_ID


def _export_jsonl(m, user_id: str = "") -> int:
    """把当前账号的全部记忆写回 export/memories.jsonl（先写临时文件再原子替换）。"""
    rows = _quiet(m.get_all, filters={"user_id": _uid(user_id)}, top_k=100000)
    items = rows.get("results", []) if isinstance(rows, dict) else rows
    # get_all 返回的是 Qdrant scroll 的原始顺序（按 UUID 排），这里按创建时间从旧到新排
    items = sorted(items, key=lambda it: (str(it.get("created_at") or ""), str(it.get("id") or "")))
    path = config.EXPORT_DIR / "memories.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".jsonl.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False, default=str) + "\n")
    tmp.replace(path)
    return len(items)


def _autosync_export(m, user_id: str = "") -> None:
    """写操作后自动刷新 jsonl 快照；失败只记日志，不影响主结果。"""
    try:
        _export_jsonl(m, user_id)
    except Exception as exc:  # noqa: BLE001
        print(f"[mem0] auto export failed: {exc}", file=sys.stderr)


def build_server():
    try:  # mcp 2.x
        from mcp.server.mcpserver import MCPServer as _Server
    except ImportError:  # mcp 1.x 回退
        from mcp.server.fastmcp import FastMCP as _Server

    server = _Server(
        "mem0",
        instructions=(
            "长时记忆库。回答涉及用户偏好、身份、项目、历史决定的问题之前，"
            "先调用 search_memories；对话中出现长期有效的事实时，调用 add_memory 存一条。"
        ),
    )

    @server.tool()
    def search_memories(query: str, limit: int = 5, user_id: str = "") -> str:
        """Search the user's long-term memories.

        Call this before answering anything about the user's preferences,
        ongoing projects, past decisions, or personal facts.
        """
        m = _memory_instance()
        res = _quiet(m.search, query, filters={"user_id": _uid(user_id)}, top_k=limit)
        return json.dumps(res, ensure_ascii=False, default=str)

    @server.tool()
    def add_memory(text: str, user_id: str = "") -> str:
        """Store one durable fact about the user.

        Keep it to a single short sentence, e.g. "用户偏好 TypeScript".
        Do not store transient task state or anything the user asked to forget.
        """
        m = _memory_instance()
        res = _quiet(m.add, text, user_id=_uid(user_id))
        _autosync_export(m, user_id)
        return json.dumps(res, ensure_ascii=False, default=str)

    @server.tool()
    def list_memories(limit: int = 20, user_id: str = "") -> str:
        """List the most recent memories for the user."""
        m = _memory_instance()
        res = _quiet(m.get_all, filters={"user_id": _uid(user_id)}, top_k=100000)
        items = res.get("results", []) if isinstance(res, dict) else res
        items = sorted(items, key=lambda it: str(it.get("created_at") or ""), reverse=True)[: max(1, limit)]
        return json.dumps({"results": items}, ensure_ascii=False, default=str)

    @server.tool()
    def update_memory(memory_id: str, text: str) -> str:
        """Replace one memory's text in place.

        Use this when a stored fact became outdated and the correction keeps
        the same subject (for example a corrected name or path). Get the id
        from search_memories or list_memories first.
        """
        m = _memory_instance()
        res = _quiet(m.update, memory_id, text=text)
        _autosync_export(m)
        return json.dumps(res, ensure_ascii=False, default=str)

    @server.tool()
    def delete_memory(memory_id: str) -> str:
        """Delete one memory by id.

        Use for facts the user explicitly retracted. Prefer update_memory when
        only the wording or a field changed.
        """
        m = _memory_instance()
        res = _quiet(m.delete, memory_id)
        _autosync_export(m)
        return json.dumps(res, ensure_ascii=False, default=str)

    @server.tool()
    def export_memories(user_id: str = "") -> str:
        """Export every memory to E:\\mem0\\export\\memories.jsonl.

        That file is the text source of truth used when migrating to another
        machine or rebuilding the vector index with a different embedding model.
        """
        m = _memory_instance()
        n = _export_jsonl(m, user_id)
        return json.dumps({"exported": n, "path": str(config.EXPORT_DIR / "memories.jsonl")}, ensure_ascii=False)

    return server


def _run_http(server) -> None:
    """以 streamable-http 方式常驻（给远程客户端用）。

    环境变量：
        MEM0_HTTP_HOST   监听地址，默认 127.0.0.1
        MEM0_HTTP_PORT   端口，默认 8770
        MEM0_HTTP_TOKEN  Bearer 鉴权令牌；绑非回环地址时必须设置
        MEM0_HTTP_PATH   路径，默认 /mcp
    """
    import uvicorn

    host = os.environ.get("MEM0_HTTP_HOST", "127.0.0.1")
    port = int(os.environ.get("MEM0_HTTP_PORT", "8770"))
    token = os.environ.get("MEM0_HTTP_TOKEN", "")
    path = os.environ.get("MEM0_HTTP_PATH", "/mcp")

    if host != "127.0.0.1" and not token:
        print("拒绝启动：绑定非回环地址时必须设置 MEM0_HTTP_TOKEN", file=sys.stderr)
        raise SystemExit(2)

    class BearerAuth:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                headers = dict(scope.get("headers") or [])
                auth = headers.get(b"authorization", b"").decode("latin1")
                if auth != f"Bearer {token}":
                    from starlette.responses import JSONResponse

                    resp = JSONResponse({"error": "unauthorized"}, status_code=401)
                    await resp(scope, receive, send)
                    return
            await self.app(scope, receive, send)

    from mcp.server.transport_security import TransportSecuritySettings

    # DNS rebinding protection：默认只放行本机 Host，跨机访问需要在 MEM0_ALLOWED_HOSTS 里列出来
    allowed = [h.strip() for h in os.environ.get("MEM0_ALLOWED_HOSTS", "").split(",") if h.strip()]
    if not allowed:
        allowed = [f"127.0.0.1:{port}", f"localhost:{port}"]
        if host not in ("127.0.0.1", "localhost", "0.0.0.0"):
            allowed.append(f"{host}:{port}")

    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed,
        allowed_origins=[],
    )

    app = server.streamable_http_app(
        streamable_http_path=path,
        stateless_http=True,
        transport_security=security,
    )
    app.add_middleware(BearerAuth)

    print(f"mem0 MCP streamable-http on http://{host}:{port}{path}", file=sys.stderr)
    uvicorn.run(app, host=host, port=port, log_level="info")


def main() -> None:
    transport = os.environ.get("MEM0_TRANSPORT", "stdio").lower()
    server = build_server()
    if transport in ("http", "streamable-http", "streamable_http"):
        _run_http(server)
    else:
        server.run()


if __name__ == "__main__":
    main()
