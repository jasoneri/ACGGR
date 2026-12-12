from __future__ import annotations

import io
import json
import math
import os
import pathlib as p
import threading
import typing as t
import zipfile
from dataclasses import dataclass

from loguru import logger as lg

DEFAULT_UGOIRA_FPS = 30
MIN_GIF_FRAME_DELAY_MS = 10
DEFAULT_GIF_LOOP = 0
_FRAME_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"})


@dataclass(frozen=True, slots=True)
class UgoiraConvertResult:
    """Result of converting a Danbooru ugoira ZIP archive to GIF."""

    zip_path: p.Path
    gif_path: p.Path
    frame_count: int
    delays_ms: tuple[int, ...]
    delay_source: str
    removed_source: bool


def _normalize_zip_entry_name(name: str) -> str:
    return str(name or "").replace("\\", "/").lstrip("./")


def _extract_animation_frame_entries(payload: object) -> list | None:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        if isinstance(payload.get("frames"), list):
            return payload["frames"]
        ugoku = payload.get("ugokuIllustData")
        if isinstance(ugoku, dict) and isinstance(ugoku.get("frames"), list):
            return ugoku["frames"]
    return None


def parse_animation_json_frames(
    raw_json: bytes | str,
    frame_names: t.Sequence[str],
) -> tuple[list[str], list[float]] | None:
    """Parse gallery-dl / Danbooru / PixivUtil2 / PixivToolkit animation.json.

    Returns ``(ordered_frame_names, delays_ms)`` matching ``frame_names``, or
    ``None`` when the JSON payload cannot be mapped cleanly onto the archive.
    """
    if not frame_names:
        return None
    text = raw_json.decode("utf-8", errors="replace") if isinstance(raw_json, (bytes, bytearray)) else str(raw_json)
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return None
    entries = _extract_animation_frame_entries(payload)
    if not entries:
        return None

    normalized_map: dict[str, str] = {}
    basename_map: dict[str, str] = {}
    for name in frame_names:
        norm = _normalize_zip_entry_name(name)
        normalized_map[norm] = name
        basename_map.setdefault(p.PurePosixPath(norm).name, name)

    ordered_names: list[str] = []
    delays: list[float] = []
    can_match_by_name = all(isinstance(item, dict) and item.get("file") for item in entries)
    if can_match_by_name:
        used_names: set[str] = set()
        for item in entries:
            raw_file = _normalize_zip_entry_name(str(item["file"]))
            matched = normalized_map.get(raw_file) or basename_map.get(p.PurePosixPath(raw_file).name)
            if not matched or matched in used_names:
                can_match_by_name = False
                break
            try:
                delay = float(item["delay"])
            except (KeyError, TypeError, ValueError):
                return None
            if not math.isfinite(delay) or delay <= 0:
                return None
            used_names.add(matched)
            ordered_names.append(matched)
            delays.append(delay)
        if can_match_by_name and len(ordered_names) == len(frame_names):
            return ordered_names, delays

    if len(entries) != len(frame_names):
        return None

    fallback_delays: list[float] = []
    for item in entries:
        if not isinstance(item, dict):
            return None
        try:
            delay = float(item["delay"])
        except (KeyError, TypeError, ValueError):
            return None
        if not math.isfinite(delay) or delay <= 0:
            return None
        fallback_delays.append(delay)
    return list(frame_names), fallback_delays


def quantize_gif_delays_ms(delays_ms: t.Sequence[float | int]) -> list[int]:
    """Quantize millisecond delays to 10ms GIF centiseconds without drift."""
    if not delays_ms:
        return []
    quantized: list[int] = []
    cumulative_ms = 0.0
    emitted_ticks = 0
    for raw_delay in delays_ms:
        delay = max(float(MIN_GIF_FRAME_DELAY_MS), float(raw_delay))
        cumulative_ms += delay
        target_ticks = round(cumulative_ms / 10.0)
        step_ticks = max(1, target_ticks - emitted_ticks)
        emitted_ticks += step_ticks
        quantized.append(step_ticks * 10)
    return quantized


def resolve_ugoira_frame_delays(
    frame_names: t.Sequence[str],
    json_bytes: bytes | str | None = None,
    *,
    post_id: int | None = None,
    duration_s: float = 0.0,
    api_delay_fetcher: t.Callable[[int], t.Sequence[int] | None] | None = None,
    default_fps: int = DEFAULT_UGOIRA_FPS,
) -> tuple[list[str], list[float], str]:
    """Resolve ordered frame names, millisecond delays, and provenance label."""
    frames = list(frame_names)
    if not frames:
        raise ValueError("ugoira archive has no image frames")

    if json_bytes is not None:
        parsed = parse_animation_json_frames(json_bytes, frames)
        if parsed is not None:
            ordered_names, delays = parsed
            return ordered_names, delays, "animation_json"

    if post_id is not None and api_delay_fetcher is not None:
        try:
            api_delays = api_delay_fetcher(int(post_id))
        except Exception as exc:  # noqa: BLE001 - metadata miss must fall back, never drop archive
            lg.warning(f"[DanbooruUgoira] media_metadata lookup failed post_id={post_id}: {exc}")
            api_delays = None
        if api_delays is not None and len(api_delays) == len(frames):
            try:
                validated = [float(item) for item in api_delays]
            except (TypeError, ValueError):
                validated = []
            if len(validated) == len(frames) and all(math.isfinite(item) and item > 0 for item in validated):
                return frames, validated, "media_metadata"

    try:
        total_seconds = float(duration_s or 0.0)
    except (TypeError, ValueError):
        total_seconds = 0.0
    if math.isfinite(total_seconds) and total_seconds > 0.0:
        avg_delay_ms = (total_seconds * 1000.0) / len(frames)
        if math.isfinite(avg_delay_ms) and avg_delay_ms > 0.0:
            return frames, [avg_delay_ms] * len(frames), "post_duration"

    fps = max(1, int(default_fps or DEFAULT_UGOIRA_FPS))
    fallback_delay_ms = 1000.0 / fps
    return frames, [fallback_delay_ms] * len(frames), f"fallback_{fps}fps"


def _select_json_entry(json_names: t.Sequence[str]) -> str | None:
    if not json_names:
        return None
    for name in json_names:
        if p.PurePosixPath(_normalize_zip_entry_name(name)).name.casefold() == "animation.json":
            return name
    return json_names[0]


def _collect_zip_entries(zf: zipfile.ZipFile) -> tuple[list[str], str | None]:
    frame_names: list[str] = []
    json_names: list[str] = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        norm = _normalize_zip_entry_name(info.filename)
        parts = p.PurePosixPath(norm).parts
        if not parts or parts[0] == "__MACOSX" or parts[-1].startswith("._"):
            continue
        suffix = p.PurePosixPath(norm).suffix.casefold()
        if suffix == ".json":
            json_names.append(info.filename)
        elif suffix in _FRAME_IMAGE_EXTENSIONS:
            frame_names.append(info.filename)
    frame_names.sort(key=_normalize_zip_entry_name)
    json_names.sort(key=_normalize_zip_entry_name)
    return frame_names, _select_json_entry(json_names)


def _frame_has_transparency(im) -> bool:
    return im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info


def _prepare_frames(
    zf: zipfile.ZipFile,
    ordered_names: t.Sequence[str],
) -> tuple[list, bool]:
    from PIL import Image, ImageOps

    prepared: list = []
    base_size: tuple[int, int] | None = None
    use_alpha = False
    for index, entry_name in enumerate(ordered_names):
        raw_bytes = zf.read(entry_name)
        with Image.open(io.BytesIO(raw_bytes)) as src:
            transposed = ImageOps.exif_transpose(src)
            if index == 0:
                use_alpha = _frame_has_transparency(transposed)
                base_size = transposed.size
            if base_size is not None and transposed.size != base_size:
                transposed = transposed.resize(base_size, Image.Resampling.LANCZOS)
            if use_alpha:
                prepared.append(transposed.convert("RGBA"))
            else:
                prepared.append(
                    transposed.convert("RGB").quantize(
                        colors=256,
                        method=Image.Quantize.FASTOCTREE,
                        dither=Image.Dither.FLOYDSTEINBERG,
                    )
                )
    return prepared, use_alpha


def convert_ugoira_zip_to_gif(
    zip_path: p.Path | str,
    *,
    target_path: p.Path | str | None = None,
    post_id: int | None = None,
    duration_s: float = 0.0,
    api_delay_fetcher: t.Callable[[int], t.Sequence[int] | None] | None = None,
    default_fps: int = DEFAULT_UGOIRA_FPS,
    remove_source: bool = True,
) -> UgoiraConvertResult:
    """Convert a Danbooru ugoira ZIP archive into an animated GIF."""
    source_zip = p.Path(zip_path)
    if not source_zip.is_file():
        raise FileNotFoundError(f"ugoira zip not found: {source_zip}")
    gif_path = p.Path(target_path) if target_path is not None else source_zip.with_suffix(".gif")
    gif_path.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(source_zip, "r") as zf:
        frame_names, json_entry = _collect_zip_entries(zf)
        if not frame_names:
            raise ValueError(f"ugoira zip contains no image frames: {source_zip}")
        json_bytes = zf.read(json_entry) if json_entry is not None else None
        ordered_names, raw_delays, delay_source = resolve_ugoira_frame_delays(
            frame_names,
            json_bytes,
            post_id=post_id,
            duration_s=duration_s,
            api_delay_fetcher=api_delay_fetcher,
            default_fps=default_fps,
        )
        frames, use_alpha = _prepare_frames(zf, ordered_names)

    gif_delays = quantize_gif_delays_ms(raw_delays)
    tmp_path = gif_path.with_name(f".{gif_path.stem}.{os.getpid()}.{threading.get_ident()}.tmp.gif")
    try:
        save_kwargs: dict[str, t.Any] = {
            "format": "GIF",
            "save_all": True,
            "append_images": frames[1:],
            "duration": gif_delays,
            "loop": DEFAULT_GIF_LOOP,
            "optimize": True,
        }
        if use_alpha:
            save_kwargs["disposal"] = 2
        frames[0].save(tmp_path, **save_kwargs)
        for frame in frames:
            frame.close()
        if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            raise OSError(f"generated GIF is empty: {tmp_path}")
        tmp_path.replace(gif_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    removed_source = False
    if remove_source and source_zip.resolve() != gif_path.resolve():
        source_zip.unlink(missing_ok=True)
        removed_source = not source_zip.exists()

    return UgoiraConvertResult(
        zip_path=source_zip,
        gif_path=gif_path,
        frame_count=len(frames),
        delays_ms=tuple(gif_delays),
        delay_source=delay_source,
        removed_source=removed_source,
    )


__all__ = [
    "DEFAULT_GIF_LOOP",
    "DEFAULT_UGOIRA_FPS",
    "MIN_GIF_FRAME_DELAY_MS",
    "UgoiraConvertResult",
    "convert_ugoira_zip_to_gif",
    "parse_animation_json_frames",
    "quantize_gif_delays_ms",
    "resolve_ugoira_frame_delays",
]
