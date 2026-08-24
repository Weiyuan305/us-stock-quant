from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import tempfile
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, TextIO
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

ARTIFACT_PREFIX = "northstar-news-state-"
STATE_FILENAME = "news-state.jsonl.gz"
MAX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_ARCHIVE_BYTES = 110 * 1024 * 1024
MAX_API_BYTES = 10 * 1024 * 1024
PER_PAGE = 100
MAX_PAGES = 1_000


class ArtifactApi(Protocol):
    def list_artifacts(
        self, *, repository: str, page: int, per_page: int
    ) -> Mapping[str, Any]: ...

    def get_workflow_run(
        self, *, repository: str, run_id: int
    ) -> Mapping[str, Any]: ...

    def download_artifact(self, archive_url: str) -> bytes: ...


@dataclass(frozen=True)
class Artifact:
    id: int
    name: str
    run_id: int
    created_at: datetime
    expires_at: datetime | None
    archive_download_url: str


def _utc_timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("invalid timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return parsed.astimezone(UTC)


def _strict_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("invalid integer")
    return value


def _artifact_from_payload(
    payload: Mapping[str, Any], *, current_run_id: int, now: datetime
) -> Artifact | None:
    try:
        artifact_id = _strict_int(payload.get("id"))
        name = payload.get("name")
        if not isinstance(name, str) or not name.startswith(ARTIFACT_PREFIX):
            return None
        expired = payload.get("expired", False)
        if not isinstance(expired, bool) or expired:
            return None
        workflow_run = payload.get("workflow_run")
        if not isinstance(workflow_run, Mapping):
            return None
        run_id = _strict_int(workflow_run.get("id"))
        if run_id >= current_run_id:
            return None
        conclusion = workflow_run.get("conclusion")
        if conclusion is not None and conclusion != "success":
            return None
        created_at = _utc_timestamp(payload.get("created_at"))
        raw_expires_at = payload.get("expires_at")
        expires_at = None if raw_expires_at is None else _utc_timestamp(raw_expires_at)
        if expires_at is not None and expires_at <= now:
            return None
        archive_download_url = payload.get("archive_download_url")
        if not isinstance(archive_download_url, str) or not archive_download_url:
            return None
    except (TypeError, ValueError):
        return None
    return Artifact(
        id=artifact_id,
        name=name,
        run_id=run_id,
        created_at=created_at,
        expires_at=expires_at,
        archive_download_url=archive_download_url,
    )


def select_artifact(
    *,
    artifacts: Sequence[Mapping[str, Any]],
    current_run_id: int,
    now: datetime | None = None,
    successful_run_ids: set[int] | None = None,
) -> Artifact | None:
    reference_time = now or datetime.now(UTC)
    if reference_time.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    candidates = [
        candidate
        for payload in artifacts
        if (
            candidate := _artifact_from_payload(
                payload,
                current_run_id=current_run_id,
                now=reference_time.astimezone(UTC),
            )
        )
        is not None
        and (successful_run_ids is None or candidate.run_id in successful_run_ids)
    ]
    return max(candidates, key=lambda item: (item.created_at, item.id), default=None)


def _safe_member(info: zipfile.ZipInfo) -> bool:
    return (
        info.filename == STATE_FILENAME
        and Path(info.filename).name == info.filename
        and "/" not in info.filename
        and "\\" not in info.filename
        and not info.is_dir()
        and not info.flag_bits & 0x1
        and 0 <= info.file_size <= MAX_UNCOMPRESSED_BYTES
        and 0 <= info.compress_size <= MAX_ARCHIVE_BYTES
    )


def extract_news_state(archive_bytes: bytes, output_dir: Path) -> Path:
    if len(archive_bytes) > MAX_ARCHIVE_BYTES:
        raise ValueError("unsafe artifact")
    destination = output_dir / STATE_FILENAME
    temporary_path: Path | None = None
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as archive:
            members = archive.infolist()
            if len(members) != 1 or not _safe_member(members[0]):
                raise ValueError("unsafe artifact")
            output_dir.mkdir(parents=True, exist_ok=True)
            with (
                archive.open(members[0], "r") as source,
                tempfile.NamedTemporaryFile(
                    mode="wb",
                    prefix=".news-state-",
                    suffix=".tmp",
                    dir=output_dir,
                    delete=False,
                ) as temporary,
            ):
                temporary_path = Path(temporary.name)
                written = 0
                while chunk := source.read(1024 * 1024):
                    written += len(chunk)
                    if written > MAX_UNCOMPRESSED_BYTES:
                        raise ValueError("unsafe artifact")
                    temporary.write(chunk)
            os.replace(temporary_path, destination)
            temporary_path = None
    except (EOFError, OSError, RuntimeError, zipfile.BadZipFile) as error:
        raise ValueError("unsafe artifact") from error
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return destination


def _artifact_pages(api: ArtifactApi, repository: str) -> list[Mapping[str, Any]]:
    artifacts: list[Mapping[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        payload = api.list_artifacts(
            repository=repository, page=page, per_page=PER_PAGE
        )
        if not isinstance(payload, Mapping):
            raise TypeError("invalid artifact response")
        page_items = payload.get("artifacts")
        if not isinstance(page_items, list) or not all(
            isinstance(item, Mapping) for item in page_items
        ):
            raise ValueError("invalid artifact response")
        artifacts.extend(page_items)
        total_count = payload.get("total_count")
        if (
            isinstance(total_count, bool)
            or not isinstance(total_count, int)
            or total_count < 0
        ):
            raise TypeError("invalid artifact response")
        if len(artifacts) >= total_count:
            break
        if len(page_items) < PER_PAGE:
            break
    else:
        raise ValueError("artifact pagination exceeded limit")
    return artifacts


def restore_latest_news_state(
    *,
    api: ArtifactApi,
    repository: str,
    output_dir: Path,
    current_run_id: int,
    now: datetime | None = None,
) -> Path | None:
    artifacts = _artifact_pages(api, repository)
    reference_time = now or datetime.now(UTC)
    candidates = [
        candidate
        for payload in artifacts
        if (
            candidate := _artifact_from_payload(
                payload,
                current_run_id=current_run_id,
                now=reference_time,
            )
        )
        is not None
    ]
    successful_run_ids: set[int] = set()
    checked_run_ids: set[int] = set()
    for candidate in sorted(
        candidates, key=lambda item: (item.created_at, item.id), reverse=True
    ):
        if candidate.run_id in checked_run_ids:
            continue
        checked_run_ids.add(candidate.run_id)
        try:
            run = api.get_workflow_run(repository=repository, run_id=candidate.run_id)
        except Exception:  # noqa: BLE001, S112 - skip unavailable runs without details.
            continue
        if (
            isinstance(run, Mapping)
            and run.get("status") == "completed"
            and run.get("conclusion") == "success"
        ):
            successful_run_ids.add(candidate.run_id)
    selected = select_artifact(
        artifacts=artifacts,
        current_run_id=current_run_id,
        now=now,
        successful_run_ids=successful_run_ids,
    )
    if selected is None:
        return None
    archive_bytes = api.download_artifact(selected.archive_download_url)
    return extract_news_state(archive_bytes, output_dir)


def _read_limited(response: Any, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while chunk := response.read(min(1024 * 1024, limit + 1 - total)):
        total += len(chunk)
        if total > limit:
            raise ValueError("response too large")
        chunks.append(chunk)
    return b"".join(chunks)


class GitHubActionsApi:
    def __init__(
        self,
        token: str,
        *,
        opener: Callable[..., Any] = urlopen,
    ) -> None:
        self._token = token
        self._opener = opener

    def _request(self, url: str, *, limit: int) -> bytes:
        request = Request(url)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        request.add_unredirected_header("Authorization", f"Bearer {self._token}")
        with self._opener(request, timeout=30) as response:
            return _read_limited(response, limit)

    def list_artifacts(
        self, *, repository: str, page: int, per_page: int
    ) -> Mapping[str, Any]:
        owner, name = repository.split("/", 1)
        query = urlencode({"per_page": per_page, "page": page})
        url = f"https://api.github.com/repos/{quote(owner)}/{quote(name)}/actions/artifacts?{query}"
        payload = json.loads(self._request(url, limit=MAX_API_BYTES))
        if not isinstance(payload, Mapping):
            raise TypeError("invalid artifact response")
        return payload

    def get_workflow_run(self, *, repository: str, run_id: int) -> Mapping[str, Any]:
        owner, name = repository.split("/", 1)
        url = f"https://api.github.com/repos/{quote(owner)}/{quote(name)}/actions/runs/{run_id}"
        payload = json.loads(self._request(url, limit=MAX_API_BYTES))
        if not isinstance(payload, Mapping):
            raise TypeError("invalid workflow run response")
        return payload

    def download_artifact(self, archive_url: str) -> bytes:
        parsed = urlsplit(archive_url)
        if parsed.scheme != "https" or parsed.hostname != "api.github.com":
            raise ValueError("invalid artifact download")
        return self._request(archive_url, limit=MAX_ARCHIVE_BYTES)


class _SafeParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        del message
        raise ValueError("invalid arguments")


def _parser() -> argparse.ArgumentParser:
    parser = _SafeParser(description="Restore the latest sanitized news state")
    parser.add_argument("--repository", required=True)
    parser.add_argument("--token-env", required=True)
    parser.add_argument("--current-run-id", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    return parser


def _valid_repository(value: str) -> bool:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value):
        return False
    return all(
        part not in {".", ".."} and ".." not in part for part in value.split("/")
    )


def _valid_environment_name(value: str) -> bool:
    return re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value) is not None


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    api_factory: Callable[[str], ArtifactApi] = GitHubActionsApi,
    stdout: TextIO | None = None,
) -> int:
    output = stdout or sys.stdout
    try:
        args = _parser().parse_args(argv)
        environment = os.environ if environ is None else environ
        if not _valid_repository(args.repository) or not _valid_environment_name(
            args.token_env
        ):
            raise ValueError("invalid configuration")
        token = environment.get(args.token_env)
        if not isinstance(token, str) or not token:
            raise ValueError("missing token")
        api = api_factory(token)
        restored = restore_latest_news_state(
            api=api,
            repository=args.repository,
            output_dir=args.output,
            current_run_id=args.current_run_id,
        )
    except Exception:  # noqa: BLE001 - this CLI must convert boundary failures to a safe status.
        print("restore_failed", file=output)
        return 2
    print("restored" if restored is not None else "bootstrap", file=output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
