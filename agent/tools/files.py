"""
jarvis/agent/tools/files.py
────────────────────────────
File system tools for the JARVIS agent.

All tools enforce the allowed_dirs security gate from AgentConfig.
Paths outside the allowlist are rejected before any I/O occurs.

Tools registered here:
  read_file       — read text content of a file
  write_file      — create or overwrite a file
  append_file     — append lines to an existing file
  list_directory  — list files/folders in a directory
  delete_file     — delete a file (requires confirmation)
  find_files      — search for files matching a glob pattern
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import TYPE_CHECKING

from jarvis.agent.tools.registry import tool, ToolResult, ToolStatus

if TYPE_CHECKING:
    pass

# Maximum characters read_file will return (prevents context overload)
_MAX_READ_CHARS = 8_000
# Maximum file size write_file will create without warning (bytes)
_MAX_WRITE_BYTES = 5 * 1024 * 1024  # 5 MB

# ── Security gate ─────────────────────────────────────────────────────────────

_allowed_dirs: list[Path] = []


def configure_allowed_dirs(dirs: list[str]) -> None:
    """Called by AgentCore.__init__ to push the config into this module."""
    global _allowed_dirs
    _allowed_dirs = [Path(d).expanduser().resolve() for d in dirs]


def _check_path(p: Path) -> str | None:
    """
    Return None if the path is within an allowed directory.
    Return an error string if access should be denied.
    """
    resolved = p.expanduser().resolve()

    # Explicit block: never allow .env or private key files
    blocked_names = {".env", "id_rsa", "id_ed25519", "id_ecdsa", ".ssh"}
    if resolved.name in blocked_names or resolved.suffix in {".pem", ".key"}:
        return ToolResult(status=ToolStatus.FAILURE, data=f"Access to '{resolved.name}' is blocked for security reasons.")

    if not _allowed_dirs:
        return None  # No restrictions configured — allow all (dev mode)

    for allowed in _allowed_dirs:
        try:
            resolved.relative_to(allowed)
            return None  # Path is within this allowed dir
        except ValueError:
            continue

    allowed_list = ", ".join(str(d) for d in _allowed_dirs)
    return (
        f"'{resolved}' is outside the allowed directories. "
        f"Allowed: {allowed_list}"
    )


# ── read_file ──────────────────────────────────────────────────────────────────

@tool(
    name        = "read_file",
    description = (
        "Read and return the text content of a file. "
        "Supports .txt, .py, .md, .json, .yaml, .csv, .log, and most text formats. "
        "Binary files are not supported."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Absolute or home-relative path (~/... supported).",
            },
            "start_line": {
                "type": "integer",
                "description": "First line to read (1-indexed). Omit to read from start.",
            },
            "end_line": {
                "type": "integer",
                "description": "Last line to read (inclusive). Omit to read to end.",
            },
        },
        "required": ["path"],
    },
    category = "files",
)
async def read_file(
    path:       str,
    start_line: int | None = None,
    end_line:   int | None = None,
) -> ToolResult:
    p = Path(path).expanduser()
    err = _check_path(p)
    if err:
        return ToolResult(status=ToolStatus.FAILURE, data=err)

    if not p.exists():
        return ToolResult(status=ToolStatus.FAILURE, data=f"File not found: {p}")
    if not p.is_file():
        return ToolResult(status=ToolStatus.SUCCESS, data=f"'{p}' is a directory, not a file.")

    size = p.stat().st_size
    if size > 10 * 1024 * 1024:  # 10 MB hard limit
        return ToolResult(status=ToolStatus.FAILURE, data=f"File is too large to read ({size // 1024**2} MB). Please specify a line range.")

    loop = asyncio.get_running_loop()

    def _read():
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Could not read file: {exc}")

        lines = text.splitlines()
        total = len(lines)

        # Line range slicing
        s = (start_line - 1) if start_line else 0
        e = end_line if end_line else total
        s, e = max(0, s), min(total, e)
        selected = lines[s:e]

        preview = "\n".join(selected)
        if len(preview) > _MAX_READ_CHARS:
            preview = preview[:_MAX_READ_CHARS]
            preview += f"\n\n[...truncated — {len(lines) - e} lines remaining. Use start_line/end_line to read more.]"

        header = f"[{p.name}  {total} lines]"
        if start_line or end_line:
            header += f"  [showing lines {s+1}–{min(e, total)}]"
        return ToolResult(status=ToolStatus.SUCCESS, data=f"{header}\n{preview}")

    return await loop.run_in_executor(None, _read)


# ── write_file ────────────────────────────────────────────────────────────────

@tool(
    name        = "write_file",
    description = (
        "Create or overwrite a text file with the given content. "
        "The parent directory is created automatically if it does not exist. "
        "Use append_file to add to an existing file without overwriting."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Destination path (~/... supported).",
            },
            "content": {
                "type": "string",
                "description": "Text content to write.",
            },
            "encoding": {
                "type": "string",
                "description": "File encoding. Default: utf-8.",
            },
        },
        "required": ["path", "content"],
    },
    requires_confirmation = lambda args: Path(args.get("path", "")).expanduser().exists(),
    category = "files",
)
async def write_file(path: str, content: str, encoding: str = "utf-8") -> ToolResult:
    p = Path(path).expanduser()
    err = _check_path(p)
    if err:
        return ToolResult(status=ToolStatus.FAILURE, data=err)

    if len(content.encode(encoding)) > _MAX_WRITE_BYTES:
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Content exceeds 5 MB write limit. Please write in smaller chunks.")

    loop = asyncio.get_running_loop()

    def _write():
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding=encoding)
            size = p.stat().st_size
            lines = content.count("\n") + 1
            return ToolResult(status=ToolStatus.SUCCESS, data=f"Written to {p}  ({lines} lines, {size} bytes).")
        except Exception as exc:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Could not write file: {exc}")

    return await loop.run_in_executor(None, _write)


# ── append_file ───────────────────────────────────────────────────────────────

@tool(
    name        = "append_file",
    description = "Append text to the end of an existing file without overwriting it.",
    parameters  = {
        "type": "object",
        "properties": {
            "path":    {"type": "string", "description": "File path (~/... supported)."},
            "content": {"type": "string", "description": "Text to append."},
        },
        "required": ["path", "content"],
    },
    category = "files",
)
async def append_file(path: str, content: str) -> ToolResult:
    p = Path(path).expanduser()
    err = _check_path(p)
    if err:
        return ToolResult(status=ToolStatus.FAILURE, data=err)

    loop = asyncio.get_running_loop()

    def _append():
        try:
            with open(p, "a", encoding="utf-8") as fh:
                fh.write(content)
            return ToolResult(status=ToolStatus.SUCCESS, data=f"Appended {len(content)} characters to {p}.")
        except Exception as exc:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Could not append to file: {exc}")

    return await loop.run_in_executor(None, _append)


# ── list_directory ────────────────────────────────────────────────────────────

@tool(
    name        = "list_directory",
    description = (
        "List files and subdirectories inside a directory. "
        "Returns name, type (file/dir), size, and last-modified date."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Directory path (~/... supported). Defaults to ~/Desktop.",
            },
            "pattern": {
                "type": "string",
                "description": "Glob pattern to filter results, e.g. '*.py', '*.txt'.",
            },
            "show_hidden": {
                "type": "boolean",
                "description": "Include hidden files (starting with '.'). Default false.",
            },
        },
        "required": [],
    },
    category = "files",
)
async def list_directory(
    path:        str  = "~/Desktop",
    pattern:     str  = "*",
    show_hidden: bool = False,
) -> ToolResult:
    p = Path(path).expanduser()
    err = _check_path(p)
    if err:
        return ToolResult(status=ToolStatus.FAILURE, data=err)

    if not p.exists():
        return ToolResult(status=ToolStatus.FAILURE, data=f"Directory not found: {p}")
    if not p.is_dir():
        return ToolResult(status=ToolStatus.SUCCESS, data=f"'{p}' is a file, not a directory.")

    loop = asyncio.get_running_loop()

    def _list():
        from datetime import datetime as dt
        entries = []
        for item in sorted(p.glob(pattern)):
            if not show_hidden and item.name.startswith("."):
                continue
            try:
                stat = item.stat()
                size = stat.st_size
                modified = dt.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")
                kind = "DIR " if item.is_dir() else "FILE"
                size_str = f"{size:>10,}" if item.is_file() else "          "
                entries.append(f"{kind}  {size_str}  {modified}  {item.name}")
            except PermissionError:
                entries.append(f"     [permission denied]  {item.name}")

        if not entries:
            return ToolResult(status=ToolStatus.SUCCESS, data=f"No items matching '{pattern}' in {p}.")

        header = f"[{p}]  {len(entries)} item(s)"
        return ToolResult(status=ToolStatus.SUCCESS, data=header + "\n" + "\n".join(entries[:100]))  # cap at 100 items

    return await loop.run_in_executor(None, _list)


# ── delete_file ───────────────────────────────────────────────────────────────

@tool(
    name        = "delete_file",
    description = "Permanently delete a file. This action cannot be undone — confirmation required.",
    parameters  = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path to delete (~/... supported)."}
        },
        "required": ["path"],
    },
    requires_confirmation = True,
    category = "files",
)
async def delete_file(path: str) -> ToolResult:
    p = Path(path).expanduser()
    err = _check_path(p)
    if err:
        return ToolResult(status=ToolStatus.FAILURE, data=err)

    if not p.exists():
        return ToolResult(status=ToolStatus.FAILURE, data=f"File not found: {p}")
    if p.is_dir():
        return ToolResult(status=ToolStatus.SUCCESS, data=f"'{p}' is a directory. Use a shell command to remove directories.")

    loop = asyncio.get_running_loop()

    def _delete():
        try:
            p.unlink()
            return ToolResult(status=ToolStatus.SUCCESS, data=f"Deleted {p}.")
        except Exception as exc:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Could not delete '{p}': {exc}")

    return await loop.run_in_executor(None, _delete)


# ── find_files ─────────────────────────────────────────────────────────────────

@tool(
    name        = "find_files",
    description = (
        "Recursively search for files matching a glob pattern within an allowed directory. "
        "Use to locate files by name, extension, or pattern."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "root": {
                "type": "string",
                "description": "Root directory to search from (~/... supported).",
            },
            "pattern": {
                "type": "string",
                "description": "Glob pattern, e.g. '*.py', 'report_*.xlsx', '**/*.log'.",
            },
            "max_results": {
                "type": "integer",
                "description": "Maximum results to return. Default 20.",
            },
        },
        "required": ["root", "pattern"],
    },
    category = "files",
)
async def find_files(root: str, pattern: str, max_results: int = 20) -> ToolResult:
    p = Path(root).expanduser()
    err = _check_path(p)
    if err:
        return ToolResult(status=ToolStatus.FAILURE, data=err)

    if not p.is_dir():
        return ToolResult(status=ToolStatus.SUCCESS, data=f"'{p}' is not a directory.")

    loop = asyncio.get_running_loop()

    def _find():
        results = []
        try:
            for match in p.rglob(pattern):
                results.append(str(match))
                if len(results) >= max_results:
                    break
        except PermissionError:
            pass

        if not results:
            return ToolResult(status=ToolStatus.SUCCESS, data=f"No files matching '{pattern}' found under {p}.")
        header = f"Found {len(results)} file(s) matching '{pattern}' under {p}:"
        return ToolResult(status=ToolStatus.SUCCESS, data=header + "\n" + "\n".join(results))

    return await loop.run_in_executor(None, _find)
