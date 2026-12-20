from __future__ import annotations

import hashlib
import io
import time
import zipfile
from pathlib import Path
from typing import Any
import httpx

from app.core.config import Settings, settings
from app.services.runtime_secrets import effective_settings
from app.services.security_envelope import redact_text
from app.services.url_safety import github_api_base_url, path_fragment, path_segment, query_string


MAX_CHECK_RUN_SUMMARIES = 20
MAX_CHECK_ANNOTATION_SUMMARIES = 20
MAX_CHECK_OUTPUT_CHARS = 1200
MAX_WORKFLOW_LOG_FILES = 12
MAX_WORKFLOW_LOG_FAILURE_LINES = 20
MAX_WORKFLOW_LOG_FILE_BYTES = 64_000
CODE_SCANNING_STATES = {"open", "fixed", "dismissed"}
CODE_SCANNING_TOOL_NAMES = {"CodeQL"}
CODE_SCANNING_REF_PREFIXES = ("refs/heads/", "refs/tags/")


class GitHubIntegrationError(RuntimeError):
    pass


class GitHubResourceMissing(GitHubIntegrationError):
    pass


class GitHubCredentialsMissing(GitHubIntegrationError):
    pass


class GitHubWritesDisabled(GitHubIntegrationError):
    pass


class GitHubAppTokenProvider:
    def __init__(self, config: Settings | None = None) -> None:
        self.config = config or effective_settings(settings)

    def is_configured(self) -> bool:
        return bool(self.config.github_app_id and self._private_key_material())

    def create_app_jwt(self) -> str:
        if not self.is_configured():
            raise GitHubCredentialsMissing(
                "GitHub App credentials are not configured. Set GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY or GITHUB_PRIVATE_KEY_PATH."
            )

        try:
            import jwt
        except ImportError as exc:
            raise GitHubIntegrationError(
                "PyJWT is required for GitHub App JWT signing. Install the API requirements after adding credentials."
            ) from exc

        now = int(time.time())
        payload = {
            "iat": now - 60,
            "exp": now + 9 * 60,
            "iss": self.config.github_app_id,
        }
        return jwt.encode(payload, self._private_key_material(), algorithm="RS256")

    async def create_installation_access_token(
        self, installation_id: str, *, review_repository: str | None = None, metadata_only: bool = False,
        issue_repository: str | None = None,
    ) -> str:
        app_jwt = self.create_app_jwt()
        url = f"{github_api_base_url(self.config.github_api_base_url)}/app/installations/{path_segment(installation_id)}/access_tokens"
        required = {"pull_requests": "read", "checks": "read", "statuses": "read"}
        if review_repository is not None and not review_repository:
            raise GitHubIntegrationError("A repository is required for GitHub PR review.")
        options = {"json": {"repositories": [review_repository], "permissions": required}} if review_repository else {}
        if issue_repository is not None:
            if not issue_repository or metadata_only or review_repository is not None:
                raise GitHubIntegrationError("An issue read needs exactly one repository.")
            options["json"] = {"repositories": [issue_repository], "permissions": {"issues": "read"}}
        if metadata_only:
            if review_repository is not None:
                raise GitHubIntegrationError("Use a single token scope.")
            options["json"] = {"permissions": {"metadata": "read"}}
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {app_jwt}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
            response = await client.post(url, headers=headers, **options)
            if review_repository and response.status_code == 422:
                # An installation can grant PRs without granting both CI APIs.
                # Never fall back to an unrestricted installation token.
                info = await client.get(url.removesuffix("/access_tokens"), headers=headers)
                if info.status_code == 200:
                    data = info.json()
                    grants = data.get("permissions") if isinstance(data, dict) else None
                    if isinstance(grants, dict):
                        subset = {k: v for k, v in required.items() if grants.get(k) in ("read", "write")}
                        if "pull_requests" in subset and subset != required:
                            response = await client.post(
                                url, headers=headers, json={"repositories": [review_repository], "permissions": subset},
                            )
        if response.status_code != 201:
            raise GitHubIntegrationError(f"GitHub installation token request failed ({response.status_code}).")
        token = response.json().get("token")
        if not token:
            raise GitHubIntegrationError("GitHub installation token response did not include a token.")
        return str(token)

    def _private_key_material(self) -> str | None:
        if self.config.github_private_key:
            return self.config.github_private_key.replace("\\n", "\n")
        if self.config.github_private_key_path:
            for path in self._private_key_path_candidates(self.config.github_private_key_path):
                if path.is_file():
                    return path.read_text(encoding="utf-8")
        return None

    def _private_key_path_candidates(self, configured_path: str) -> list[Path]:
        path = Path(configured_path).expanduser()
        candidates = [path]
        if getattr(self.config, "environment", "") == "local":
            for runtime_path_value in (
                getattr(self.config, "runtime_secrets_store_path", None),
                getattr(self.config, "runtime_secrets_key_path", None),
            ):
                if not runtime_path_value:
                    continue
                mounted_candidate = Path(str(runtime_path_value)).expanduser().parent / path.name
                if mounted_candidate not in candidates:
                    candidates.append(mounted_candidate)
        return candidates


class GitHubApiClient:
    def __init__(self, token_provider: GitHubAppTokenProvider | None = None, config: Settings | None = None) -> None:
        self.config = config or effective_settings(settings)
        self.token_provider = token_provider or GitHubAppTokenProvider(self.config)
        self._installation_token: tuple[str, float, str] | None = None

    def ensure_write_mode(self) -> None:
        if not self.config.github_writes_enabled:
            raise GitHubWritesDisabled(
                "GitHub writes are disabled. Set GITHUB_WRITES_ENABLED=true after configuring GitHub App credentials."
            )
        if not self.token_provider.is_configured():
            raise GitHubCredentialsMissing(
                "GitHub writes require GITHUB_APP_ID and a GitHub App private key."
            )

    async def request(
        self,
        *,
        installation_id: str,
        method: str,
        path: str,
        json_body: dict[str, Any] | None = None,
        require_write: bool = True,
    ) -> dict[str, Any]:
        if require_write:
            self.ensure_write_mode()
        elif not self.token_provider.is_configured():
            raise GitHubCredentialsMissing("GitHub App credentials are required for this GitHub API call.")
        # Reuse the installation token only on this short-lived client. A multi-file
        # commit should not mint a separate token for every blob, tree and ref.
        cached = self._installation_token
        if cached and cached[0] == installation_id and cached[1] > time.monotonic():
            token = cached[2]
        else:
            token = await self.token_provider.create_installation_access_token(installation_id)
            self._installation_token = (installation_id, time.monotonic() + 60, token)
        url = self._api_url(path)
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.request(
                method,
                url,
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {token}",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                json=json_body,
            )
        if response.status_code == 404:
            raise GitHubResourceMissing("GitHub could not find the resource with this installation.")
        if response.status_code >= 300:
            raise GitHubIntegrationError(f"GitHub returned HTTP {response.status_code}. Check the repository and permissions.")
        if not response.content:
            return {}
        payload = response.json()
        if isinstance(payload, list):
            return {"items": payload}
        if not isinstance(payload, dict):
            raise GitHubIntegrationError("GitHub returned an unexpected response format.")
        return payload

    async def get_ref_sha(self, *, installation_id: str, owner: str, repo: str, branch: str) -> str:
        payload = await self.request(
            installation_id=installation_id,
            method="GET",
            path=f"/repos/{path_segment(owner)}/{path_segment(repo)}/git/ref/heads/{path_fragment(branch)}",
        )
        sha = payload.get("object", {}).get("sha") if isinstance(payload.get("object"), dict) else None
        if not sha:
            raise GitHubIntegrationError("GitHub ref response did not include object.sha.")
        return str(sha)

    async def create_branch(self, *, installation_id: str, owner: str, repo: str, branch_name: str, base_sha: str) -> dict[str, Any]:
        return await self.request(
            installation_id=installation_id,
            method="POST",
            path=f"/repos/{path_segment(owner)}/{path_segment(repo)}/git/refs",
            json_body={"ref": f"refs/heads/{branch_name}", "sha": base_sha},
        )

    async def get_file(self, *, installation_id: str, owner: str, repo: str, path: str, ref: str) -> dict[str, Any]:
        return await self.request(
            installation_id=installation_id,
            method="GET",
            path=f"/repos/{path_segment(owner)}/{path_segment(repo)}/contents/{path_fragment(path)}?{query_string({'ref': ref})}",
            require_write=False,
        )

    async def get_commit(self, *, installation_id: str, owner: str, repo: str, commit_sha: str) -> dict[str, Any]:
        return await self.request(
            installation_id=installation_id,
            method="GET",
            path=f"/repos/{path_segment(owner)}/{path_segment(repo)}/git/commits/{path_segment(commit_sha)}",
        )

    async def create_blob(self, *, installation_id: str, owner: str, repo: str, content: str) -> str:
        payload = await self.request(
            installation_id=installation_id,
            method="POST",
            path=f"/repos/{path_segment(owner)}/{path_segment(repo)}/git/blobs",
            json_body={"content": content, "encoding": "utf-8"},
        )
        sha = payload.get("sha")
        if not sha:
            raise GitHubIntegrationError("GitHub blob response did not include sha.")
        return str(sha)

    async def create_tree(
        self,
        *,
        installation_id: str,
        owner: str,
        repo: str,
        base_tree_sha: str,
        tree_items: list[dict[str, Any]],
    ) -> str:
        payload = await self.request(
            installation_id=installation_id,
            method="POST",
            path=f"/repos/{path_segment(owner)}/{path_segment(repo)}/git/trees",
            json_body={"base_tree": base_tree_sha, "tree": tree_items},
        )
        sha = payload.get("sha")
        if not sha:
            raise GitHubIntegrationError("GitHub tree response did not include sha.")
        return str(sha)

    async def create_commit(
        self,
        *,
        installation_id: str,
        owner: str,
        repo: str,
        message: str,
        tree_sha: str,
        parent_sha: str,
    ) -> str:
        payload = await self.request(
            installation_id=installation_id,
            method="POST",
            path=f"/repos/{path_segment(owner)}/{path_segment(repo)}/git/commits",
            json_body={"message": message, "tree": tree_sha, "parents": [parent_sha]},
        )
        sha = payload.get("sha")
        if not sha:
            raise GitHubIntegrationError("GitHub commit response did not include sha.")
        return str(sha)

    async def update_ref(self, *, installation_id: str, owner: str, repo: str, branch_name: str, commit_sha: str) -> dict[str, Any]:
        return await self.request(
            installation_id=installation_id,
            method="PATCH",
            path=f"/repos/{path_segment(owner)}/{path_segment(repo)}/git/refs/heads/{path_fragment(branch_name)}",
            json_body={"sha": commit_sha, "force": False},
        )

    async def publish_patch_branch(
        self,
        *,
        installation_id: str,
        owner: str,
        repo: str,
        branch_name: str,
        parent_sha: str,
        message: str,
        changed_files: list[dict[str, str | None]],
    ) -> tuple[str, bool]:
        """Create a new ref at the final commit. On retry, never update an unrelated branch."""
        target = {"installation_id": installation_id, "owner": owner, "repo": repo}
        commit = await self.get_commit(installation_id=installation_id, owner=owner, repo=repo, commit_sha=parent_sha)
        tree = commit.get("tree") if isinstance(commit.get("tree"), dict) else {}
        base_tree_sha = str(tree.get("sha") or "")
        if not base_tree_sha:
            raise GitHubIntegrationError("GitHub commit response did not include tree.sha.")

        tree_items: list[dict[str, Any]] = []
        for file in changed_files:
            path = str(file["path"])
            content = file.get("content")
            mode = str(file.get("mode") or "100644")
            if mode not in {"100644", "100755"}:
                raise GitHubIntegrationError(f"Unsupported Git tree mode for {path}: {mode}")
            if content is None:
                tree_items.append({"path": path, "mode": mode, "type": "blob", "sha": None})
                continue
            blob_sha = await self.create_blob(installation_id=installation_id, owner=owner, repo=repo, content=content)
            tree_items.append({"path": path, "mode": mode, "type": "blob", "sha": blob_sha})

        tree_sha = await self.create_tree(
            installation_id=installation_id,
            owner=owner,
            repo=repo,
            base_tree_sha=base_tree_sha,
            tree_items=tree_items,
        )
        try:
            prior = await self.get_ref_sha(**target, branch=branch_name)
        except GitHubResourceMissing:
            prior = None
        if prior:
            commit = await self.get_commit(**target, commit_sha=prior)
            parents = commit.get("parents") or []
            if (
                len(parents) != 1 or parents[0].get("sha") != parent_sha
                or (commit.get("tree") or {}).get("sha") != tree_sha
                or commit.get("message") != message
            ):
                raise GitHubIntegrationError("An existing branch has different contents. Inspect it before continuing.")
            return prior, True
        commit_sha = await self.create_commit(
            installation_id=installation_id,
            owner=owner,
            repo=repo,
            message=message,
            tree_sha=tree_sha,
            parent_sha=parent_sha,
        )
        await self.create_branch(**target, branch_name=branch_name, base_sha=commit_sha)
        return commit_sha, False

    async def find_branch_pull(
        self, *, installation_id: str, owner: str, repo: str, branch_name: str,
    ) -> dict | None:
        query = query_string({"state": "all", "head": f"{owner}:{branch_name}", "per_page": 2})
        payload = await self.request(
            installation_id=installation_id, method="GET",
            path=f"/repos/{path_segment(owner)}/{path_segment(repo)}/pulls?{query}",
        )
        items = payload.get("items")
        if not isinstance(items, list) or len(items) > 1:
            raise GitHubIntegrationError("Cannot identify a single existing PR for this branch.")
        return items[0] if items else None

    async def open_pull_request(
        self,
        *,
        installation_id: str,
        owner: str,
        repo: str,
        branch_name: str,
        base_branch: str,
        title: str,
        body: str,
        draft: bool = True,
    ) -> dict[str, Any]:
        return await self.request(
            installation_id=installation_id,
            method="POST",
            path=f"/repos/{path_segment(owner)}/{path_segment(repo)}/pulls",
            json_body={"head": branch_name, "base": base_branch, "title": title, "body": body, "draft": draft},
        )

    async def comment_issue(
        self,
        *,
        installation_id: str,
        owner: str,
        repo: str,
        issue_number: int,
        body: str,
    ) -> dict[str, Any]:
        return await self.request(
            installation_id=installation_id,
            method="POST",
            path=f"/repos/{path_segment(owner)}/{path_segment(repo)}/issues/{path_segment(str(issue_number))}/comments",
            json_body={"body": body},
        )

    async def fetch_check_runs(self, *, installation_id: str, owner: str, repo: str, ref: str) -> dict[str, Any]:
        return await self.request(
            installation_id=installation_id,
            method="GET",
            path=f"/repos/{path_segment(owner)}/{path_segment(repo)}/commits/{path_fragment(ref)}/check-runs",
            require_write=False,
        )

    async def fetch_workflow_logs(self, *, installation_id: str, owner: str, repo: str, run_id: int) -> dict[str, Any]:
        if not self.token_provider.is_configured():
            raise GitHubCredentialsMissing("GitHub App credentials are required for workflow log fetches.")
        token = await self.token_provider.create_installation_access_token(installation_id)
        url = self._api_url(
            f"/repos/{path_segment(owner)}/{path_segment(repo)}/actions/runs/{path_segment(str(run_id))}/logs"
        )
        max_bytes = self.config.github_workflow_log_max_bytes
        chunks: list[bytes] = []
        received = 0
        content_type = "application/octet-stream"
        async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=20), follow_redirects=True) as client:
            async with client.stream(
                "GET",
                url,
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {token}",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            ) as response:
                if response.status_code >= 400:
                    error_body = (await response.aread())[:300].decode("utf-8", errors="replace")
                    raise GitHubIntegrationError(
                        f"GitHub workflow logs request failed: {response.status_code} {error_body}"
                    )
                declared = response.headers.get("content-length")
                if declared:
                    try:
                        if int(declared) > max_bytes:
                            raise GitHubIntegrationError("GitHub workflow log archive exceeds the configured size limit.")
                    except ValueError as exc:
                        raise GitHubIntegrationError("GitHub workflow logs returned an invalid content length.") from exc
                content_type = response.headers.get("content-type", content_type)
                async for chunk in response.aiter_bytes(chunk_size=1024 * 1024):
                    received += len(chunk)
                    if received > max_bytes:
                        raise GitHubIntegrationError("GitHub workflow log archive exceeds the configured size limit.")
                    chunks.append(chunk)
        content = b"".join(chunks)
        log_summary = self.summarize_workflow_log_archive(content, content_type=content_type)
        return {
            "run_id": run_id,
            "byte_size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "content_type": content_type,
            "redacted_text_excerpt": log_summary.get("combined_failure_excerpt") or self._bounded_redacted(content.decode("utf-8", errors="ignore"), max_chars=MAX_CHECK_OUTPUT_CHARS),
            "log_summary": log_summary,
        }

    async def fetch_check_run_annotations(
        self,
        *,
        installation_id: str,
        owner: str,
        repo: str,
        check_run_id: int,
        per_page: int = 50,
    ) -> list[dict[str, Any]]:
        if not self.token_provider.is_configured():
            raise GitHubCredentialsMissing("GitHub App credentials are required for check-run annotation fetches.")
        query = query_string({"per_page": min(max(per_page, 1), 100)})
        token = await self.token_provider.create_installation_access_token(installation_id)
        url = self._api_url(
            f"/repos/{path_segment(owner)}/{path_segment(repo)}/check-runs/{path_segment(str(check_run_id))}/annotations?{query}"
        )
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(
                url,
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {token}",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
        if response.status_code >= 400:
            raise GitHubIntegrationError(f"GitHub check-run annotations request failed: {response.status_code} {response.text[:300]}")
        payload = response.json()
        if not isinstance(payload, list):
            raise GitHubIntegrationError("GitHub check-run annotations response was not an array.")
        return [dict(item) for item in payload if isinstance(item, dict)]

    def summarize_check_runs(
        self,
        payload: dict[str, Any],
        *,
        max_checks: int = MAX_CHECK_RUN_SUMMARIES,
        max_text_chars: int = MAX_CHECK_OUTPUT_CHARS,
    ) -> dict[str, Any]:
        check_runs = payload.get("check_runs")
        if not isinstance(check_runs, list):
            check_runs = []
        summaries: list[dict[str, Any]] = []
        for check in check_runs[:max(max_checks, 0)]:
            if not isinstance(check, dict):
                continue
            output = check.get("output") if isinstance(check.get("output"), dict) else {}
            summaries.append(
                {
                    "id": check.get("id"),
                    "name": self._bounded_redacted(check.get("name"), max_chars=160),
                    "status": check.get("status"),
                    "conclusion": check.get("conclusion"),
                    "html_url": check.get("html_url"),
                    "details_url": check.get("details_url"),
                    "started_at": check.get("started_at"),
                    "completed_at": check.get("completed_at"),
                    "annotations_count": self._safe_int(output.get("annotations_count")),
                    "output_title": self._bounded_redacted(output.get("title"), max_chars=240),
                    "output_summary": self._bounded_redacted(output.get("summary"), max_chars=max_text_chars),
                    "output_text": self._bounded_redacted(output.get("text"), max_chars=max_text_chars),
                }
            )
        return {
            "total_count": self._safe_int(payload.get("total_count"), default=len(check_runs)),
            "returned_count": len(summaries),
            "truncated": len(check_runs) > len(summaries),
            "check_runs": summaries,
        }

    def summarize_check_annotations(
        self,
        annotations: list[dict[str, Any]],
        *,
        max_annotations: int = MAX_CHECK_ANNOTATION_SUMMARIES,
        max_text_chars: int = MAX_CHECK_OUTPUT_CHARS,
    ) -> list[dict[str, Any]]:
        summaries: list[dict[str, Any]] = []
        for annotation in annotations[:max(max_annotations, 0)]:
            summaries.append(
                {
                    "path": self._bounded_redacted(annotation.get("path"), max_chars=500),
                    "start_line": annotation.get("start_line"),
                    "end_line": annotation.get("end_line"),
                    "annotation_level": annotation.get("annotation_level"),
                    "title": self._bounded_redacted(annotation.get("title"), max_chars=240),
                    "message": self._bounded_redacted(annotation.get("message"), max_chars=max_text_chars),
                    "raw_details": self._bounded_redacted(annotation.get("raw_details"), max_chars=max_text_chars),
                }
            )
        return summaries

    def summarize_workflow_log_archive(
        self,
        content: bytes,
        *,
        content_type: str,
        max_files: int = MAX_WORKFLOW_LOG_FILES,
        max_failure_lines: int = MAX_WORKFLOW_LOG_FAILURE_LINES,
        max_file_bytes: int = MAX_WORKFLOW_LOG_FILE_BYTES,
        max_text_chars: int = MAX_CHECK_OUTPUT_CHARS,
    ) -> dict[str, Any]:
        if self._looks_like_zip(content=content, content_type=content_type):
            return self._summarize_zip_workflow_logs(
                content,
                max_files=max_files,
                max_failure_lines=max_failure_lines,
                max_file_bytes=max_file_bytes,
                max_text_chars=max_text_chars,
            )
        text = content.decode("utf-8", errors="ignore")
        failure_lines = self._workflow_failure_lines(text, max_lines=max_failure_lines, max_text_chars=max_text_chars)
        excerpt = "\n".join(failure_lines) or self._bounded_redacted(text, max_chars=max_text_chars)
        return {
            "archive_format": "text",
            "file_count": 1 if text else 0,
            "processed_file_count": 1 if text else 0,
            "truncated": False,
            "files": [
                {
                    "name": "workflow.log",
                    "byte_size": len(content),
                    "failure_lines": failure_lines,
                    "excerpt": excerpt,
                }
            ]
            if text
            else [],
            "combined_failure_excerpt": excerpt,
        }

    def _summarize_zip_workflow_logs(
        self,
        content: bytes,
        *,
        max_files: int,
        max_failure_lines: int,
        max_file_bytes: int,
        max_text_chars: int,
    ) -> dict[str, Any]:
        files: list[dict[str, Any]] = []
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                candidates = [item for item in archive.infolist() if not item.is_dir()]
                for item in candidates[: max(max_files, 0)]:
                    with archive.open(item) as file:
                        text = file.read(max_file_bytes + 1).decode("utf-8", errors="ignore")
                    was_truncated = len(text.encode("utf-8")) > max_file_bytes or item.file_size > max_file_bytes
                    failure_lines = self._workflow_failure_lines(text, max_lines=max_failure_lines, max_text_chars=max_text_chars)
                    if not failure_lines and not was_truncated:
                        continue
                    excerpt = "\n".join(failure_lines) or self._bounded_redacted(text, max_chars=max_text_chars)
                    files.append(
                        {
                            "name": self._bounded_redacted(item.filename, max_chars=500),
                            "byte_size": item.file_size,
                            "truncated": was_truncated,
                            "failure_lines": failure_lines,
                            "excerpt": excerpt,
                        }
                    )
        except zipfile.BadZipFile:
            return self.summarize_workflow_log_archive(
                content,
                content_type="text/plain",
                max_files=max_files,
                max_failure_lines=max_failure_lines,
                max_file_bytes=max_file_bytes,
                max_text_chars=max_text_chars,
            )

        combined_lines: list[str] = []
        for item in files:
            for line in item.get("failure_lines", []):
                if isinstance(line, str):
                    combined_lines.append(f"{item.get('name')}: {line}")
                if len(combined_lines) >= max_failure_lines:
                    break
            if len(combined_lines) >= max_failure_lines:
                break
        combined = self._bounded_redacted("\n".join(combined_lines), max_chars=max_text_chars)
        return {
            "archive_format": "zip",
            "file_count": len(candidates) if "candidates" in locals() else 0,
            "processed_file_count": len(files),
            "truncated": bool("candidates" in locals() and len(candidates) > max_files),
            "files": files,
            "combined_failure_excerpt": combined,
        }

    def _looks_like_zip(self, *, content: bytes, content_type: str) -> bool:
        if "zip" in content_type.lower():
            return True
        return content.startswith(b"PK\x03\x04")

    def _workflow_failure_lines(self, text: str, *, max_lines: int, max_text_chars: int) -> list[str]:
        markers = ("::error", "##[error]", " error", "failed", "failure", "traceback", "exception", "exit code")
        lines: list[str] = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            lowered = f" {line.lower()}"
            if any(marker in lowered for marker in markers):
                lines.append(self._bounded_redacted(line, max_chars=max_text_chars))
            if len(lines) >= max(max_lines, 0):
                break
        return lines

    async def get_collaborator_permission(
        self,
        *,
        installation_id: str,
        owner: str,
        repo: str,
        username: str,
    ) -> str:
        payload = await self.request(
            installation_id=installation_id,
            method="GET",
            path=f"/repos/{path_segment(owner)}/{path_segment(repo)}/collaborators/{path_segment(username)}/permission",
            require_write=False,
        )
        permission = payload.get("permission")
        if not permission:
            raise GitHubIntegrationError("GitHub permission response did not include permission.")
        return str(permission)

    def _bounded_redacted(self, value: Any, *, max_chars: int) -> str:
        if value is None:
            return ""
        redacted = redact_text(str(value))
        if len(redacted) <= max_chars:
            return redacted
        if max_chars <= 3:
            return redacted[:max_chars]
        return f"{redacted[: max_chars - 3]}..."

    def _safe_int(self, value: Any, *, default: int = 0) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    async def fetch_code_scanning_alerts(
        self,
        *,
        installation_id: str,
        owner: str,
        repo: str,
        state: str = "open",
        ref: str | None = None,
        tool_name: str = "CodeQL",
        per_page: int = 100,
    ) -> list[dict[str, Any]]:
        if not self.token_provider.is_configured():
            raise GitHubCredentialsMissing("GitHub App credentials are required for CodeQL alert fetches.")
        query: dict[str, str | int] = {
            "state": self._code_scanning_state(state),
            "per_page": min(max(per_page, 1), 100),
        }
        safe_ref = self._code_scanning_ref(ref)
        if safe_ref:
            query["ref"] = safe_ref
        safe_tool_name = self._code_scanning_tool_name(tool_name)
        if safe_tool_name:
            query["tool_name"] = safe_tool_name
        token = await self.token_provider.create_installation_access_token(installation_id)
        alerts_path = f"/repos/{path_segment(owner)}/{path_segment(repo)}/code-scanning/alerts"
        async with httpx.AsyncClient(timeout=30, base_url=github_api_base_url(self.config.github_api_base_url)) as client:
            response = await client.get(
                alerts_path,
                params=query,
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {token}",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
        if response.status_code >= 400:
            raise GitHubIntegrationError(f"GitHub code-scanning alerts request failed: {response.status_code} {response.text[:300]}")
        payload = response.json()
        if not isinstance(payload, list):
            raise GitHubIntegrationError("GitHub code-scanning alerts response was not an array.")
        return [dict(item) for item in payload if isinstance(item, dict)]

    def _code_scanning_state(self, value: str) -> str:
        state = value.strip().lower()
        if state not in CODE_SCANNING_STATES:
            raise GitHubIntegrationError("Unsupported code-scanning alert state.")
        return state

    def _code_scanning_ref(self, value: str | None) -> str | None:
        if value is None:
            return None
        ref = value.strip()
        if not ref:
            return None
        if len(ref) > 255 or any(char in ref for char in "\r\n\t"):
            raise GitHubIntegrationError("Invalid code-scanning alert ref.")
        if not ref.startswith(CODE_SCANNING_REF_PREFIXES):
            raise GitHubIntegrationError("Code-scanning alert ref must be a branch or tag ref.")
        return ref

    def _code_scanning_tool_name(self, value: str | None) -> str | None:
        if value is None:
            return None
        tool_name = value.strip()
        if not tool_name:
            return None
        if tool_name not in CODE_SCANNING_TOOL_NAMES:
            raise GitHubIntegrationError("Unsupported code-scanning tool name.")
        return tool_name

    def _api_url(self, path: str) -> str:
        clean_path = path.strip()
        if not clean_path.startswith("/") or clean_path.startswith("//") or "://" in clean_path:
            raise GitHubIntegrationError("GitHub API path must be a relative absolute path.")
        return f"{github_api_base_url(self.config.github_api_base_url)}{clean_path}"
