"""Per-user, filesystem-safe project workspaces for FyLith AI.

This module deliberately manages files only. It does not execute user code inside
the Discord bot process; running untrusted build scripts requires a separate sandbox.
"""
from io import BytesIO
from pathlib import Path, PurePosixPath
import re
import zipfile

WORKSPACE_ROOT = Path(__import__("os").getenv("AI_WORKSPACE_ROOT", str(Path(__import__("os").getenv("DATA_DIR", "data")) / "ai-workspaces"))).resolve()
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_PROJECT_BYTES = 25 * 1024 * 1024
MAX_FILES = 150


class WorkspaceError(ValueError):
    """A workspace request violates a documented limit or path rule."""


def _project_slug(name: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "").strip()).strip(".-_").lower()
    if not value or value in {".", ".."} or len(value) > 48:
        raise WorkspaceError("Project names must contain 1-48 letters, numbers, dots, underscores, or hyphens.")
    return value


def _user_root(user_id: int) -> Path:
    return (WORKSPACE_ROOT / str(int(user_id))).resolve()


def _project_root(user_id: int, project: str, create: bool = False) -> Path:
    root = _user_root(user_id)
    path = (root / _project_slug(project)).resolve()
    if not path.is_relative_to(root):
        raise WorkspaceError("Invalid project path.")
    if create:
        path.mkdir(parents=True, exist_ok=True)
    elif not path.is_dir():
        raise WorkspaceError("Project not found. Create it first with /ai workspace create.")
    return path


def _safe_file_path(project_root: Path, relative_path: str) -> Path:
    raw = (relative_path or "").replace("\\", "/").strip()
    pure = PurePosixPath(raw)
    if not raw or pure.is_absolute() or any(part in ("", ".", "..") for part in pure.parts):
        raise WorkspaceError("Use a safe relative file path, for example src/main.py.")
    path = (project_root.joinpath(*pure.parts)).resolve()
    if not path.is_relative_to(project_root):
        raise WorkspaceError("That path is outside this project.")
    return path


def list_projects(user_id: int) -> list[str]:
    root = _user_root(user_id)
    if not root.exists():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.is_symlink())


def create_project(user_id: int, project: str) -> str:
    path = _project_root(user_id, project, create=True)
    return path.name


def list_files(user_id: int, project: str) -> list[str]:
    root = _project_root(user_id, project)
    return sorted(
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() and not p.is_symlink()
    )


def _project_size(root: Path) -> int:
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file() and not p.is_symlink())


def write_file(user_id: int, project: str, relative_path: str, data: bytes) -> int:
    if len(data) > MAX_FILE_BYTES:
        raise WorkspaceError("Files are limited to 2 MB each.")
    root = _project_root(user_id, project)
    target = _safe_file_path(root, relative_path)
    if not target.exists() and len(list_files(user_id, project)) >= MAX_FILES:
        raise WorkspaceError("A project can contain at most 150 files.")
    old_size = target.stat().st_size if target.is_file() else 0
    if _project_size(root) - old_size + len(data) > MAX_PROJECT_BYTES:
        raise WorkspaceError("A project is limited to 25 MB total.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return len(data)


def read_file(user_id: int, project: str, relative_path: str) -> bytes:
    root = _project_root(user_id, project)
    target = _safe_file_path(root, relative_path)
    if not target.is_file() or target.is_symlink():
        raise WorkspaceError("File not found.")
    if target.stat().st_size > MAX_FILE_BYTES:
        raise WorkspaceError("This file exceeds the 2 MB read limit.")
    return target.read_bytes()


def delete_file(user_id: int, project: str, relative_path: str) -> bool:
    root = _project_root(user_id, project)
    target = _safe_file_path(root, relative_path)
    if not target.is_file() or target.is_symlink():
        return False
    target.unlink()
    parent = target.parent
    while parent != root:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent
    return True


def search_files(user_id: int, project: str, query: str, limit: int = 20) -> list[dict]:
    """Search UTF-8 project files without reading unbounded or binary content."""
    needle = (query or "").strip().casefold()
    if not needle:
        raise WorkspaceError("Enter text to search for.")
    if len(needle) > 200:
        raise WorkspaceError("Search text is limited to 200 characters.")
    root = _project_root(user_id, project)
    results = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for line_number, line in enumerate(text.splitlines(), start=1):
            if needle in line.casefold():
                results.append({
                    "path": path.relative_to(root).as_posix(),
                    "line": line_number,
                    "text": line[:500],
                })
                if len(results) >= max(1, min(int(limit), 50)):
                    return results
    return results


def move_file(user_id: int, project: str, source_path: str, target_path: str) -> dict:
    """Move or rename a file inside the same project; never overwrite a destination."""
    root = _project_root(user_id, project)
    source = _safe_file_path(root, source_path)
    target = _safe_file_path(root, target_path)
    if not source.is_file() or source.is_symlink():
        raise WorkspaceError("Source file not found.")
    if target.exists():
        raise WorkspaceError("The destination already exists; no files were overwritten.")
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)
    parent = source.parent
    while parent != root:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent
    return {
        "source": source_path,
        "target": target.relative_to(root).as_posix(),
    }


def export_project(user_id: int, project: str) -> BytesIO:
    root = _project_root(user_id, project)
    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in root.rglob("*"):
            if path.is_file() and not path.is_symlink():
                archive.write(path, path.relative_to(root).as_posix())
    output.seek(0)
    return output


def ai_workspace_tool(user_id: int, project: str, tool_name: str, arguments: dict) -> dict:
    """Dispatch a narrowly scoped AI file operation inside one owned project."""
    if not isinstance(arguments, dict):
        raise WorkspaceError("Tool arguments must be an object.")
    if tool_name == "workspace_list_files":
        return {"files": list_files(user_id, project)}
    if tool_name == "workspace_read_file":
        path = str(arguments.get("path", ""))
        data = read_file(user_id, project, path)
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            return {"path": path, "binary": True, "bytes": len(data), "content": "Binary file; use project export to download it."}
        return {"path": path, "content": content[:16000], "truncated": len(content) > 16000}
    if tool_name == "workspace_write_file":
        path = str(arguments.get("path", ""))
        content = arguments.get("content")
        if not isinstance(content, str):
            raise WorkspaceError("File content must be text.")
        size = write_file(user_id, project, path, content.encode("utf-8"))
        return {"path": path, "bytes_written": size}
    if tool_name == "workspace_delete_file":
        path = str(arguments.get("path", ""))
        return {"path": path, "deleted": delete_file(user_id, project, path)}
    if tool_name == "workspace_search_files":
        query = str(arguments.get("query", ""))
        return {"matches": search_files(user_id, project, query)}
    if tool_name == "workspace_move_file":
        source = str(arguments.get("source_path", ""))
        target = str(arguments.get("target_path", ""))
        return move_file(user_id, project, source, target)
    raise WorkspaceError("Unknown workspace tool.")
