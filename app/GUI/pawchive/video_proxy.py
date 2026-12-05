"""pawchive 侧视频中继：只声明"怎么发上游请求"，其余全部继承共享实现。

共享实现见 ``app/GUI/viewer/video_proxy.py``（缓存 / 分段预取 / Range / 进度）。
本文件原先有第二份 700 行拷贝，长期漂移后 playback 退化为"每个 Range 现场打上游"，
用户侧表现为"播放卡到半死"。**不要在这里再写缓存/HTTP 逻辑。**
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import math
import re
import time
import typing as t

from PySide6 import QtCore

if t.TYPE_CHECKING:
    import httpx

from app.GUI.viewer import (
    RANGE_PROBE_HEADER,
    STREAM_TIMEOUT,
    VideoCacheProgress,
    VideoProxyBase,
    redacted_error_message,
    safe_proxy_url,
)

_LOG = logging.getLogger(__name__)
_QUERY_URL_RE = re.compile(r"https?://[^\s'\"<>]+\?[^\s'\"<>]+", re.IGNORECASE)

__all__ = [
    "PawchiveVideoProxy",
    "VideoCacheProgress",
    "build_pawchive_http_client",
    "is_temp_url_expiring",
    "redacted_error_message",
    "refresh_attachment_video_url",
    "safe_proxy_url",
]


def redact_error_text(error: object, *known_urls: str) -> str:
    """将异常或错误文案中的已知签名 URL 与 query 参数脱敏。"""
    text = str(error or "")
    for url in known_urls:
        if url:
            text = text.replace(str(url), safe_proxy_url(str(url)))
    return _QUERY_URL_RE.sub(lambda match: safe_proxy_url(match.group(0)), text)


def is_temp_url_expiring(
    temp_expires: t.Optional[str],
    *,
    skew_seconds: float = 60.0,
) -> bool:
    """判断签名 ``temp_expires``（ISO-8601 或 Unix 时间戳）是否已过期或临期。"""
    if temp_expires is None or isinstance(temp_expires, bool):
        return False
    expires_ts: t.Optional[float] = None
    if isinstance(temp_expires, (int, float)):
        val = float(temp_expires)
        if math.isfinite(val):
            expires_ts = val
    else:
        text = str(temp_expires).strip()
        if not text:
            return False
        try:
            val = float(text)
        except ValueError:
            iso = f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text
            try:
                dt = datetime.fromisoformat(iso)
            except ValueError:
                return False
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            expires_ts = dt.timestamp()
        else:
            if math.isfinite(val):
                expires_ts = val
    if expires_ts is None:
        return False
    return expires_ts <= time.time() + float(skew_seconds)


def refresh_attachment_video_url(
    post: t.Any,
    attachment: t.Any,
    *,
    service_factory: t.Optional[t.Callable[[], t.Any]] = None,
) -> t.Optional[str]:
    """在 worker 线程重新拉取单帖并解析匹配附件的新视频 URL。"""
    if post is None or attachment is None:
        return None
    from core.website.pawchive.service import PawchiveService, resolve_attachment_url

    raw_url = str(getattr(attachment, "temp_url", "") or "")
    try:
        service = service_factory() if service_factory is not None else PawchiveService()

        async def _fetch():
            try:
                return await service.get_post(
                    creator_id=post.creator_id,
                    service=post.service,
                    creator_name=getattr(post, "creator_name", ""),
                    post_id=post.post_id,
                )
            finally:
                aclose = getattr(service, "aclose", None)
                if callable(aclose):
                    try:
                        await aclose()
                    except Exception:  # noqa: BLE001 - 关闭清理失败不覆盖结果
                        pass

        fresh = asyncio.run(_fetch())
    except Exception as exc:  # noqa: BLE001 - 刷新失败时脱敏记警告并返回 None
        _LOG.warning(
            "pawchive video URL refresh failed post_id=%s path=%s error=%s",
            getattr(post, "post_id", ""),
            safe_proxy_url(str(getattr(attachment, "path", "") or "")),
            redact_error_text(exc, raw_url),
        )
        return None

    if fresh is None:
        return None
    candidates: list[t.Any] = []
    fresh_file = getattr(fresh, "file", None)
    if fresh_file is not None:
        candidates.append(fresh_file)
    for extra in getattr(fresh, "attachments", None) or ():
        if extra is not None and extra not in candidates:
            candidates.append(extra)
    if not candidates:
        attachments_fn = getattr(service, "attachments", None)
        if callable(attachments_fn):
            candidates = list(attachments_fn(fresh) or ())

    target_path = str(getattr(attachment, "path", "") or "")
    target_name = str(getattr(attachment, "name", "") or "")
    matched = None
    if target_path:
        matched = next(
            (item for item in candidates if str(getattr(item, "path", "") or "") == target_path),
            None,
        )
    if matched is None and target_name:
        matched = next(
            (item for item in candidates if str(getattr(item, "name", "") or "") == target_name),
            None,
        )
    if matched is None:
        return None
    try:
        resolved = resolve_attachment_url(matched)
    except Exception as exc:  # noqa: BLE001
        _LOG.warning(
            "pawchive video URL resolve failed post_id=%s path=%s error=%s",
            getattr(post, "post_id", ""),
            safe_proxy_url(target_path),
            redact_error_text(exc, raw_url),
        )
        return None
    return str(resolved) if resolved else None


def _upstream_headers() -> dict[str, str]:
    """pawchive 的分域 UA + Referer；取不到常量时也要能发出请求。"""
    headers = {"Accept": "*/*"}
    try:
        from core.website.pawchive.api import download_headers

        headers.update(download_headers())
    except Exception:  # noqa: BLE001 - 常量缺失不该挡住播放
        pass
    try:
        from core.website.pawchive import domain

        headers["Referer"] = f"https://{domain or 'pawchive.pw'}/"
    except Exception:  # noqa: BLE001
        headers.setdefault("Referer", "https://pawchive.pw/")
    return headers


def build_pawchive_http_client() -> "httpx.Client":
    """同步 httpx client：与站点其它请求共用代理 / DoH / 证书策略。"""
    import httpx
    from core import conf as core_conf
    from core import get_httpx_verify
    from core.config.qc import acggr_cfg
    from core.network.doh import build_http_transport

    transport, trust_env = build_http_transport(
        "proxy",
        getattr(core_conf, "proxies", None) or [],
        doh_url=acggr_cfg.doh.get_url(),
        is_async=False,
        retries=2,
        verify=get_httpx_verify(),
        http2=True,
    )
    return httpx.Client(transport=transport, trust_env=trust_env)


class PawchiveVideoProxy(VideoProxyBase):
    """pawchive 视频中继：key = identity_key（兼容源 URL）。"""

    cache_prefix = "pawchive"

    def __init__(
        self,
        parent: t.Optional[QtCore.QObject] = None,
        *,
        client_factory: t.Optional[t.Callable[[], "httpx.Client"]] = None,
    ):
        self._client_factory = client_factory or build_pawchive_http_client
        self._client: t.Optional["httpx.Client"] = None
        super().__init__(parent)

    def progress_for_key(self, key: str) -> t.Optional[VideoCacheProgress]:
        return self.progress_for(key)

    # ---- 唯一站点差异：怎么发一个上游请求 ----
    def _stream(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: t.Optional[dict] = None,
        timeout: float = STREAM_TIMEOUT,
    ):
        merged = _upstream_headers()
        if headers:
            merged.update(headers)
        client = self._http_client()
        return _raising_stream(client, url, method=method, headers=merged, timeout=timeout)

    def _http_client(self) -> "httpx.Client":
        if self._client is None or self._client.is_closed:
            self._client = self._client_factory()
        return self._client

    def close(self):
        super().close()
        client, self._client = self._client, None
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001 - 关连接失败不影响退出
                pass


class _raising_stream:
    """把 ``httpx.Client.stream`` 包成"非 2xx 抛异常"的上下文。

    共享基类假定上游流已 ``raise_for_status``（danbooru 的 ``stream_remote`` 就是
    这样），这里补齐同一契约，避免 404/403 被当成正常流读取。
    """

    def __init__(self, client, url, *, method, headers, timeout):
        self._context = client.stream(
            method, url, headers=headers, timeout=timeout, follow_redirects=True
        )
        self._response = None

    def __enter__(self):
        self._response = self._context.__enter__()
        try:
            self._response.raise_for_status()
        except Exception:
            self._context.__exit__(None, None, None)
            raise
        return self._response

    def __exit__(self, exc_type, exc, tb):
        return self._context.__exit__(exc_type, exc, tb)


# ``RANGE_PROBE_HEADER`` 由基类使用；此处 import 保证 re-export 可用（旧调用点）。
_ = RANGE_PROBE_HEADER
