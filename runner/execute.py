"""Run an uploaded project archive inside a disposable, resource-limited Docker container.

This is a local worker entry point, not an HTTP service. Never expose the Docker socket
or this process to Discord users. Only the bot's trusted backend should enqueue jobs.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

MAX_ARCHIVE_BYTES = 25 * 1024 * 1024
MAX_EXTRACTED_BYTES = 50 * 1024 * 1024
MAX_FILES = 500
DEFAULT_TIMEOUT = 600
IMAGES = {
    "python": os.getenv("RUNNER_PYTHON_IMAGE", "fylith-runner-python:latest"),
    "gradle": os.getenv("RUNNER_GRADLE_IMAGE", "fylith-runner-gradle:latest"),
}


class RunnerError(Exception):
    pass


def extract_project(archive: Path, destination: Path) -> None:
    if archive.stat().st_size > MAX_ARCHIVE_BYTES:
        raise RunnerError("Project archive exceeds the 25 MB upload limit.")
    total = 0
    count = 0
    with zipfile.ZipFile(archive) as bundle:
        for item in bundle.infolist():
            name = item.filename.replace("\\", "/")
            path = PurePosixPath(name)
            mode = item.external_attr >> 16
            if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
                raise RunnerError("Archive contains an unsafe path.")
            if (mode & 0o170000) == 0o120000:
                raise RunnerError("Symbolic links are not allowed in project archives.")
            if item.is_dir():
                continue
            count += 1
            total += item.file_size
            if count > MAX_FILES or total > MAX_EXTRACTED_BYTES:
                raise RunnerError("Project archive exceeds extraction limits.")
            target = destination.joinpath(*path.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(item) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)
    if count == 0:
        raise RunnerError("Project archive is empty.")


def build_command(kind: str, project: Path) -> list[str]:
    if kind == "python":
        return ["python", "-m", "unittest", "discover", "-v"]
    if kind == "gradle":
        wrapper = project / "gradlew"
        if wrapper.is_file():
            wrapper.chmod(wrapper.stat().st_mode | 0o111)
            return ["./gradlew", "--no-daemon", "build"]
        return ["gradle", "--no-daemon", "build"]
    raise RunnerError("Unsupported build type.")


def run_job(archive: Path, kind: str, timeout: int) -> int:
    if kind not in IMAGES:
        raise RunnerError("Supported build types: python, gradle.")
    if not 1 <= timeout <= 1800:
        raise RunnerError("Timeout must be between 1 and 1800 seconds.")
    if shutil.which("docker") is None:
        raise RunnerError("Docker CLI is not installed on this worker.")
    if not archive.is_file():
        raise RunnerError("Project archive was not found.")

    with tempfile.TemporaryDirectory(prefix="fylith-job-") as temporary:
        project = Path(temporary) / "project"
        project.mkdir()
        project.chmod(0o777)
        extract_project(archive, project)
        command = build_command(kind, project)
        network = "bridge" if os.getenv("RUNNER_ALLOW_NETWORK", "").lower() == "true" else "none"
        docker_command = [
            "docker", "run", "--rm",
            "--network", network,
            "--memory", "2g",
            "--memory-swap", "2g",
            "--cpus", "2",
            "--pids-limit", "256",
            "--read-only",
            "--tmpfs", "/tmp:rw,nosuid,size=512m",
            "--user", "10001:10001",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--env", "HOME=/tmp",
            "--mount", f"type=bind,src={project},dst=/workspace,rw",
            "--workdir", "/workspace",
            IMAGES[kind],
            *command,
        ]
        if kind == "gradle":
            docker_command[docker_command.index(IMAGES[kind]):docker_command.index(IMAGES[kind])] = [
                "--env", "GRADLE_USER_HOME=/tmp/gradle-home"
            ]
        print(f"Build type: {kind}")
        print(f"Network: {network}")
        print(f"Timeout: {timeout}s")
        try:
            completed = subprocess.run(
                docker_command,
                check=False,
                timeout=timeout,
                text=True,
            )
            return completed.returncode
        except subprocess.TimeoutExpired:
            print("Build timed out; the disposable container was stopped.", file=sys.stderr)
            return 124


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a FyLith project build in Docker.")
    parser.add_argument("--archive", required=True, type=Path, help="ZIP file exported from one workspace project")
    parser.add_argument("--kind", required=True, choices=sorted(IMAGES))
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    args = parser.parse_args()
    try:
        return run_job(args.archive.resolve(), args.kind, args.timeout)
    except (RunnerError, zipfile.BadZipFile, OSError) as error:
        print(f"Runner error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
