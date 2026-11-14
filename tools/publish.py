"""Publish PC Hub changes to GitHub with automatic version/build increments."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "pchub" / "__init__.py"
BUILD_TRIGGER_FILES = {
    "main.py", "updater_boot.py", "requirements.txt", "requirements-dev.txt",
    "pyproject.toml", "setup.py", "build/pchub.spec",
}
BUILD_TRIGGER_PREFIXES = ("requirements",)
DEFAULT_REMOTE = "https://github.com/Silvestro07/PcHub.git"


def run_git(*args: str, check: bool = True, capture: bool = False) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", *args], cwd=ROOT, text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,
    )
    if check and result.returncode:
        raise RuntimeError(f"git {' '.join(args)} failed (exit code {result.returncode})")
    return result


def read_versions() -> tuple[str, int]:
    source = VERSION_FILE.read_text(encoding="utf-8")
    version_match = re.search(r'^VERSION\s*=\s*"(\d+)\.(\d+)\.(\d+)"\s*$', source, re.M)
    build_match = re.search(r"^BUILD_LEVEL\s*=\s*(\d+)\s*$", source, re.M)
    if not version_match or not build_match:
        raise RuntimeError("Could not read VERSION/BUILD_LEVEL from pchub/__init__.py")
    version = ".".join(version_match.groups())
    return version, int(build_match.group(1))


def bump_versions(changed_paths: list[str]) -> tuple[str, str, bool]:
    source = VERSION_FILE.read_text(encoding="utf-8")
    old_version, old_build = read_versions()
    major, minor, patch = map(int, old_version.split("."))
    new_version = f"{major}.{minor}.{patch + 1}"
    source, count = re.subn(
        r'(^VERSION\s*=\s*")\d+\.\d+\.\d+("\s*$)',
        rf"\g<1>{new_version}\2", source, count=1, flags=re.M,
    )
    if count != 1:
        raise RuntimeError("Could not update VERSION in pchub/__init__.py")

    needs_new_build = any(
        path in BUILD_TRIGGER_FILES or
        any(Path(path).name.lower().startswith(prefix) for prefix in BUILD_TRIGGER_PREFIXES)
        for path in changed_paths
    )
    new_build = old_build + (1 if needs_new_build else 0)
    if needs_new_build:
        source, count = re.subn(
            r"(^BUILD_LEVEL\s*=\s*)\d+(\s*$)",
            rf"\g<1>{new_build}\2", source, count=1, flags=re.M,
        )
        if count != 1:
            raise RuntimeError("Could not update BUILD_LEVEL in pchub/__init__.py")
    VERSION_FILE.write_text(source, encoding="utf-8")
    return old_version, new_version, needs_new_build


def main() -> int:
    # ZIP downloads do not contain .git metadata. Bootstrap Git in-place so the
    # user can publish directly from an extracted project folder. Fetching and
    # resetting only the index establishes origin/main as the comparison base;
    # it does NOT overwrite the user's working files.
    if not (ROOT / ".git").exists():
        print("\n[0/5] This folder has no Git metadata. Connecting it to the project repository...")
        run_git("init", "-b", "main")

    # `git remote get-url origin` writes an error message to stderr when the
    # remote does not exist. Because this helper merges stderr into stdout,
    # checking only whether stdout is empty incorrectly treats that error as
    # an actual remote URL. Check the exit status as well, then create origin.
    origin_result = run_git(
        "remote", "get-url", "origin", check=False, capture=True
    )
    origin = origin_result.stdout.strip() if origin_result.returncode == 0 else ""
    if not origin:
        print(f"      No origin remote configured; adding {DEFAULT_REMOTE}")
        run_git("remote", "add", "origin", DEFAULT_REMOTE)
        origin_result = run_git("remote", "get-url", "origin", capture=True)
        origin = origin_result.stdout.strip()

    normalized_origin = origin.lower().replace("\\", "/").removesuffix(".git")
    if "github.com/silvestro07/pchub" not in normalized_origin:
        raise RuntimeError(
            f"The configured origin is '{origin}', not the PC Hub repository. "
            "Check the Git remote before publishing."
        )

    # Complete an interrupted first-time setup (for example, if the first
    # fetch failed) without touching the extracted working files.
    has_head = run_git("rev-parse", "--verify", "HEAD", check=False, capture=True).returncode == 0
    if not has_head:
        print("\n[0/5] Connecting local files to origin/main...")
        run_git("fetch", "origin", "main")
        run_git("update-ref", "refs/heads/main", "refs/remotes/origin/main")
        run_git("symbolic-ref", "HEAD", "refs/heads/main")
        run_git("reset", "--mixed", "origin/main")
        print("      Repository connection created. Existing local files were preserved.")
    else:
        branch_now = run_git("branch", "--show-current", capture=True).stdout.strip()
        if branch_now == "master":
            run_git("branch", "-M", "main")

    branch = run_git("branch", "--show-current", capture=True).stdout.strip()
    if branch != "main":
        raise RuntimeError(
            f"Current branch is '{branch or 'detached HEAD'}', but this project publishes from 'main'. "
            "Switch to main and run this script again."
        )

    # Git needs an author identity even on a freshly extracted ZIP. Set a
    # repository-local fallback only when the user has not configured one.
    if not run_git("config", "user.name", check=False, capture=True).stdout.strip():
        run_git("config", "user.name", "PC Hub Publisher")
    if not run_git("config", "user.email", check=False, capture=True).stdout.strip():
        run_git("config", "user.email", "pc-hub-publisher@users.noreply.github.com")

    print("\n[1/5] Syncing with origin/main...")
    run_git("pull", "--rebase", "--autostash", "origin", "main")

    status = run_git("status", "--porcelain", capture=True).stdout
    changed_paths = []
    for line in status.splitlines():
        # Porcelain v1: status columns + path; handle renames by taking the destination.
        path = line[3:].split(" -> ")[-1].strip().strip('"')
        if path:
            parts = Path(path).parts
            if "__pycache__" in parts or ".pytest_cache" in parts or ".venv" in parts or "venv" in parts or path.lower().endswith(".pyc"):
                continue
            changed_paths.append(path)

    if changed_paths:
        old_version, new_version, build_bumped = bump_versions(changed_paths)
        print(f"\n[2/5] Version: {old_version} -> {new_version}")
        if build_bumped:
            print("      BUILD_LEVEL incremented (executable/dependencies changed).")
        else:
            print("      BUILD_LEVEL unchanged (quick app update).")
        # Stage changed files that are present in this extracted project.
        # Do not stage missing paths: ZIP archives may omit repository-only
        # assets/workflows, and publishing must not delete them accidentally.
        staged_any = False
        for path in changed_paths:
            candidate = ROOT / path
            if candidate.exists():
                run_git("add", "-A", "--", path)
                staged_any = True
        if not staged_any:
            print("\nNo publishable local files were found; nothing to commit.")
        message = f"PC Hub {new_version}"
        if run_git("diff", "--cached", "--quiet", check=False).returncode != 0:
            print("\n[3/5] Creating commit...")
            run_git("commit", "-m", message)
        else:
            print("\n[3/5] No file changes to commit.")
    else:
        print("\n[2/5] No uncommitted changes. Checking for commits waiting to be pushed...")
        print("[3/5] No new commit required.")

    print("\n[4/5] Publishing to GitHub...")
    run_git("push", "-u", "origin", "HEAD:main")

    print("\n[5/5] Publish completed successfully.")
    version, build = read_versions()
    print(f"Version: {version} | BUILD_LEVEL: {build}")
    print("GitHub Actions: https://github.com/Silvestro07/PcHub/actions")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(f"\nPUBLISH FAILED: {error}", file=sys.stderr)
        print("Your local files and any created commit have been preserved.", file=sys.stderr)
        print("Fix the reported issue and run publish-app.bat again.", file=sys.stderr)
        raise SystemExit(1)
