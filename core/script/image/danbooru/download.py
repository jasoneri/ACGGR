from __future__ import annotations

import asyncio
import pathlib as p
from typing import TYPE_CHECKING, Callable, Iterable, Optional

from loguru import logger as lg

from core.script.aria2 import HTTPX_USER_AGENT, create_managed_rpc_client
from core.script.aria2.rpc import Aria2RpcClient
from core.sql import SqlRecorder

from .constants import ARIA2_POLL_INTERVAL, DANBOORU_SQL_TABLE
from .debug import append_danbooru_debug_event
from .models import DanbooruPost, DanbooruRuntimeConfig, DownloadPlan
from .session import danbooru_browser_session_store
from .ugoira import convert_ugoira_zip_to_gif

if TYPE_CHECKING:
    from .client import DanbooruClient


def _resolve_completed_zip_path(status_payload: dict, fallback_path: p.Path) -> p.Path:
    files = status_payload.get("files") if isinstance(status_payload, dict) else None
    if isinstance(files, list):
        for entry in files:
            if isinstance(entry, dict) and entry.get("path"):
                candidate = p.Path(str(entry["path"]))
                if candidate.is_file():
                    return candidate
    return fallback_path


class DanbooruDownloadPlanner:
    def __init__(self, sql_recorder: Optional[SqlRecorder] = None):
        self.sql_recorder = sql_recorder or SqlRecorder(table=DANBOORU_SQL_TABLE)

    def build(self, posts: Iterable[DanbooruPost]) -> DownloadPlan:
        post_list = list(posts)
        plan = DownloadPlan()
        if not post_list:
            return plan
        duplicated = self.sql_recorder.batch_check_dupe([post.md5 for post in post_list if post.md5])
        for post in post_list:
            if not post.file_url or not post.md5 or not post.is_downloadable:
                plan.failed_pre_submit.append(post)
            elif post.md5 in duplicated:
                plan.deduped_skipped.append(post)
            else:
                plan.to_submit.append(post)
        return plan
class DanbooruDownloadSubmitter:
    def __init__(
        self,
        *,
        runtime_config: Optional[DanbooruRuntimeConfig] = None,
        sql_recorder: Optional[SqlRecorder] = None,
        rpc_client: Optional[Aria2RpcClient] = None,
        metadata_client: Optional[DanbooruClient] = None,
    ):
        self.runtime_config = runtime_config or DanbooruRuntimeConfig.from_conf()
        self.planner = DanbooruDownloadPlanner(sql_recorder)
        self.sql_recorder = self.planner.sql_recorder
        self.rpc_client = rpc_client
        self.metadata_client = metadata_client

    def _convert_downloaded_ugoira(self, zip_path: p.Path, post: DanbooruPost) -> Optional[p.Path]:
        def _fetch_delays(post_id: int) -> Optional[list[int]]:
            if self.metadata_client is not None:
                return self.metadata_client.get_ugoira_frame_delays(post_id)
            from .client import DanbooruClient

            with DanbooruClient(runtime_config=self.runtime_config) as client:
                return client.get_ugoira_frame_delays(post_id)

        try:
            result = convert_ugoira_zip_to_gif(
                zip_path,
                post_id=post.post_id,
                duration_s=post.duration,
                api_delay_fetcher=_fetch_delays,
                remove_source=True,
            )
            lg.info(
                f"[DanbooruUgoira] converted post_id={post.post_id} frames={result.frame_count} "
                f"delay_source={result.delay_source} gif={result.gif_path.name}"
            )
            return result.gif_path
        except Exception as exc:  # noqa: BLE001 - GIF merge is best-effort post-processing; keep archive download complete
            lg.warning(f"[DanbooruUgoira] zip->gif failed post_id={post.post_id} path={zip_path}: {exc}")
            return None

    async def submit(
        self,
        posts: Iterable[DanbooruPost],
        *,
        completion_callback: Optional[Callable[[str, bool], None]] = None,
        progress_callback: Optional[Callable[[str], None]] = None,
    ) -> DownloadPlan:
        plan = self.planner.build(posts)
        if not plan.to_submit:
            return plan

        submit_candidates = list(plan.to_submit)
        plan.to_submit = []
        rpc = self.rpc_client or create_managed_rpc_client()
        own_rpc = self.rpc_client is None
        sem = asyncio.Semaphore(self.runtime_config.download_concurrency)
        browser_session = danbooru_browser_session_store.current()
        aria2_options = {
            **self.runtime_config.aria2_add_uri_options(),
            "header": browser_session.aria2_headers(),
        }
        append_danbooru_debug_event(
            "aria2.options",
            header_names=[item.split(":", 1)[0].strip() for item in aria2_options.get("header", []) if ":" in item],
            cookie_names=browser_session.cookie_names,
            referer=browser_session.referer(),
            user_agent=browser_session.resolved_user_agent(HTTPX_USER_AGENT),
            dns_options=dict(self.runtime_config.aria2_add_uri_options()),
        )
        lg.info(
            f"[DanbooruAria2] submit header_names="
            f"{[item.split(':', 1)[0].strip() for item in aria2_options.get('header', []) if ':' in item]} "
            f"cookie_names={browser_session.cookie_names} "
            f"referer={browser_session.referer() or '<none>'}"
        )
        if self.runtime_config.is_doh_enabled():
            lg.info(
                f"[DanbooruDNS] runtime doh={self.runtime_config.doh_url} stub={self.runtime_config.stub_dns_endpoint()} aria2={self.runtime_config.stub_dns_server()}"
            )
        else:
            lg.info("[DanbooruDNS] runtime doh=disabled aria2=system")

        async def run_rpc_task(post: DanbooruPost) -> tuple[DanbooruPost, Optional[str]]:
            async with sem:
                try:
                    target_path = self.runtime_config.resolve_download_path(post)
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    gid = await rpc.add_uri(
                        post.file_url,
                        target_dir=target_path.parent,
                        out=post.filename,
                        task_id=f"danbooru-{post.post_id}",
                        options=aria2_options,
                    )
                    while True:
                        status_payload = await rpc.tell_status(gid)
                        status = status_payload.get("status")
                        if status == "complete":
                            if self.runtime_config.zip_to_gif and post.is_archive:
                                zip_path = _resolve_completed_zip_path(status_payload, target_path)
                                if zip_path.is_file():
                                    if progress_callback is not None:
                                        progress_callback(f"合并 GIF {post.post_id}")
                                    await asyncio.to_thread(self._convert_downloaded_ugoira, zip_path, post)
                            if completion_callback is not None:
                                completion_callback(post.md5, True)
                            return post, None
                        if status in {"error", "removed"}:
                            error = status_payload.get("errorMessage") or status_payload.get("errorCode") or status or "unknown"
                            return post, error
                        if progress_callback is not None:
                            progress_callback(f"等待下载完成 {post.post_id}: {status or 'unknown'}")
                        await asyncio.sleep(ARIA2_POLL_INTERVAL)
                except Exception as exc:
                    return post, str(exc)

        try:
            tasks = [asyncio.create_task(run_rpc_task(post)) for post in submit_candidates]
            for future in asyncio.as_completed(tasks):
                post, error = await future
                if error:
                    plan.failed_pre_submit.append(post)
                    plan.submission_errors.append(f"{post.post_id}: {error}")
                    continue
                plan.to_submit.append(post)
        finally:
            if own_rpc:
                await rpc.aclose()

        if plan.submission_errors and not plan.to_submit:
            raise RuntimeError("aria2 submission failed: " + "; ".join(plan.submission_errors[:3]))
        return plan
