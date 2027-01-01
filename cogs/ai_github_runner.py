"""Trigger isolated project builds on ephemeral GitHub-hosted runners."""
from __future__ import annotations

import asyncio
import uuid
import zipfile
from io import BytesIO
from urllib.parse import quote

import aiohttp

SUPPORTED_BUILD_TYPES = {"python", "gradle"}
SUPPORTED_JAVA_VERSIONS = {"17", "21", "25"}
MAX_ARCHIVE_BYTES = 25 * 1024 * 1024
API_ROOT = "https://api.github.com"


class GitHubRunnerError(RuntimeError):
    pass


async def _request(session, method: str, url: str, *, expected: tuple[int, ...], **kwargs):
    async with session.request(method, url, **kwargs) as response:
        body = await response.text()
        if response.status not in expected:
            raise GitHubRunnerError(
                f"GitHub API returned HTTP {response.status}: {body[:700]}"
            )
        if not body:
            return None
        try:
            return await response.json()
        except (ValueError, aiohttp.ContentTypeError):
            return body


async def start_github_build(
    archive: bytes,
    kind: str,
    token: str,
    repository: str = "f-oxira/Fylith",
    workflow: str = "workspace-build.yml",
    java_version: str = "21",
) -> dict:
    """Upload a short-lived private release asset and dispatch its isolated build."""
    if kind not in SUPPORTED_BUILD_TYPES:
        raise GitHubRunnerError("Supported build types are python and gradle.")
    if java_version not in SUPPORTED_JAVA_VERSIONS:
        raise GitHubRunnerError("Supported Java versions are 17, 21, and 25.")
    if not token or not token.strip():
        raise GitHubRunnerError("GitHub build integration is not configured.")
    if not isinstance(archive, bytes) or not archive or len(archive) > MAX_ARCHIVE_BYTES:
        raise GitHubRunnerError("Project ZIP must be between 1 byte and 25 MB.")
    if not repository or "/" not in repository or len(repository.split("/")) != 2:
        raise GitHubRunnerError("RUNNER_GITHUB_REPOSITORY must use owner/repository format.")

    job_id = uuid.uuid4().hex
    tag = f"fylith-job-{job_id}"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token.strip()}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "FyLith-AI-Workspace",
    }
    timeout = aiohttp.ClientTimeout(total=45)
    async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
        release = await _request(
            session,
            "POST",
            f"{API_ROOT}/repos/{repository}/releases",
            expected=(201,),
            json={
                "tag_name": tag,
                "target_commitish": "main",
                "name": f"Temporary FyLith build {job_id}",
                "body": "Temporary private project archive. Automatically removed after the build.",
                "draft": False,
                "prerelease": True,
            },
        )
        release_id = release["id"]
        try:
            upload_url = release["upload_url"].split("{", 1)[0]
            await _request(
                session,
                "POST",
                upload_url + "?name=project.zip",
                expected=(201,),
                data=archive,
                headers={"Content-Type": "application/zip"},
            )
            await _request(
                session,
                "POST",
                f"{API_ROOT}/repos/{repository}/actions/workflows/{quote(workflow, safe='')}/dispatches",
                expected=(204,),
                json={
                    "ref": "main",
                    "inputs": {
                        "job_id": job_id,
                        "release_tag": tag,
                        "kind": kind,
                        "java_version": java_version,
                    },
                },
            )
        except Exception:
            try:
                await _request(
                    session,
                    "DELETE",
                    f"{API_ROOT}/repos/{repository}/releases/{release_id}",
                    expected=(204,),
                )
            except Exception:
                pass
            try:
                await _request(
                    session,
                    "DELETE",
                    f"{API_ROOT}/repos/{repository}/git/refs/tags/{quote(tag, safe='')}",
                    expected=(204, 404),
                )
            except Exception:
                pass
            raise

        workflow_url = f"https://github.com/{repository}/actions/workflows/{workflow}"
        run_url = workflow_url
        runs_url = f"{API_ROOT}/repos/{repository}/actions/workflows/{quote(workflow, safe='')}/runs?per_page=10"
        for _ in range(30):
            await asyncio.sleep(2)
            try:
                result = await _request(session, "GET", runs_url, expected=(200,))
                for run in result.get("workflow_runs", []):
                    title = str(run.get("display_title") or run.get("name") or "")
                    if job_id in title:
                        run_url = run.get("html_url") or workflow_url
                        return {
                            "job_id": job_id,
                            "kind": kind,
                            "java_version": java_version,
                            "run_url": run_url,
                            "status": run.get("status", "queued"),
                            "run_id": run.get("id"),
                        }
            except GitHubRunnerError:
                await asyncio.sleep(2)

    return {
        "job_id": job_id,
        "kind": kind,
        "java_version": java_version,
        "run_url": run_url,
        "status": "dispatched",
    }

async def get_build_run(token: str, repository: str, run_id: int) -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token.strip()}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "FyLith-AI-Workspace",
    }
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
        return await _request(
            session, "GET",
            f"{API_ROOT}/repos/{repository}/actions/runs/{int(run_id)}",
            expected=(200,),
        )


async def get_build_logs(token: str, repository: str, run_id: int) -> str:
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token.strip()}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "FyLith-AI-Workspace",
    }
    timeout = aiohttp.ClientTimeout(total=45)
    async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
        jobs = await _request(
            session, "GET",
            f"{API_ROOT}/repos/{repository}/actions/runs/{int(run_id)}/jobs?per_page=50",
            expected=(200,),
        )
        build_job = next(
            (job for job in jobs.get("jobs", []) if "Build untrusted project" in job.get("name", "")),
            None,
        )
        if not build_job:
            return "No build-job log was available."
        url = f"{API_ROOT}/repos/{repository}/actions/jobs/{build_job['id']}/logs"
        async with session.get(url) as response:
            if response.status != 200:
                return f"GitHub could not provide build logs (HTTP {response.status})."
            payload = await response.read()
        try:
            with zipfile.ZipFile(BytesIO(payload)) as archive:
                chunks = []
                for name in archive.namelist():
                    if name.endswith("/"):
                        continue
                    chunks.append(archive.read(name).decode("utf-8", errors="replace"))
                return "\n".join(chunks)[-12000:]
        except zipfile.BadZipFile:
            return payload.decode("utf-8", errors="replace")[-12000:]

