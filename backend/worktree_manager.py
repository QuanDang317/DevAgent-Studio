import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple


def _build_git_env() -> Dict[str, str]:
    """Build a subprocess env for git that is resilient to torn GIT_CONFIG_* variables."""
    env = dict(os.environ)
    key_lookup = {k.upper(): k for k in env} if os.name == "nt" else {k: k for k in env}
    if "GIT_TERMINAL_PROMPT" not in key_lookup:
        env["GIT_TERMINAL_PROMPT"] = "0"

    count_key = key_lookup.get("GIT_CONFIG_COUNT")
    if count_key is not None:
        raw_count = env.get(count_key, "").strip()
        valid_config = False
        if raw_count.isascii() and raw_count.isdigit():
            count = int(raw_count)
            if count <= 1000:
                valid_config = True
                for i in range(count):
                    k_name = f"GIT_CONFIG_KEY_{i}"
                    v_name = f"GIT_CONFIG_VALUE_{i}"
                    k_actual = key_lookup.get(k_name)
                    v_actual = key_lookup.get(v_name)
                    if k_actual is None or v_actual is None or not env.get(k_actual, "").strip():
                        valid_config = False
                        break
        if not valid_config:
            for k in list(env.keys()):
                ku = k.upper() if os.name == "nt" else k
                if (
                    ku == "GIT_CONFIG_COUNT"
                    or ku.startswith("GIT_CONFIG_KEY_")
                    or ku.startswith("GIT_CONFIG_VALUE_")
                ):
                    env.pop(k, None)
    return env


def _run_git(cwd: Path, args: List[str], timeout: int = 25) -> Tuple[int, str, str]:
    proc = subprocess.run(
        ["git", "-c", "core.quotePath=false", *args],
        cwd=str(cwd),
        env=_build_git_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return proc.returncode, proc.stdout, proc.stderr


def is_git_repo(workspace: Path) -> bool:
    ws = workspace.resolve()
    if not ws.exists():
        return False
    code, out, _ = _run_git(ws, ["rev-parse", "--is-inside-work-tree"])
    return code == 0 and out.strip().lower() == "true"


def get_git_root(workspace: Path) -> Optional[Path]:
    ws = workspace.resolve()
    if not ws.exists():
        return None
    code, out, _ = _run_git(ws, ["rev-parse", "--show-toplevel"])
    if code == 0 and out.strip():
        return Path(out.strip()).resolve()
    return None


def _resolve_repo_root(workspace: Path, wt: Path) -> Path:
    """Resolve the originating Git repo root from the worktree itself (survives workspace switching)."""
    if wt.exists():
        code, common_dir, _ = _run_git(wt, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
        if code != 0 or not common_dir.strip():
            code, common_dir, _ = _run_git(wt, ["rev-parse", "--git-common-dir"])
        if code == 0 and common_dir.strip():
            cpath = Path(common_dir.strip())
            if not cpath.is_absolute():
                cpath = (wt / cpath).resolve()
            else:
                cpath = cpath.resolve()
            if cpath.name == ".git":
                return cpath.parent
    return get_git_root(workspace.resolve()) or workspace.resolve()


def get_current_branch(workspace: Path) -> str:
    ws = workspace.resolve()
    code, out, _ = _run_git(ws, ["rev-parse", "--abbrev-ref", "HEAD"])
    if code == 0 and out.strip():
        name = out.strip()
        if name == "HEAD":
            sc, sha, _ = _run_git(ws, ["rev-parse", "--short", "HEAD"])
            return f"detached@{sha.strip()}" if sc == 0 and sha.strip() else "HEAD"
        return name
    return "main"


def has_commits(workspace: Path) -> bool:
    code, _, _ = _run_git(workspace.resolve(), ["rev-parse", "--verify", "HEAD"])
    return code == 0


def init_git_repo(workspace: Path) -> Dict[str, Any]:
    """Initialize a Git repo with an initial commit so Worktrees can branch off cleanly."""
    ws = workspace.resolve()
    if not is_git_repo(ws):
        code, _, err = _run_git(ws, ["init", "-b", "main"])
        if code != 0:
            # Fallback for older git
            _run_git(ws, ["init"])
    _ensure_exclude_worktrees(ws)
    if not has_commits(ws):
        readme = ws / "README.md"
        if not readme.exists():
            readme.write_text("# Workspace Project\n", encoding="utf-8")
        _run_git(ws, ["add", "."])
        code, _, err = _run_git(
            ws,
            [
                "-c",
                "user.name=Crew Studio",
                "-c",
                "user.email=crew@local.studio",
                "commit",
                "-m",
                "chore: initial workspace snapshot",
            ],
        )
        if code != 0 and "nothing to commit" not in err.lower():
            raise RuntimeError(f"Không thể tạo commit khởi tạo Git: {err}")
    return {
        "is_git": True,
        "root": str(get_git_root(ws) or ws),
        "branch": get_current_branch(ws),
    }


def _ensure_exclude_worktrees(repo_root: Path) -> None:
    exclude = repo_root / ".git" / "info" / "exclude"
    try:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if ".crew-worktrees/" not in existing:
            with exclude.open("a", encoding="utf-8") as f:
                if existing and not existing.endswith("\n"):
                    f.write("\n")
                f.write(".crew-worktrees/\n")
    except OSError:
        pass


def create_run_worktree(workspace: Path, run_id: str) -> Dict[str, Any]:
    """Create an isolated git branch + worktree for a specific Run."""
    ws = workspace.resolve()
    if not is_git_repo(ws):
        raise ValueError("Thư mục dự án hiện tại chưa phải Git repo. Hãy bấm 'Khởi tạo Git' trước.")
    repo_root = get_git_root(ws) or ws
    if not has_commits(repo_root):
        init_git_repo(repo_root)

    _ensure_exclude_worktrees(repo_root)
    short_id = run_id.replace("-", "")[:8]
    branch_name = f"crew/run-{short_id}"
    wt_base = repo_root / ".crew-worktrees"
    wt_base.mkdir(parents=True, exist_ok=True)
    wt_path = (wt_base / f"run-{short_id}").resolve()

    if wt_path.exists():
        shutil.rmtree(wt_path, ignore_errors=True)
        _run_git(repo_root, ["worktree", "prune"])

    base_branch = get_current_branch(repo_root)
    code, _, err = _run_git(repo_root, ["worktree", "add", "-b", branch_name, str(wt_path), "HEAD"])
    if code != 0:
        raise RuntimeError(f"Không thể tạo Git Worktree: {err.strip()}")

    return {
        "repo_root": str(repo_root),
        "base_branch": base_branch,
        "branch_name": branch_name,
        "worktree_path": str(wt_path),
    }


def get_worktree_diff(worktree_path: str, branch_name: str = "") -> Dict[str, Any]:
    """Return changed files, summary stats, and unified diff (including newly created untracked files)."""
    wt = Path(worktree_path).resolve()
    if not wt.exists():
        return {
            "exists": False,
            "branch_name": branch_name,
            "files": [],
            "stat": "",
            "diff": "",
            "has_changes": False,
        }

    code, status_out, _ = _run_git(wt, ["status", "--porcelain"])
    files: List[Dict[str, str]] = []
    untracked_paths: List[str] = []

    if code == 0:
        for line in status_out.splitlines():
            if not line.strip():
                continue
            xy = line[:2]
            rel_path = line[3:].strip().strip('"')
            if xy == "??":
                kind = "added"
                untracked_paths.append(rel_path)
            elif "D" in xy:
                kind = "deleted"
            elif "A" in xy:
                kind = "added"
            elif "R" in xy:
                kind = "renamed"
            else:
                kind = "modified"
            files.append({"status": kind, "code": xy.strip() or "M", "path": rel_path})

    _, stat_out, _ = _run_git(wt, ["diff", "HEAD", "--stat"])
    _, diff_out, _ = _run_git(wt, ["diff", "HEAD"])

    # Also build pseudo-diff blocks for untracked new files so the reviewer sees every new line
    untracked_diffs: List[str] = []
    for rel in untracked_paths[:20]:
        fp = (wt / rel).resolve()
        if fp.is_relative_to(wt) and fp.is_file() and fp.stat().st_size <= 200_000:
            try:
                text = fp.read_text(encoding="utf-8", errors="replace")
                lines = text.splitlines()
                body = "\n".join(f"+{ln}" for ln in lines[:400])
                if len(lines) > 400:
                    body += f"\n+... ({len(lines) - 400} dòng nữa)"
                untracked_diffs.append(f"diff --git a/{rel} b/{rel}\nnew file\n--- /dev/null\n+++ b/{rel}\n{body}")
            except OSError:
                pass

    full_diff = "\n\n".join(part for part in [diff_out.strip(), "\n\n".join(untracked_diffs)] if part)
    if len(full_diff) > 120_000:
        full_diff = full_diff[:120_000] + "\n... [diff đã được rút gọn vì quá dài]"

    repo_root = _resolve_repo_root(wt, wt)
    base_branch = get_current_branch(repo_root)
    _, base_sha_out, _ = _run_git(repo_root, ["rev-parse", "HEAD"])
    base_sha = base_sha_out.strip()
    diff_digest = _compute_worktree_state_digest(wt)

    return {
        "exists": True,
        "branch_name": branch_name,
        "worktree_path": str(wt),
        "base_branch": base_branch,
        "base_sha": base_sha,
        "diff_digest": diff_digest,
        "files": files,
        "stat": stat_out.strip(),
        "diff": full_diff,
        "has_changes": len(files) > 0 or bool(full_diff.strip()),
    }


def _compute_worktree_state_digest(wt: Path) -> str:
    """Compute a deterministic SHA-256 fingerprint of tracked + untracked state in a worktree."""
    h = hashlib.sha256()
    _, head_out, _ = _run_git(wt, ["rev-parse", "HEAD"])
    h.update(f"HEAD:{head_out.strip()}\n".encode("utf-8"))
    _, st_out, _ = _run_git(wt, ["status", "--porcelain", "-uall"])
    h.update(st_out.encode("utf-8", errors="replace"))
    _, diff_out, _ = _run_git(wt, ["diff", "HEAD"])
    h.update(diff_out.encode("utf-8", errors="replace"))
    for line in sorted(st_out.splitlines()):
        if len(line) >= 4 and line[:2] == "??":
            rel = line[3:].strip().strip('"')
            fp = (wt / rel).resolve()
            if fp.is_relative_to(wt.resolve()) and fp.is_file():
                try:
                    h.update(f"UNTRACKED:{rel}:".encode("utf-8"))
                    h.update(fp.read_bytes())
                except OSError:
                    pass
    return h.hexdigest()[:16]


def merge_run_worktree(
    workspace: Path,
    worktree_path: str,
    branch_name: str,
    commit_message: str = "feat: apply approved AI run changes",
    expected_base_sha: Optional[str] = None,
    expected_diff_digest: Optional[str] = None,
) -> Dict[str, Any]:
    """Commit worktree changes, merge safely into base repo (aborting cleanly on conflict), then cleanup."""
    wt = Path(worktree_path).resolve()
    if not wt.exists():
        raise FileNotFoundError("Worktree không còn tồn tại.")
    repo_root = _resolve_repo_root(workspace, wt)

    if expected_base_sha:
        _, cur_base_out, _ = _run_git(repo_root, ["rev-parse", "HEAD"])
        cur_base_sha = cur_base_out.strip()
        if cur_base_sha != expected_base_sha.strip():
            raise RuntimeError(
                f"Nhánh đích đã thay đổi kể từ lần xem diff (dự kiến {expected_base_sha[:8]}, hiện tại {cur_base_sha[:8]}). Hãy xem lại Diff Review trước khi merge."
            )

    if expected_diff_digest:
        cur_digest = _compute_worktree_state_digest(wt)
        if cur_digest != expected_diff_digest.strip():
            raise RuntimeError(
                "Nội dung Worktree đã thay đổi kể từ lần xem diff. Hãy tải lại Diff Review để xác nhận trước khi merge."
            )

    # Ensure base repo working tree is clean before merging
    _, root_st, _ = _run_git(repo_root, ["status", "--porcelain"])
    if root_st.strip():
        raise RuntimeError(
            "Thư mục dự án chính đang có thay đổi chưa commit. Hãy commit hoặc stash trước khi merge Worktree."
        )

    # 1. Stage & commit any changes inside the isolated worktree
    _run_git(wt, ["add", "-A"])
    _, st, _ = _run_git(wt, ["status", "--porcelain"])
    if st.strip():
        code, _, err = _run_git(
            wt,
            [
                "-c",
                "user.name=Crew Studio",
                "-c",
                "user.email=crew@local.studio",
                "commit",
                "-m",
                commit_message,
            ],
        )
        if code != 0:
            raise RuntimeError(f"Lỗi commit trong worktree: {err.strip()}")

    # 2. Merge into base repo branch
    base_branch = get_current_branch(repo_root)
    if base_branch == "HEAD" or base_branch.startswith("detached@"):
        raise RuntimeError("Repo chính đang ở trạng thái detached HEAD. Hãy checkout một nhánh trước khi merge.")
    code, merge_out, merge_err = _run_git(
        repo_root,
        [
            "-c",
            "user.name=Crew Studio",
            "-c",
            "user.email=crew@local.studio",
            "merge",
            "--no-ff",
            branch_name,
            "-m",
            f"Merge {branch_name}: {commit_message}",
        ],
    )
    if code != 0:
        # Abort failed merge immediately so user's main workspace stays completely clean
        _run_git(repo_root, ["merge", "--abort"])
        raise RuntimeError(
            f"Xung đột khi merge nhánh '{branch_name}' vào '{base_branch}'. Đã hủy merge an toàn để bảo vệ code chính.\nChi tiết: {(merge_err or merge_out).strip()[:300]}"
        )

    # 3. Clean up worktree & temporary branch (never fall back to recursive shutil.rmtree)
    if _is_safe_managed_worktree(repo_root, wt):
        _run_git(repo_root, ["worktree", "remove", "--force", str(wt)])
    _run_git(repo_root, ["worktree", "prune"])
    if branch_name and branch_name.startswith("crew/run-"):
        _run_git(repo_root, ["branch", "-d", branch_name])

    return {
        "ok": True,
        "merged_into": base_branch,
        "branch": branch_name,
        "message": f"Đã merge thành công nhánh {branch_name} vào {base_branch}.",
    }


def _list_registered_secondary_worktrees(repo_root: Path) -> Set[Path]:
    """Return resolved paths of registered secondary git worktrees (excluding the main worktree)."""
    code, out, _ = _run_git(repo_root, ["worktree", "list", "--porcelain"])
    if code != 0:
        return set()
    entries: List[Path] = []
    for line in out.splitlines():
        if line.startswith("worktree "):
            raw = line[len("worktree ") :].strip()
            if raw:
                try:
                    entries.append(Path(raw).resolve())
                except OSError:
                    continue
    # The first entry in `git worktree list --porcelain` is always the main worktree
    return set(entries[1:]) if len(entries) > 1 else set()


def _is_safe_managed_worktree(repo_root: Path, wt: Path) -> bool:
    """Verify wt is strictly a managed secondary worktree inside <repo_root>/.crew-worktrees/run-*."""
    try:
        repo_res = repo_root.resolve()
        wt_res = wt.resolve()
        cwd_res = Path.cwd().resolve()
    except OSError:
        return False

    if wt_res == repo_res or wt_res == cwd_res:
        return False

    managed_root = (repo_res / ".crew-worktrees").resolve()
    if wt_res.parent != managed_root or not wt_res.name.startswith("run-"):
        return False

    registered = _list_registered_secondary_worktrees(repo_res)
    return wt_res in registered


def discard_run_worktree(workspace: Path, worktree_path: str, branch_name: str) -> Dict[str, Any]:
    """Safely remove an isolated worktree and delete its run branch without risking main workspace/CWD."""
    raw_wt = (worktree_path or "").strip()
    branch_clean = (branch_name or "").strip()

    if raw_wt:
        wt = Path(raw_wt).resolve()
        repo_root = _resolve_repo_root(workspace, wt)
        if not _is_safe_managed_worktree(repo_root, wt):
            # Refuse to touch CWD, main repo, or any unmanaged path
            if wt.exists():
                raise ValueError(
                    "Từ chối gỡ worktree không hợp lệ hoặc không thuộc thư mục '.crew-worktrees/run-*' đã đăng ký."
                )
        else:
            rm_code, _, rm_err = _run_git(repo_root, ["worktree", "remove", "--force", str(wt)])
            if rm_code != 0 and wt.exists():
                raise RuntimeError(
                    f"Git từ chối gỡ worktree '{wt.name}' (đã dừng an toàn, không xóa đệ quy): {rm_err.strip()[:200]}"
                )
    else:
        repo_root = get_git_root(workspace.resolve()) or workspace.resolve()

    if is_git_repo(repo_root):
        _run_git(repo_root, ["worktree", "prune"])
        if branch_clean and branch_clean.startswith("crew/run-"):
            _run_git(repo_root, ["branch", "-D", branch_clean])

    return {"ok": True, "discarded_branch": branch_clean}


_SNAPSHOT_REF_RE = re.compile(r"^refs/crew-snapshots/run-[A-Za-z0-9_-]+$")


def _resolve_git_dir(repo_root: Path) -> Path:
    code, git_dir_out, _ = _run_git(repo_root, ["rev-parse", "--path-format=absolute", "--git-dir"])
    if code != 0 or not git_dir_out.strip():
        code, git_dir_out, _ = _run_git(repo_root, ["rev-parse", "--git-dir"])
    if code == 0 and git_dir_out.strip():
        p = Path(git_dir_out.strip())
        return p.resolve() if p.is_absolute() else (repo_root / p).resolve()
    return (repo_root / ".git").resolve()


def _snapshot_meta_path(repo_root: Path, snapshot_ref: str) -> Path:
    ref_slug = snapshot_ref.rsplit("/", 1)[-1]
    return _resolve_git_dir(repo_root) / "crew-snapshots" / f"{ref_slug}.json"


def _list_untracked_files(repo_root: Path) -> List[str]:
    code, out, _ = _run_git(repo_root, ["status", "--porcelain", "-uall"])
    if code != 0:
        return []
    untracked: List[str] = []
    for line in out.splitlines():
        if len(line) >= 4 and line[:2] == "??":
            rel = line[3:].strip().strip('"').replace("\\", "/")
            if not rel:
                continue
            if (
                rel == ".crew-worktrees"
                or rel.startswith(".crew-worktrees/")
                or rel == ".git"
                or rel.startswith(".git/")
            ):
                continue
            untracked.append(rel)
    return untracked


def _load_pre_existing_untracked(
    repo_root: Path, snapshot_ref: str, strict: bool = False
) -> Optional[Set[str]]:
    meta_path = _snapshot_meta_path(repo_root, snapshot_ref)
    if not meta_path.exists():
        if strict:
            raise RuntimeError(
                f"Thiếu file metadata baseline của snapshot '{snapshot_ref}'. Đã dừng rollback để bảo vệ các file untracked hiện có."
            )
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("snapshot_ref") != snapshot_ref:
            raise ValueError("Metadata snapshot không khớp ref.")
        items = data.get("pre_existing_untracked")
        if not isinstance(items, list):
            raise ValueError("Trường pre_existing_untracked không hợp lệ.")
        return {str(p).replace("\\", "/") for p in items if isinstance(p, str) and p}
    except (OSError, ValueError, TypeError) as exc:
        if strict:
            raise RuntimeError(
                f"Metadata baseline của snapshot '{snapshot_ref}' bị hỏng ({exc}). Đã dừng rollback để bảo vệ dữ liệu."
            ) from exc
        return None


def _build_untracked_pseudo_diffs(repo_root: Path, rel_paths: List[str]) -> List[str]:
    diffs: List[str] = []
    root_resolved = repo_root.resolve()
    for rel in rel_paths[:20]:
        fp = (root_resolved / rel).resolve()
        if fp.is_relative_to(root_resolved) and fp.is_file() and fp.stat().st_size <= 200_000:
            try:
                text = fp.read_text(encoding="utf-8", errors="replace")
                lines = text.splitlines()
                body = "\n".join(f"+{ln}" for ln in lines[:400])
                if len(lines) > 400:
                    body += f"\n+... ({len(lines) - 400} dòng nữa)"
                diffs.append(
                    f"diff --git a/{rel} b/{rel}\nnew file\n--- /dev/null\n+++ b/{rel}\n{body}"
                )
            except OSError:
                pass
    return diffs


def create_git_snapshot(workspace: Path, run_id: str) -> Dict[str, Any]:
    """Save a non-destructive Git snapshot ref before a direct-workspace run without touching stash."""
    ws = workspace.resolve()
    if not is_git_repo(ws):
        return {"ok": False, "snapshot_ref": "", "reason": "Thư mục không phải Git repository."}

    repo_root = get_git_root(ws) or ws
    if not has_commits(repo_root):
        return {"ok": False, "snapshot_ref": "", "reason": "Git repo chưa có commit nào."}

    _, status_out, _ = _run_git(repo_root, ["status", "--porcelain", "-uall"])
    was_dirty = bool(status_out.strip())
    pre_existing_untracked = _list_untracked_files(repo_root)

    has_tracked_changes = any(
        line.strip() and line[:2] != "??" for line in status_out.splitlines()
    )
    sha = ""
    if has_tracked_changes:
        s_code, stash_out, _ = _run_git(repo_root, ["stash", "create"])
        if s_code == 0 and stash_out.strip():
            sha = stash_out.strip()

    if not sha:
        h_code, head_out, h_err = _run_git(repo_root, ["rev-parse", "HEAD"])
        if h_code != 0 or not head_out.strip():
            return {
                "ok": False,
                "snapshot_ref": "",
                "reason": f"Không thể xác định HEAD commit: {h_err.strip()}",
            }
        sha = head_out.strip()

    short_id = re.sub(r"[^A-Za-z0-9_-]", "", run_id.replace("-", ""))[:8] or "snapshot"
    ref_name = f"refs/crew-snapshots/run-{short_id}"
    u_code, _, u_err = _run_git(repo_root, ["update-ref", ref_name, sha])
    if u_code != 0:
        return {
            "ok": False,
            "snapshot_ref": "",
            "reason": f"Không thể lưu snapshot ref: {u_err.strip()}",
        }

    meta_path = _snapshot_meta_path(repo_root, ref_name)
    meta_payload = json.dumps(
        {
            "snapshot_ref": ref_name,
            "commit_sha": sha,
            "was_dirty": was_dirty,
            "pre_existing_untracked": pre_existing_untracked,
        },
        ensure_ascii=False,
        indent=2,
    )
    try:
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_meta = meta_path.with_suffix(".json.tmp")
        tmp_meta.write_text(meta_payload, encoding="utf-8")
        os.replace(tmp_meta, meta_path)
    except OSError as exc:
        # Never report snapshot ok without an intact baseline metadata file
        _run_git(repo_root, ["update-ref", "-d", ref_name])
        return {
            "ok": False,
            "snapshot_ref": "",
            "reason": f"Không thể ghi metadata baseline của snapshot: {exc}",
        }

    return {
        "ok": True,
        "snapshot_ref": ref_name,
        "commit_sha": sha,
        "was_dirty": was_dirty,
        "message": f"Đã lưu Git Snapshot ({sha[:8]})",
    }


def get_snapshot_diff(workspace: Path, snapshot_ref: str) -> Dict[str, Any]:
    """Compare a saved snapshot ref against the current working tree (including new untracked files)."""
    empty_res: Dict[str, Any] = {
        "exists": False,
        "branch_name": snapshot_ref,
        "files": [],
        "stat": "",
        "diff": "",
        "has_changes": False,
    }
    if not snapshot_ref or not _SNAPSHOT_REF_RE.match(snapshot_ref):
        return empty_res

    ws = workspace.resolve()
    if not is_git_repo(ws):
        return empty_res
    repo_root = get_git_root(ws) or ws

    v_code, _, _ = _run_git(repo_root, ["rev-parse", "--verify", "--quiet", snapshot_ref])
    if v_code != 0:
        return empty_res

    files: List[Dict[str, str]] = []
    seen_paths: Set[str] = set()

    _, ns_out, _ = _run_git(repo_root, ["diff", snapshot_ref, "--name-status"])
    for line in ns_out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        raw_code = parts[0].strip()
        rel_path = parts[-1].strip().strip('"').replace("\\", "/")
        if not rel_path:
            continue
        if raw_code.startswith("D"):
            kind = "deleted"
        elif raw_code.startswith("A"):
            kind = "added"
        elif raw_code.startswith("R"):
            kind = "renamed"
        else:
            kind = "modified"
        files.append({"status": kind, "code": raw_code or "M", "path": rel_path})
        seen_paths.add(rel_path)

    _, stat_out, _ = _run_git(repo_root, ["diff", snapshot_ref, "--stat"])
    _, diff_out, _ = _run_git(repo_root, ["diff", snapshot_ref])

    pre_existing = _load_pre_existing_untracked(repo_root, snapshot_ref, strict=False)
    new_untracked = (
        [p for p in _list_untracked_files(repo_root) if p not in pre_existing and p not in seen_paths]
        if pre_existing is not None
        else []
    )
    for rel in new_untracked:
        files.append({"status": "added", "code": "??", "path": rel})

    untracked_diffs = _build_untracked_pseudo_diffs(repo_root, new_untracked)
    full_diff = "\n\n".join(
        part for part in [diff_out.strip(), "\n\n".join(untracked_diffs)] if part
    )
    if len(full_diff) > 120_000:
        full_diff = full_diff[:120_000] + "\n... [diff đã được rút gọn vì quá dài]"

    return {
        "exists": True,
        "branch_name": snapshot_ref,
        "files": files,
        "stat": stat_out.strip(),
        "diff": full_diff,
        "has_changes": len(files) > 0 or bool(full_diff.strip()),
    }


def rollback_to_snapshot(workspace: Path, snapshot_ref: str) -> Dict[str, Any]:
    """Restore tracked files to snapshot_ref and delete only untracked files created after snapshot."""
    if not snapshot_ref or not _SNAPSHOT_REF_RE.match(snapshot_ref):
        raise ValueError(
            "Snapshot ref không hợp lệ (chỉ chấp nhận ref bắt đầu bằng 'refs/crew-snapshots/run-')."
        )

    ws = workspace.resolve()
    if not is_git_repo(ws):
        raise ValueError("Thư mục dự án không phải Git repository.")
    repo_root = (get_git_root(ws) or ws).resolve()

    v_code, _, _ = _run_git(repo_root, ["rev-parse", "--verify", "--quiet", snapshot_ref])
    if v_code != 0:
        raise ValueError(f"Không tìm thấy Git Snapshot: {snapshot_ref}")

    # Validate baseline metadata BEFORE mutating tracked or untracked files
    pre_existing = _load_pre_existing_untracked(repo_root, snapshot_ref, strict=True)
    assert pre_existing is not None

    _, tree_out, _ = _run_git(repo_root, ["ls-tree", "-r", "--name-only", snapshot_ref])
    snapshot_files = {
        line.strip().strip('"').replace("\\", "/") for line in tree_out.splitlines() if line.strip()
    }

    c_code, _, c_err = _run_git(repo_root, ["checkout", snapshot_ref, "--", "."])
    if c_code != 0:
        raise RuntimeError(f"Không thể khôi phục tracked files từ snapshot: {c_err.strip()}")

    # Unstage any files newly git-added after the snapshot was taken
    _, cached_out, _ = _run_git(repo_root, ["diff", "--cached", "--name-only", snapshot_ref])
    for line in cached_out.splitlines():
        rel = line.strip().strip('"').replace("\\", "/")
        if rel and rel not in snapshot_files:
            _run_git(repo_root, ["rm", "-q", "--cached", "--ignore-unmatch", "--", rel])

    removed_new_files: List[str] = []
    git_dir = (repo_root / ".git").resolve()
    wt_dir = (repo_root / ".crew-worktrees").resolve()

    for rel in _list_untracked_files(repo_root):
        if rel in pre_existing:
            continue
        raw_fp = repo_root / rel
        # Check parent containment without following final symlink so symlink targets are never unlinked
        try:
            parent_res = raw_fp.parent.resolve()
        except OSError:
            continue
        if not parent_res.is_relative_to(repo_root):
            continue
        if parent_res.is_relative_to(git_dir) or parent_res.is_relative_to(wt_dir):
            continue
        if raw_fp.is_symlink():
            # Unlink only the symlink itself, never its target
            try:
                raw_fp.unlink(missing_ok=True)
                removed_new_files.append(rel)
            except OSError:
                pass
            continue
        fp = raw_fp.resolve()
        if not fp.is_relative_to(repo_root):
            continue
        if fp.is_relative_to(git_dir) or fp.is_relative_to(wt_dir):
            continue
        if fp.is_file():
            try:
                fp.unlink(missing_ok=True)
                removed_new_files.append(rel)
                parent = fp.parent
                while parent != repo_root and parent.is_relative_to(repo_root):
                    try:
                        parent.rmdir()
                    except OSError:
                        break
                    parent = parent.parent
            except OSError:
                pass

    return {
        "ok": True,
        "snapshot_ref": snapshot_ref,
        "removed_new_files": removed_new_files,
        "message": f"Đã khôi phục Workspace về Git Snapshot ({len(removed_new_files)} file mới đã được xóa).",
    }
