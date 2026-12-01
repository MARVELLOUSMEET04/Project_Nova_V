"""Safe, bounded coding-assistant skill for inspecting projects and running test suites."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Callable

from app.controllers.pc_controller import PcController
from app.skills.project_skill import ProjectSkill, SKIP_DIRS
from app.utils.windows_app import silent_subprocess_kwargs


CODING_PLAN_PROMPT = """You are NOVA's coding planner. Given a project summary and a coding goal,
propose a concise step-by-step plan listing:
1. Which files to inspect or edit (using /file or /agent file_edit.*).
2. Specific verification steps (such as /code test).
Keep every step safe, review-first, and local-first. Do not claim any edit or test has run."""

MAX_COMMAND_OUTPUT = 3_500


def _default_run_process(command: list[str], cwd: Path, timeout: int = 60) -> tuple[int, str]:
    completed = subprocess.run(
        command,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        shell=False,
        check=False,
        **silent_subprocess_kwargs(),
    )
    combined = "\n".join(
        part.strip() for part in (completed.stdout, completed.stderr) if part and part.strip()
    )
    if len(combined) > MAX_COMMAND_OUTPUT:
        combined = combined[-MAX_COMMAND_OUTPUT:]
    return completed.returncode, combined


class CodingSkill:
    """Inspect workspace projects, run allowlisted test suites, and plan code changes."""

    def __init__(
        self,
        controller: PcController | None = None,
        project_skill: ProjectSkill | None = None,
        runner: Callable[[list[str], Path, int], tuple[int, str]] | None = None,
    ):
        self.controller = controller or PcController()
        self.project_skill = project_skill or ProjectSkill(self.controller)
        self._run = runner or _default_run_process

    def execute(self, action: str = "inspect", value=None, generate=None) -> str:
        if action == "inspect":
            return self.inspect_project(str(value or ""))
        if action == "test":
            return self.run_tests(str(value or ""))
        if action == "diagnose":
            return self.diagnose(str(value or ""))
        if action == "plan":
            if isinstance(value, tuple):
                goal, project_query = value
            else:
                goal, project_query = str(value or ""), ""
            if generate is None:
                raise ValueError("A local AI generator is required to create a coding plan.")
            return self.plan_changes(str(goal), str(project_query), generate)
        raise ValueError("Supported coding actions are 'inspect', 'test', 'diagnose', and 'plan'.")

    def _resolve_folder(self, query: str) -> tuple[str, Path]:
        if not query.strip():
            return self.controller.project_root.name, self.controller.project_root
        return self.project_skill._resolve_project(query)

    def inspect_project(self, query: str = "") -> str:
        name, folder = self._resolve_folder(query)
        entries: list[str] = []
        for child in sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if child.name.startswith(".") and child.name != ".env.example":
                continue
            if child.name.lower() in SKIP_DIRS:
                continue
            suffix = "/" if child.is_dir() else ""
            entries.append(f"{child.name}{suffix}")
            if len(entries) >= 35:
                break

        stack = self._detect_stack(folder)
        git_summary = self._git_status(folder)
        lines = [
            f"Project: {name} ({folder})",
            f"Detected stack: {', '.join(stack) if stack else 'General files'}",
            f"Top-level items: {', '.join(entries) if entries else '(empty)'}",
        ]
        if git_summary:
            lines.append(f"Git status:\n{git_summary}")
        return "\n".join(lines)

    def _execute_tests(self, query: str = "") -> tuple[str, Path, list[str] | None, int | None, str]:
        name, folder = self._resolve_folder(query)
        command = self._detect_test_command(folder)
        if command is None:
            return name, folder, None, None, f"No supported Python (unittest/pytest) or npm test runner was detected in '{name}'."
        try:
            code, output = self._run(command, folder, 60)
        except subprocess.TimeoutExpired:
            return name, folder, command, 124, f"Tests for '{name}' timed out after 60 seconds."
        except OSError as error:
            return name, folder, command, 127, f"Could not launch tests for '{name}': {error}"
        return name, folder, command, code, output or "(no output)"

    def run_tests(self, query: str = "") -> str:
        name, _folder, command, code, body = self._execute_tests(query)
        if command is None or code is None:
            return body
        status = "PASSED" if code == 0 else f"FAILED (exit code {code})"
        cmd_display = " ".join(Path(command[0]).name if idx == 0 else part for idx, part in enumerate(command))
        return f"Test run for '{name}' [{cmd_display}]: {status}\n\n{body}"

    def diagnose(self, query: str = "") -> str:
        name, folder, command, code, body = self._execute_tests(query)
        git_summary = self._git_status(folder)
        lines = [f"Diagnostics for '{name}' ({folder}):"]
        if git_summary:
            lines.append(f"Git status:\n{git_summary}")
        if command is None or code is None:
            lines.append(body)
            return "\n\n".join(lines)

        status = "PASSED" if code == 0 else f"FAILED (exit code {code})"
        cmd_display = " ".join(Path(command[0]).name if idx == 0 else part for idx, part in enumerate(command))
        lines.append(f"Tests [{cmd_display}]: {status}\n{body[-1800:]}")

        excerpts = self._extract_referenced_snippets(folder, body)
        if excerpts:
            lines.append("Referenced project snippets:\n" + "\n\n".join(excerpts))
        return "\n\n".join(lines)

    @staticmethod
    def _extract_referenced_snippets(folder: Path, output: str) -> list[str]:
        root = folder.resolve()
        matches: list[tuple[str, int]] = []
        for raw_path, line_str in re.findall(r'File "([^"]+)", line (\d+)', output):
            matches.append((raw_path, int(line_str)))
        for raw_path, line_str in re.findall(r"([\w./\\-]+\.(?:py|js|jsx|ts|tsx)):(\d+)", output):
            matches.append((raw_path, int(line_str)))

        snippets: list[str] = []
        seen: set[tuple[str, int]] = set()
        for raw_path, line_no in matches:
            candidate = Path(raw_path)
            if not candidate.is_absolute():
                candidate = folder / candidate
            try:
                resolved = candidate.resolve(strict=True)
            except OSError:
                continue
            if os.path.commonpath([str(root), str(resolved)]) != str(root):
                continue
            name_lower = resolved.name.lower()
            if name_lower.startswith(".env") or resolved.suffix.lower() in {".key", ".pem"}:
                continue
            rel = str(resolved.relative_to(root)).replace("\\", "/")
            bucket = (rel, max(1, line_no // 20))
            if bucket in seen:
                continue
            seen.add(bucket)
            try:
                file_lines = resolved.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            start = max(1, line_no - 8)
            end = min(len(file_lines), line_no + 10)
            chunk = "\n".join(f"{num}: {file_lines[num - 1]}" for num in range(start, end + 1))
            snippets.append(f"[{rel}:{start}-{end}]\n{chunk}")
            if len(snippets) >= 3:
                break
        return snippets

    def plan_changes(self, goal: str, query: str, generate) -> str:
        goal_text = goal.strip()
        if not goal_text:
            raise ValueError("Provide a coding goal, e.g. `/code plan add unit tests for weather`.")
        summary = self.inspect_project(query)
        message = {
            "role": "user",
            "content": f"Project context:\n{summary}\n\nCoding goal:\n{goal_text}",
        }
        return generate([message], CODING_PLAN_PROMPT)

    @staticmethod
    def _detect_stack(folder: Path) -> list[str]:
        stack: list[str] = []
        if (folder / "tests").is_dir():
            stack.append("Python unittest")
        elif (folder / "pyproject.toml").is_file() or (folder / "requirements.txt").is_file():
            stack.append("Python")
        if (folder / "package.json").is_file():
            stack.append("Node.js")
        if (folder / "vite.config.js").is_file() or (folder / "vite.config.ts").is_file():
            stack.append("Vite")
        if (folder / ".git").exists():
            stack.append("Git")
        return stack

    @staticmethod
    def _detect_test_command(folder: Path) -> list[str] | None:
        win_py = folder / ".venv" / "Scripts" / "python.exe"
        posix_py = folder / ".venv" / "bin" / "python"
        python_exe = (
            str(win_py)
            if win_py.is_file()
            else (str(posix_py) if posix_py.is_file() else sys.executable)
        )
        if (folder / "tests").is_dir():
            return [python_exe, "-m", "unittest", "discover", "-s", "tests"]
        if (folder / "pytest.ini").is_file() or (folder / "pyproject.toml").is_file():
            return [python_exe, "-m", "pytest", "-q"]
        pkg = folder / "package.json"
        if pkg.is_file():
            try:
                data = json.loads(pkg.read_text(encoding="utf-8"))
                test_cmd = str((data.get("scripts") or {}).get("test", ""))
                if test_cmd and "no test specified" not in test_cmd.lower():
                    npm_bin = shutil.which("npm.cmd") or shutil.which("npm")
                    if npm_bin:
                        return [npm_bin, "test"]
            except (OSError, json.JSONDecodeError):
                pass
        return None

    def _git_status(self, folder: Path) -> str:
        if not (folder / ".git").exists():
            return ""
        git_bin = shutil.which("git")
        if not git_bin:
            return ""
        try:
            code, output = self._run([git_bin, "status", "--short"], folder, 10)
        except (OSError, subprocess.TimeoutExpired):
            return ""
        if code != 0:
            return ""
        return output or "Clean working tree"
