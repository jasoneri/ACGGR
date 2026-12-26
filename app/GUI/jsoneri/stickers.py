from __future__ import annotations

from PySide6.QtCore import QFile

from core import ori_path

from .models import ServiceCardState

PALACE_ARCHETYPES: tuple[str, ...] = ("image", "music", "bedroom", "activity", "bot")
PALACE_STICKER_STATES: tuple[str, ...] = ("online", "checking", "offline", "locked")

_BEDROOM_TOKENS = frozenset(
    {
        "bedroom",
        "room",
        "cozy",
        "cozy-room",
        "home",
        "house",
        "nest",
        "dorm",
        "game",
        "handheld",
        "doll",
        "palace-room",
    }
)
_KNOWN_TOKEN_MAP: dict[str, str] = {
    "raw-image": "image",
    "image": "image",
    "img": "image",
    "music": "music",
    "intermediary": "activity",
    "activity": "activity",
    "ai-tools": "bot",
    "bot": "bot",
}
_BEDROOM_KEYWORDS: tuple[str, ...] = (
    "cozy",
    "room",
    "bedroom",
    "home",
    "nest",
    "boudoir",
    "dorm",
    "doll",
    "cabin",
    "loft",
    "game",
    "handheld",
    "小窝",
    "卧室",
)
_IMAGE_KEYWORDS: tuple[str, ...] = (
    "img",
    "image",
    "gallery",
    "photo",
    "illust",
    "danbooru",
    "pixiv",
    "画",
    "图",
)
_MUSIC_KEYWORDS: tuple[str, ...] = (
    "music",
    "μs",
    "uspalace",
    "audio",
    "song",
    "radio",
    "音",
    "乐",
)
_BOT_KEYWORDS: tuple[str, ...] = (
    "bot",
    "ai",
    "agent",
    "auto",
    "llm",
)


def resolve_palace_archetype(icon_token: str, service_name: str = "", label: str = "") -> str:
    token = str(icon_token or "").strip().casefold().replace("_", "-")
    if token in _BEDROOM_TOKENS:
        return "bedroom"
    mapped = _KNOWN_TOKEN_MAP.get(token)
    if mapped is not None:
        return mapped

    haystack = f"{service_name} {label}".casefold()
    if any(keyword in haystack for keyword in _BEDROOM_KEYWORDS):
        return "bedroom"
    if any(keyword in haystack for keyword in _IMAGE_KEYWORDS):
        return "image"
    if any(keyword in haystack for keyword in _MUSIC_KEYWORDS):
        return "music"
    if any(keyword in haystack for keyword in _BOT_KEYWORDS):
        return "bot"
    return "activity"


def resolve_palace_sticker_state(card_state: ServiceCardState | str, *, checking: bool = False) -> str:
    if checking:
        return "checking"
    if card_state == ServiceCardState.PLACEHOLDER:
        return "locked"
    if card_state == ServiceCardState.INVALID:
        return "offline"
    if card_state in {ServiceCardState.SUCCESS, ServiceCardState.NORMAL}:
        return "online"

    raw = str(getattr(card_state, "value", card_state) or "").strip().casefold()
    if raw == "checking":
        return "checking"
    if raw in {"lockcard", "lock", "locked", "placeholder"}:
        return "locked"
    if raw in {"invalidcard", "invalid", "offline"}:
        return "offline"
    return "online"


def _resolve_sticker_asset(filename: str) -> str:
    qrc_path = f":/jsoneri/stickers/{filename}"
    if QFile.exists(qrc_path):
        return qrc_path
    return str(ori_path.joinpath("res", "jsoneri", "stickers", filename))


def _normalize_archetype_state(archetype: str, state: str) -> tuple[str, str]:
    arch = str(archetype or "").strip().casefold()
    if arch not in PALACE_ARCHETYPES:
        arch = "activity"
    st = str(state or "").strip().casefold()
    if st not in PALACE_STICKER_STATES:
        st = "online"
    return arch, st


def _ensure_qrc_registered() -> None:
    try:
        import res.material_ct as _material_ct  # noqa: F401
    except ImportError:
        pass


def resolve_palace_sticker_trilayers(archetype: str, state: str) -> tuple[str, str, str]:
    arch, st = _normalize_archetype_state(archetype, state)
    _ensure_qrc_registered()
    border_source = _resolve_sticker_asset(f"border_{arch}_{st}.svg")
    base_source = _resolve_sticker_asset(f"base_{st}.svg")
    prop_source = _resolve_sticker_asset(f"prop_{arch}_{st}.svg")
    return border_source, base_source, prop_source


def resolve_palace_sticker_layers(archetype: str, state: str) -> tuple[str, str]:
    _, base_source, prop_source = resolve_palace_sticker_trilayers(archetype, state)
    return base_source, prop_source


def resolve_palace_sticker_source(archetype: str, state: str) -> str:
    return resolve_palace_sticker_layers(archetype, state)[0]
