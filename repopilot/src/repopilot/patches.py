"""Validate narrow unified-diff input before git apply."""
from pathlib import Path, PurePosixPath
import os
import re
import subprocess

class UnsafePatch(ValueError):
    pass

def validate_patch(patch: str):
    if not patch.endswith("\n") or len(patch)>100_000:
        raise UnsafePatch("Patch must be newline-terminated and under 100 KB")
    if any(marker in patch for marker in ("GIT binary patch","Binary files ")):
        raise UnsafePatch("Binary patches forbidden")
    if re.search(r"(?m)^(?:old mode|new mode|deleted file mode|new file mode|rename from|rename to|copy from|copy to|index )",patch):
        raise UnsafePatch("File metadata edits forbidden")
    headers=re.findall(r"(?m)^diff --git a/(.+?) b/(.+?)$",patch)
    if not headers or len(headers)>20:
        raise UnsafePatch("Expected 1-20 git diff headers")
    for a,b in headers:
        p=PurePosixPath(a)
        if a!=b or not a.endswith(".py") or p.is_absolute() or ".." in p.parts or ".git" in p.parts or "\\" in a or a.startswith("-"):
            raise UnsafePatch("Only existing local Python files may be changed")
    sections=re.split(r"(?m)(?=^diff --git )",patch)
    for section in filter(str.strip,sections):
        lines=section.splitlines()
        match=re.fullmatch(r"diff --git a/(.+?) b/(.+?)",lines[0])
        if not match or len(lines)<4:
            raise UnsafePatch("Incomplete unified diff headers")
        old_path=lines[1].split("\t",1)[0]
        new_path=lines[2].split("\t",1)[0]
        if old_path!="--- a/"+match[1] or new_path!="+++ b/"+match[2]:
            raise UnsafePatch("Diff paths must match the declared Python file")
        if not lines[3].startswith("@@ "):
            raise UnsafePatch("Expected a unified diff hunk")

def patch_targets(patch: str) -> list[str]:
    validate_patch(patch)
    return re.findall(r"(?m)^diff --git a/(.+?) b/\1$", patch)


def validate_repair_targets(patch: str) -> None:
    """Application repairs must leave the discovered unittest suite intact."""
    if any(PurePosixPath(name).parts[0] == "tests" for name in patch_targets(patch)):
        raise UnsafePatch("Repair patch cannot change files under tests/")


def git_apply(repo: Path, patch: str, *, check: bool):
    # From a nested worktree, git apply silently skips paths outside its Git
    # prefix. Treat the selected directory as the root of the candidate diff.
    root = repo.resolve()
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(root.parent)}
    return subprocess.run(
        ["git", "apply", *(["--check"] if check else []), "-"],
        input=patch, text=True, cwd=root, env=env, capture_output=True, timeout=10,
    )


def apply_patch(repo:Path,patch:str):
    validate_patch(patch)
    for a,_ in re.findall(r"(?m)^diff --git a/(.+?) b/(.+?)$",patch):
        f=repo/a
        if f.is_symlink() or not f.is_file() or not f.resolve().is_relative_to(repo.resolve()):
            raise UnsafePatch("Patch target not an existing regular file")
    process=git_apply(repo, patch, check=True)
    if process.returncode:
        raise UnsafePatch("git apply --check failed")
    process=git_apply(repo, patch, check=False)
    if process.returncode:
        raise UnsafePatch("git apply failed")
