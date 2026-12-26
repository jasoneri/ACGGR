from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import re
import typing as t

from core.script.image.anima import anima_spec
from core.script.image.danbooru.models import DanbooruAutocompleteCandidate, DanbooruPost
from core.script.image.danbooru.tag_prompt import NOISE_TAG_BLACKLIST

from .comfy.fav_chips import default_section_for_group

CATEGORY_GENERAL = 0
CATEGORY_ARTIST = 1
CATEGORY_COPYRIGHT = 3
CATEGORY_CHARACTER = 4
CATEGORY_META = 5

VALID_CATEGORIES = frozenset({
    CATEGORY_GENERAL,
    CATEGORY_ARTIST,
    CATEGORY_COPYRIGHT,
    CATEGORY_CHARACTER,
    CATEGORY_META,
})

_SECTION_TO_CATEGORY: dict[str, int] = {
    "body": CATEGORY_GENERAL,
    "subject": CATEGORY_GENERAL,
    "artist": CATEGORY_ARTIST,
    "series": CATEGORY_COPYRIGHT,
    "copyright": CATEGORY_COPYRIGHT,
    "character": CATEGORY_CHARACTER,
    "prefix": CATEGORY_META,
    "meta": CATEGORY_META,
}

_ALIAS_SPLIT_RE = re.compile(r"[,，、/|;；\n]+")
_POST_COUNT_RE = re.compile(r"^\s*([\d.]+)\s*([kKmMbB]?)\s*$")

MATCH_TIER_EXACT = 0
MATCH_TIER_PREFIX = 1
MATCH_TIER_CONTAINS = 2
MATCH_TIER_FUZZY = 3


def category_bar_color(category: int | None, *, is_dark: bool) -> str:
    """Return the Danbooru standard 5-category color (reusing ``anima_spec``)."""
    resolved = category if category in VALID_CATEGORIES else CATEGORY_GENERAL
    return anima_spec.category_color(resolved, is_dark)


def parse_post_count_text(text: object) -> int:
    """Parse Danbooru post count badges like ``1.2M``, ``34k``, ``820``."""
    raw = str(text or "").strip().replace(",", "")
    if not raw:
        return 0
    match = _POST_COUNT_RE.match(raw)
    if match is None:
        return 0
    base = float(match.group(1))
    unit = match.group(2).lower()
    multiplier = {"": 1, "k": 1_000, "m": 1_000_000, "b": 1_000_000_000}[unit]
    return max(0, int(round(base * multiplier)))


def format_post_count(count: int) -> str:
    """Compact human-readable post count for dropdown badges."""
    value = int(count or 0)
    if value <= 0:
        return ""
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}k" if value < 100_000 else f"{value // 1_000}k"
    return str(value)


def split_aliases(raw: object) -> tuple[str, ...]:
    text = str(raw or "").strip()
    if not text:
        return ()
    parts: list[str] = []
    seen: set[str] = set()
    for chunk in [text, *_ALIAS_SPLIT_RE.split(text)]:
        cleaned = " ".join(chunk.split())
        key = cleaned.casefold()
        if cleaned and key not in seen:
            seen.add(key)
            parts.append(cleaned)
    return tuple(parts)


@dataclass(slots=True)
class TagEntry:
    tag: str
    category: int = CATEGORY_GENERAL
    post_count: int = 0
    aliases: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    display_alias: str = ""
    from_user: bool = False


@dataclass(frozen=True, slots=True)
class TagSuggestion:
    tag: str
    category: int
    post_count: int
    display_label: str
    matched_alias: str = ""
    match_tier: int = MATCH_TIER_CONTAINS
    fuzzy_score: float = 0.0

    @property
    def count_text(self) -> str:
        return format_post_count(self.post_count)


@dataclass(frozen=True, slots=True)
class RelatedTagItem:
    tag: str
    category: int
    alias: str = ""
    score: int = 0

    @property
    def chip_text(self) -> str:
        if self.alias and self.alias.casefold() != self.tag.casefold():
            return f"{self.alias} · {self.tag}"
        return self.tag


# Curated high-frequency Danbooru tags across all 5 categories with Chinese
# colloquial aliases / nicknames, popularity counts, and related-tag links.
# User translate_map, favorites, history, loaded posts, and remote autocomplete
# candidates are merged on top of this seed.
_SEED_TAGS: tuple[tuple[str, int, int, tuple[str, ...], tuple[str, ...]], ...] = (
    # --- General (0, Blue) ---
    ("1girl", CATEGORY_GENERAL, 5_600_000, ("单人", "单女", "少女", "一个女孩"), ("solo", "long_hair", "looking_at_viewer", "smile", "school_uniform")),
    ("solo", CATEGORY_GENERAL, 4_700_000, ("单人", "独自"), ("1girl", "looking_at_viewer", "portrait", "upper_body")),
    ("long_hair", CATEGORY_GENERAL, 4_100_000, ("长发", "大长发"), ("1girl", "twintails", "ponytail", "hair_ornament", "blonde_hair")),
    ("short_hair", CATEGORY_GENERAL, 2_300_000, ("短发", "齐耳短发"), ("1girl", "bob_cut", "hair_ornament", "looking_at_viewer")),
    ("twintails", CATEGORY_GENERAL, 1_150_000, ("双马尾", "双尾"), ("long_hair", "hair_ribbon", "1girl", "hatsune_miku")),
    ("ponytail", CATEGORY_GENERAL, 860_000, ("马尾", "单马尾", "高马尾"), ("long_hair", "side_ponytail", "hair_ribbon", "1girl")),
    ("white_hair", CATEGORY_GENERAL, 790_000, ("白发", "白毛", "银发"), ("red_eyes", "long_hair", "1girl", "cat_ears")),
    ("silver_hair", CATEGORY_GENERAL, 420_000, ("银发", "银毛", "白毛"), ("white_hair", "blue_eyes", "long_hair")),
    ("blonde_hair", CATEGORY_GENERAL, 1_320_000, ("金发", "黄毛"), ("blue_eyes", "long_hair", "twintails")),
    ("black_hair", CATEGORY_GENERAL, 1_650_000, ("黑发", "黑长直"), ("long_hair", "school_uniform", "red_eyes")),
    ("blue_eyes", CATEGORY_GENERAL, 1_900_000, ("蓝眼", "蓝瞳", "碧眼"), ("blonde_hair", "looking_at_viewer", "1girl")),
    ("red_eyes", CATEGORY_GENERAL, 1_450_000, ("红眼", "红瞳", "赤瞳"), ("white_hair", "black_hair", "looking_at_viewer")),
    ("looking_at_viewer", CATEGORY_GENERAL, 3_600_000, ("看镜头", "直视", "正视"), ("1girl", "solo", "smile", "blush")),
    ("smile", CATEGORY_GENERAL, 2_850_000, ("微笑", "笑容", "笑"), ("1girl", "looking_at_viewer", "blush", "open_mouth")),
    ("blush", CATEGORY_GENERAL, 2_400_000, ("脸红", "害羞", "红晕"), ("1girl", "smile", "looking_at_viewer", "embarrassed")),
    ("school_uniform", CATEGORY_GENERAL, 1_380_000, ("校服", "制服", "jk", "学生服"), ("serafuku", "pleated_skirt", "blazer", "necktie", "white_thighhighs")),
    ("serafuku", CATEGORY_GENERAL, 740_000, ("水手服", "jk制服", "水手校服"), ("school_uniform", "sailor_collar", "pleated_skirt", "neckerchief")),
    ("sailor_collar", CATEGORY_GENERAL, 620_000, ("水手领", "水手服"), ("serafuku", "school_uniform", "neckerchief")),
    ("swimsuit", CATEGORY_GENERAL, 980_000, ("泳装", "泳衣", "水着"), ("bikini", "school_swimsuit", "beach", "summer", "one-piece_swimsuit")),
    ("bikini", CATEGORY_GENERAL, 860_000, ("比基尼", "分体泳衣", "泳装"), ("swimsuit", "beach", "ocean", "wet")),
    ("maid", CATEGORY_GENERAL, 520_000, ("女仆", "女仆装"), ("maid_headdress", "apron", "frills", "white_thighhighs")),
    ("dress", CATEGORY_GENERAL, 1_620_000, ("连衣裙", "礼服", "裙子"), ("white_dress", "frills", "ribbon", "flowers")),
    ("white_dress", CATEGORY_GENERAL, 460_000, ("白裙", "白色连衣裙", "白礼服"), ("dress", "sundress", "flowers", "sunlight")),
    ("kimono", CATEGORY_GENERAL, 510_000, ("和服", "浴衣"), ("japanese_clothes", "obi", "hair_ornament", "cherry_blossoms")),
    ("white_thighhighs", CATEGORY_GENERAL, 490_000, ("白丝", "白色过膝袜", "白袜", "过膝白丝"), ("thighhighs", "zettai_ryouiki", "school_uniform", "maid", "pleated_skirt")),
    ("black_thighhighs", CATEGORY_GENERAL, 560_000, ("黑丝", "黑色过膝袜", "黑袜", "过膝黑丝"), ("thighhighs", "pantyhose", "zettai_ryouiki", "school_uniform")),
    ("thighhighs", CATEGORY_GENERAL, 1_420_000, ("过膝袜", "长筒袜", "丝袜", "大腿袜"), ("white_thighhighs", "black_thighhighs", "zettai_ryouiki", "garter_straps")),
    ("pantyhose", CATEGORY_GENERAL, 430_000, ("连裤袜", "丝袜", "黑丝连裤袜"), ("black_pantyhose", "black_thighhighs", "office_lady", "skirt")),
    ("black_pantyhose", CATEGORY_GENERAL, 310_000, ("黑丝", "黑色连裤袜", "黑连裤袜"), ("pantyhose", "black_thighhighs", "high_heels")),
    ("cat_ears", CATEGORY_GENERAL, 820_000, ("猫耳", "猫娘", "兽耳"), ("cat_tail", "animal_ears", "cat_girl", "1girl")),
    ("fox_ears", CATEGORY_GENERAL, 350_000, ("狐耳", "狐狸耳", "狐娘"), ("fox_tail", "animal_ears", "kimono")),
    ("bunny_ears", CATEGORY_GENERAL, 390_000, ("兔耳", "兔女郎", "兔子耳"), ("playboy_bunny", "black_pantyhose", "leotard")),
    ("playboy_bunny", CATEGORY_GENERAL, 260_000, ("兔女郎", "兔女郎装"), ("bunny_ears", "black_pantyhose", "cuffs", "bowtie")),
    ("wings", CATEGORY_GENERAL, 910_000, ("翅膀", "羽翼", "天使翅膀"), ("angel_wings", "feathers", "halo", "sky")),
    ("halo", CATEGORY_GENERAL, 440_000, ("光环", "头顶光环", "天使环"), ("blue_archive", "angel_wings", "1girl")),
    ("glasses", CATEGORY_GENERAL, 890_000, ("眼镜", "眼镜娘"), ("semi-rimless_eyewear", "school_uniform", "1girl")),
    ("choker", CATEGORY_GENERAL, 540_000, ("项圈", "颈环", "颈带"), ("ribbon", "black_choker", "collarbone")),
    ("hoodie", CATEGORY_GENERAL, 360_000, ("卫衣", "连帽衫", "帽衫"), ("jacket", "casual", "headphones")),
    ("headphones", CATEGORY_GENERAL, 240_000, ("耳机", "头戴耳机"), ("hoodie", "music", "casual")),
    ("katana", CATEGORY_GENERAL, 330_000, ("武士刀", "太刀", "日本刀"), ("sword", "weapon", "kimono")),
    ("gun", CATEGORY_GENERAL, 480_000, ("枪", "枪械", "步枪"), ("weapon", "blue_archive", "assault_rifle")),
    ("sunset", CATEGORY_GENERAL, 290_000, ("日落", "黄昏", "夕阳"), ("sky", "clouds", "backlighting", "outdoors")),
    ("night_sky", CATEGORY_GENERAL, 310_000, ("夜空", "星空", "夜晚"), ("starry_sky", "moon", "outdoors", "glowing")),
    ("cherry_blossoms", CATEGORY_GENERAL, 380_000, ("樱花", "落樱"), ("petals", "spring", "school_uniform", "kimono")),
    ("backlighting", CATEGORY_GENERAL, 270_000, ("逆光", "背光", "光晕"), ("sunlight", "lens_flare", "sunset")),
    ("cyberpunk", CATEGORY_GENERAL, 140_000, ("赛博朋克", "霓虹", "科幻"), ("neon_lights", "cityscape", "night")),
    ("chibi", CATEGORY_GENERAL, 590_000, ("Q版", "二头身", "小人"), ("cute", "simple_background", "full_body")),
    ("monochrome", CATEGORY_GENERAL, 760_000, ("黑白", "单色", "漫画风"), ("greyscale", "lineart", "sketch")),
    ("watercolor_(medium)", CATEGORY_GENERAL, 185_000, ("水彩", "水彩风"), ("traditional_media", "soft_lighting", "painting")),
    # --- Copyright / Series (3, Purple) ---
    ("blue_archive", CATEGORY_COPYRIGHT, 380_000, ("蔚蓝档案", "碧蓝档案", "ba", "档"), ("halo", "shiroko_(blue_archive)", "aris_(blue_archive)", "hina_(blue_archive)", "hoshino_(blue_archive)", "yuuka_(blue_archive)", "school_uniform")),
    ("genshin_impact", CATEGORY_COPYRIGHT, 470_000, ("原神", "原", "op"), ("furina_(genshin_impact)", "raiden_shogun", "hu_tao_(genshin_impact)", "nahida_(genshin_impact)", "ganyu_(genshin_impact)")),
    ("honkai:_star_rail", CATEGORY_COPYRIGHT, 240_000, ("星穹铁道", "崩坏星穹铁道", "崩铁", "星铁", "hsr"), ("firefly_(honkai:_star_rail)", "kafka_(honkai:_star_rail)", "silver_wolf_(honkai:_star_rail)", "march_7th_(honkai:_star_rail)")),
    ("arknights", CATEGORY_COPYRIGHT, 270_000, ("明日方舟", "方舟", "舟游"), ("amiya_(arknights)", "texas_(arknights)", "surtr_(arknights)", "animal_ears")),
    ("touhou", CATEGORY_COPYRIGHT, 960_000, ("东方", "东方project", "车万"), ("hakurei_reimu", "kirisame_marisa", "remilia_scarlet", "flandre_scarlet")),
    ("vocaloid", CATEGORY_COPYRIGHT, 390_000, ("v家", "术力口", "初音家族"), ("hatsune_miku", "kagamine_rin", "megurine_luka", "twintails")),
    ("azur_lane", CATEGORY_COPYRIGHT, 250_000, ("碧蓝航线", "舰b", "瓜游"), ("bremerton_(azur_lane)", "taihou_(azur_lane)", "swimsuit")),
    ("fate/grand_order", CATEGORY_COPYRIGHT, 420_000, ("fgo", "命运冠位指定", "型月"), ("artoria_pendragon_(fate)", "jeanne_d'arc_(fate)", "mash_kyrielight")),
    ("hololive", CATEGORY_COPYRIGHT, 350_000, ("杏", "holo", "虚拟主播"), ("hoshimachi_suisei", "gawr_gura", "houshou_marine")),
    ("zenless_zone_zero", CATEGORY_COPYRIGHT, 130_000, ("绝区零", "zzz"), ("ellen_joe", "miyabi_(zenless_zone_zero)", "nicole_demara")),
    ("sousou_no_frieren", CATEGORY_COPYRIGHT, 95_000, ("葬送的芙莉莲", "芙莉莲"), ("frieren", "fern_(sousou_no_frieren)", "elf")),
    ("bocchi_the_rock!", CATEGORY_COPYRIGHT, 110_000, ("孤独摇滚", "波奇酱"), ("gotoh_hitori", "kita_ikuyo", "yamada_ryo")),
    ("girls_band_cry", CATEGORY_COPYRIGHT, 52_000, ("gbc", "哭泣少女乐队"), ("iseri_nina", "kawaragi_momoka")),
    ("bang_dream!", CATEGORY_COPYRIGHT, 145_000, ("邦邦", "邦多利", "mygo"), ("chihaya_anon", "takamatsu_tomori", "togawa_sakiko")),
    ("pokemon", CATEGORY_COPYRIGHT, 580_000, ("宝可梦", "口袋妖怪", "精灵宝可梦"), ("pikachu", "eevee", "lillie_(pokemon)")),
    ("neon_genesis_evangelion", CATEGORY_COPYRIGHT, 135_000, ("eva", "新世纪福音战士"), ("ayanami_rei", "souryuu_asuka_langley", "plugsuit")),
    # --- Character (4, Green) ---
    ("hatsune_miku", CATEGORY_CHARACTER, 260_000, ("初音", "初音未来", "miku", "葱娘"), ("vocaloid", "twintails", "aqua_hair", "necktie")),
    ("shiroko_(blue_archive)", CATEGORY_CHARACTER, 24_000, ("白子", "砂狼白子", "狼师白子"), ("blue_archive", "halo", "wolf_ears", "scarf", "grey_hair")),
    ("aris_(blue_archive)", CATEGORY_CHARACTER, 22_000, ("爱丽丝", "天童爱丽丝", "王女"), ("blue_archive", "halo", "long_hair", "black_hair", "blue_eyes")),
    ("hina_(blue_archive)", CATEGORY_CHARACTER, 27_000, ("日奈", "空崎日奈", "大魔王"), ("blue_archive", "halo", "white_hair", "purple_eyes", "horns")),
    ("hoshino_(blue_archive)", CATEGORY_CHARACTER, 25_000, ("星野", "小鸟游星野", "大叔"), ("blue_archive", "halo", "pink_hair", "heterochromia", "ahoge")),
    ("yuuka_(blue_archive)", CATEGORY_CHARACTER, 26_000, ("优香", "早濑优香", "100kg"), ("blue_archive", "halo", "twintails", "purple_hair", "school_uniform")),
    ("asuna_(blue_archive)", CATEGORY_CHARACTER, 21_000, ("明日奈", "一之濑明日奈", "兔女郎明日奈"), ("blue_archive", "playboy_bunny", "bunny_ears", "long_hair")),
    ("furina_(genshin_impact)", CATEGORY_CHARACTER, 34_000, ("芙宁娜", "芙芙", "水神"), ("genshin_impact", "top_hat", "white_hair", "heterochromia", "blue_eyes")),
    ("raiden_shogun", CATEGORY_CHARACTER, 45_000, ("雷电将军", "雷神", "巴尔泽布", "影"), ("genshin_impact", "purple_hair", "braid", "kimono", "katana")),
    ("hu_tao_(genshin_impact)", CATEGORY_CHARACTER, 42_000, ("胡桃", "堂主"), ("genshin_impact", "twintails", "brown_hair", "red_eyes", "hat")),
    ("ganyu_(genshin_impact)", CATEGORY_CHARACTER, 36_000, ("甘雨", "椰羊"), ("genshin_impact", "blue_hair", "horns", "black_pantyhose")),
    ("firefly_(honkai:_star_rail)", CATEGORY_CHARACTER, 28_000, ("流萤", "萤宝", "萨姆"), ("honkai:_star_rail", "silver_hair", "hairband", "dress")),
    ("kafka_(honkai:_star_rail)", CATEGORY_CHARACTER, 24_000, ("卡芙卡", "卡妈"), ("honkai:_star_rail", "purple_hair", "sunglasses", "black_pantyhose")),
    ("silver_wolf_(honkai:_star_rail)", CATEGORY_CHARACTER, 19_000, ("银狼", "骇客银狼"), ("honkai:_star_rail", "silver_hair", "jacket", "bubble_gum")),
    ("frieren", CATEGORY_CHARACTER, 44_000, ("芙莉莲", "老登精灵"), ("sousou_no_frieren", "white_hair", "twintails", "pointy_ears", "staff")),
    ("gotoh_hitori", CATEGORY_CHARACTER, 38_000, ("后藤一里", "波奇", "波奇酱", "小孤独"), ("bocchi_the_rock!", "pink_hair", "track_jacket", "guitar")),
    ("hakurei_reimu", CATEGORY_CHARACTER, 125_000, ("灵梦", "博丽灵梦", "红白"), ("touhou", "hair_ribbon", "miko", "red_ribbon")),
    ("kirisame_marisa", CATEGORY_CHARACTER, 108_000, ("魔理沙", "雾雨魔理沙", "黑白"), ("touhou", "witch_hat", "blonde_hair", "broom")),
    ("hoshimachi_suisei", CATEGORY_CHARACTER, 39_000, ("星街彗星", "星街", "彗酱"), ("hololive", "blue_hair", "side_ponytail", "beret")),
    ("ellen_joe", CATEGORY_CHARACTER, 21_000, ("艾莲", "艾莲乔", "鲨鱼妹"), ("zenless_zone_zero", "shark_tail", "maid", "black_hair")),
    ("ayanami_rei", CATEGORY_CHARACTER, 48_000, ("绫波丽", "绫波零", "丽"), ("neon_genesis_evangelion", "blue_hair", "red_eyes", "short_hair", "plugsuit")),
    ("souryuu_asuka_langley", CATEGORY_CHARACTER, 56_000, ("明日香", "惣流明日香"), ("neon_genesis_evangelion", "orange_hair", "plugsuit", "hair_ornament")),
    # --- Artist (1, Red) ---
    ("wlop", CATEGORY_ARTIST, 4_800, ("鬼刀", "王凌"), ("painterly", "backlighting", "dress", "highres")),
    ("ask_(askzy)", CATEGORY_ARTIST, 3_600, ("ask", "ask太太"), ("arknights", "genshin_impact", "white_hair", "highres")),
    ("yoneyama_mai", CATEGORY_ARTIST, 2_900, ("米山舞", "米山"), ("colorful", "dynamic_pose", "highres")),
    ("mika_pikazo", CATEGORY_ARTIST, 3_400, ("mika", "米卡", "色彩魔术师"), ("colorful", "vibrant", "highres")),
    ("kantoku", CATEGORY_ARTIST, 9_500, ("监督", "变态王子画师"), ("plaid", "school_uniform", "1girl")),
    ("rella", CATEGORY_ARTIST, 4_100, ("rella太太", "蕾拉"), ("hatsune_miku", "vocaloid", "backlighting")),
    ("lm7_(op-center)", CATEGORY_ARTIST, 2_400, ("lm7", "lavenders"), ("arknights", "painterly", "jacket")),
    ("liduke", CATEGORY_ARTIST, 2_200, ("利杜克", "杜克"), ("arknights", "w_(arknights)", "red_eyes")),
    ("anmi", CATEGORY_ARTIST, 4_500, ("anmi太太", "安米"), ("girls'_frontline", "dress", "soft_lighting")),
    ("ciloranko", CATEGORY_ARTIST, 1_900, ("cilo", "油画风画师"), ("painterly", "dress", "blush")),
    ("dino_(dinoartforame)", CATEGORY_ARTIST, 2_700, ("dino", "恐龙画师"), ("blue_archive", "1girl", "school_uniform")),
    ("krenz_cushart", CATEGORY_ARTIST, 1_500, ("k大", "krenz"), ("dynamic_pose", "highres")),
    # --- Meta (5, Orange) ---
    ("highres", CATEGORY_META, 4_300_000, ("高分辨率", "高清", "大图"), ("absurdres", "commentary_request", "1girl")),
    ("absurdres", CATEGORY_META, 2_100_000, ("超高分辨率", "超高清", "4k"), ("highres", "incredibly_absurdres")),
    ("official_art", CATEGORY_META, 640_000, ("官方图", "官图", "立绘"), ("highres", "blue_archive", "genshin_impact")),
    ("translated", CATEGORY_META, 720_000, ("已翻译", "汉化", "翻译"), ("comic", "translation_request")),
    ("comic", CATEGORY_META, 890_000, ("漫画", "四格", "条漫"), ("4koma", "translated", "speech_bubble")),
    ("animated", CATEGORY_META, 260_000, ("动图", "动画", "gif"), ("animated_gif", "video", "looping_animation")),
    ("transparent_background", CATEGORY_META, 310_000, ("透明背景", "免抠", "png透明"), ("simple_background", "solo")),
    ("wallpaper", CATEGORY_META, 195_000, ("壁纸", "桌面壁纸", "横图"), ("wide_shot", "highres", "scenery")),
)


def _is_subsequence(needle: str, haystack: str) -> bool:
    if not needle or len(needle) > len(haystack):
        return False
    it = iter(haystack)
    return all(ch in it for ch in needle)


def _match_text(query_lower: str, candidate_text: str) -> tuple[int, float] | None:
    """Return ``(tier, fuzzy_score)`` or ``None`` if no match."""
    cand = candidate_text.casefold()
    if not cand or not query_lower:
        return None
    if query_lower == cand:
        return MATCH_TIER_EXACT, 1.0
    if cand.startswith(query_lower):
        return MATCH_TIER_PREFIX, 1.0
    if query_lower in cand:
        return MATCH_TIER_CONTAINS, 1.0
    if len(query_lower) >= 2:
        if _is_subsequence(query_lower, cand):
            # Prefer denser subsequences.
            density = len(query_lower) / max(len(cand), 1)
            return MATCH_TIER_FUZZY, 0.55 + 0.40 * density
        # Typo / character-similarity match (works for both Chinese & English).
        if abs(len(query_lower) - len(cand)) <= max(4, len(query_lower)):
            ratio = SequenceMatcher(None, query_lower, cand).ratio()
            threshold = 0.62 if len(query_lower) >= 3 else 0.72
            if ratio >= threshold:
                return MATCH_TIER_FUZZY, ratio
    return None


def split_active_token(raw_text: str) -> tuple[str, str]:
    """Split search input into ``(leading_prefix_with_space, active_token)``."""
    text = str(raw_text or "")
    if not text or text.endswith(" "):
        return text, ""
    idx = text.rfind(" ")
    if idx < 0:
        return "", text
    return text[: idx + 1], text[idx + 1 :]


def apply_completion_token(current_text: str, origin_tag: str) -> str:
    """Insert ``origin_tag`` replacing only the active trailing token if multi-tag."""
    origin = " ".join(str(origin_tag or "").split())
    if not origin:
        return str(current_text or "")
    # If the selected origin is already a multi-token saved search (history/favorite),
    # replace the whole input cleanly.
    if " " in origin:
        return origin
    prefix, _token = split_active_token(current_text)
    if not prefix.strip():
        return origin
    existing_tokens = prefix.strip().split()
    if origin in existing_tokens:
        return " ".join(existing_tokens)
    return f"{' '.join(existing_tokens)} {origin}"


class DanbooruTagCatalog:
    """Unified local catalog for Danbooru tag autocomplete and related tags.

    Merges:
    - curated built-in Chinese colloquial/alias + 5-category seed lexicon
    - user ``danbooru_cfg`` translate_map, favorites (with group section hints), and history
    - dynamically learned tags + co-occurrence counts from loaded ``DanbooruPost`` lists
    - dynamically learned categories & post counts from remote ``DanbooruAutocompleteCandidate``
    """

    def __init__(self, *, include_seed: bool = True):
        self._entries: dict[str, TagEntry] = {}
        self._spaced_entries: dict[str, TagEntry] = {}
        self._alias_entries: dict[str, list[TagEntry]] = {}
        self._cooccurrence: dict[str, Counter[str]] = {}
        self._ingested_post_keys: set[tuple[int, str]] = set()
        self._favorite_group_siblings: dict[str, list[str]] = {}
        self._user_terms_order: list[str] = []
        if include_seed:
            self._load_seed()

    def _load_seed(self) -> None:
        for tag, category, post_count, aliases, related in _SEED_TAGS:
            entry = self._ensure_entry(tag, category=category, post_count=post_count)
            self._merge_aliases(entry, aliases)
            self._index_entry_aliases(entry)
            if aliases and not entry.display_alias:
                entry.display_alias = aliases[0]
            for rel in related:
                if rel not in entry.related:
                    entry.related.append(rel)

    def _ensure_entry(
        self,
        tag: str,
        *,
        category: int | None = None,
        post_count: int = 0,
        from_user: bool = False,
    ) -> TagEntry:
        canonical = " ".join(str(tag or "").split())
        if not canonical:
            raise ValueError("tag cannot be empty")
        key = canonical.casefold()
        existing = self._entries.get(key)
        if existing is None:
            resolved_cat = category if category in VALID_CATEGORIES else self._infer_default_category(canonical)
            existing = TagEntry(
                tag=canonical,
                category=resolved_cat,
                post_count=max(0, int(post_count or 0)),
                from_user=from_user,
            )
            self._entries[key] = existing
            spaced_key = key.replace("_", " ")
            prev_spaced = self._spaced_entries.get(spaced_key)
            if prev_spaced is None or existing.post_count > prev_spaced.post_count:
                self._spaced_entries[spaced_key] = existing
            return existing
        if category in VALID_CATEGORIES and (existing.category == CATEGORY_GENERAL or category != CATEGORY_GENERAL):
            existing.category = category
        if int(post_count or 0) > existing.post_count:
            existing.post_count = int(post_count)
        if from_user:
            existing.from_user = True
        return existing

    @staticmethod
    def _infer_default_category(tag: str) -> int:
        lower = tag.casefold()
        if lower.startswith("@"):
            return CATEGORY_ARTIST
        normalized = anima_spec.normalize_tag(lower)
        if normalized in anima_spec.META_TAGS or anima_spec.is_prefix_tag(normalized):
            return CATEGORY_META
        return CATEGORY_GENERAL

    @staticmethod
    def _merge_aliases(entry: TagEntry, aliases: t.Iterable[str], *, primary: bool = False) -> None:
        existing_lower = {a.casefold() for a in entry.aliases}
        first_alias = ""
        for raw in aliases:
            for piece in split_aliases(raw):
                if piece.casefold() == entry.tag.casefold():
                    continue
                if not first_alias:
                    first_alias = piece
                if piece.casefold() not in existing_lower:
                    entry.aliases.append(piece)
                    existing_lower.add(piece.casefold())
        if primary and first_alias:
            entry.display_alias = first_alias
        elif not entry.display_alias and first_alias:
            entry.display_alias = first_alias

    def _index_entry_aliases(self, entry: TagEntry) -> None:
        for alias in entry.aliases:
            alias_key = alias.casefold()
            if not alias_key:
                continue
            bucket = self._alias_entries.setdefault(alias_key, [])
            if entry not in bucket:
                bucket.append(entry)

    def _lookup_exact(self, token: str) -> TagEntry | None:
        key = " ".join(str(token or "").split()).casefold()
        if not key:
            return None
        entry = self._entries.get(key)
        if entry is not None:
            return entry
        entry = self._spaced_entries.get(key)
        if entry is not None:
            return entry
        candidates = self._alias_entries.get(key)
        if not candidates:
            return None
        return min(
            candidates,
            key=lambda e: (-e.post_count, len(e.tag), e.tag.casefold()),
        )

    def register_tag(
        self,
        tag: str,
        *,
        category: int | None = None,
        post_count: int = 0,
        aliases: t.Iterable[str] = (),
        related: t.Iterable[str] = (),
        primary_alias: bool = False,
        from_user: bool = False,
    ) -> TagEntry:
        entry = self._ensure_entry(tag, category=category, post_count=post_count, from_user=from_user)
        self._merge_aliases(entry, aliases, primary=primary_alias)
        self._index_entry_aliases(entry)
        for rel in related:
            cleaned = " ".join(str(rel or "").split())
            if cleaned and cleaned != entry.tag and cleaned not in entry.related:
                entry.related.append(cleaned)
        return entry

    def sync_user_data(
        self,
        *,
        terms: t.Sequence[str] = (),
        translate_map: t.Mapping[str, str] | None = None,
        favorite_groups: t.Mapping[str, t.Sequence[str]] | None = None,
        group_sections: t.Mapping[str, str] | None = None,
    ) -> None:
        """Ingest user history, favorite groups, group-section hints, and translations."""
        ordered: list[str] = []
        seen: set[str] = set()
        for raw in terms:
            cleaned = " ".join(str(raw or "").split())
            if not cleaned:
                continue
            key = cleaned.casefold()
            if key not in seen:
                seen.add(key)
                ordered.append(cleaned)
            self._ensure_entry(cleaned, from_user=True)
        self._user_terms_order = ordered

        sections_map = dict(group_sections or {})
        self._favorite_group_siblings.clear()
        for group_name, group_tags in (favorite_groups or {}).items():
            section = sections_map.get(group_name) or default_section_for_group(group_name)
            inferred_cat = _SECTION_TO_CATEGORY.get(section)
            cleaned_group_tags: list[str] = []
            for raw_tag in group_tags or ():
                cleaned = " ".join(str(raw_tag or "").split())
                if not cleaned:
                    continue
                cleaned_group_tags.append(cleaned)
                self._ensure_entry(cleaned, category=inferred_cat, from_user=True)
            if len(cleaned_group_tags) > 1:
                for tag in cleaned_group_tags:
                    siblings = [other for other in cleaned_group_tags if other != tag]
                    self._favorite_group_siblings.setdefault(tag.casefold(), []).extend(siblings)

        for origin, translated in (translate_map or {}).items():
            cleaned_origin = " ".join(str(origin or "").split())
            cleaned_trans = " ".join(str(translated or "").split())
            if not cleaned_origin or not cleaned_trans:
                continue
            entry = self._ensure_entry(cleaned_origin, from_user=True)
            self._merge_aliases(entry, [cleaned_trans], primary=True)
            self._index_entry_aliases(entry)

    def ingest_candidates(self, candidates: t.Sequence[DanbooruAutocompleteCandidate]) -> None:
        """Learn categories, aliases, and post counts from remote Danbooru autocomplete."""
        for candidate in candidates or ():
            value = " ".join(str(candidate.value or "").split())
            if not value:
                continue
            aliases = [text for text in (candidate.antecedent, candidate.proper_name) if text]
            self.register_tag(
                value,
                category=candidate.category,
                post_count=parse_post_count_text(candidate.post_count_text),
                aliases=aliases,
            )

    @staticmethod
    def _post_dedupe_key(post: DanbooruPost) -> tuple[int, str]:
        post_id = int(getattr(post, "post_id", 0) or 0)
        md5 = str(getattr(post, "md5", "") or "").strip()
        if post_id > 0 or md5:
            return (post_id, md5)
        return (0, f"obj:{id(post)}")

    def ingest_posts(self, posts: t.Sequence[DanbooruPost]) -> int:
        """Learn exact tag categories and co-occurrence edges from loaded Danbooru posts.

        Idempotent: each post is ingested at most once (deduped by ``(post_id, md5)``),
        so repeated ``related_tags_for(..., posts=...)`` calls stay O(1) per already-seen
        post and never inflate co-occurrence counters.
        """
        group_fields = (
            ("tag_string_character", CATEGORY_CHARACTER),
            ("tag_string_artist", CATEGORY_ARTIST),
            ("tag_string_copyright", CATEGORY_COPYRIGHT),
            ("tag_string_general", CATEGORY_GENERAL),
            ("tag_string_meta", CATEGORY_META),
        )
        ingested_now = 0
        for post in posts or ():
            key = self._post_dedupe_key(post)
            if key in self._ingested_post_keys:
                continue
            self._ingested_post_keys.add(key)
            ingested_now += 1
            post_tags: list[str] = []
            for attr, cat in group_fields:
                raw_tags = str(getattr(post, attr, "") or "")
                for raw_tag in raw_tags.split():
                    cleaned = raw_tag.strip()
                    if not cleaned:
                        continue
                    self._ensure_entry(cleaned, category=cat)
                    if cleaned not in NOISE_TAG_BLACKLIST:
                        post_tags.append(cleaned)
            # Record co-occurrence among meaningful tags (cap per-post pairs for speed).
            focus_tags = post_tags[:24]
            for idx, src in enumerate(focus_tags):
                bucket = self._cooccurrence.setdefault(src.casefold(), Counter())
                for jdx, dst in enumerate(focus_tags):
                    if idx != jdx:
                        bucket[dst] += 1
        return ingested_now

    def category_of(self, tag: str) -> int:
        entry = self._entries.get(" ".join(str(tag or "").split()).casefold())
        if entry is not None:
            return entry.category
        return self._infer_default_category(tag)

    def entry_of(self, tag: str) -> TagEntry | None:
        return self._entries.get(" ".join(str(tag or "").split()).casefold())

    def display_label_for(self, entry: TagEntry, *, matched_alias: str = "") -> str:
        alias = matched_alias or entry.display_alias
        if alias and alias.casefold() != entry.tag.casefold():
            return f"{alias} · {entry.tag}"
        return entry.tag

    def suggestions_for_terms(self, terms: t.Sequence[str]) -> list[TagSuggestion]:
        """Build ordered suggestions for an explicit term list (e.g. history / favorite group)."""
        suggestions: list[TagSuggestion] = []
        seen: set[str] = set()
        for raw in terms:
            cleaned = " ".join(str(raw or "").split())
            if not cleaned:
                continue
            key = cleaned.casefold()
            if key in seen:
                continue
            seen.add(key)
            entry = self._ensure_entry(cleaned, from_user=True)
            suggestions.append(
                TagSuggestion(
                    tag=entry.tag,
                    category=entry.category,
                    post_count=entry.post_count,
                    display_label=self.display_label_for(entry),
                    matched_alias=entry.display_alias,
                    match_tier=MATCH_TIER_EXACT,
                    fuzzy_score=1.0,
                )
            )
        return suggestions

    def search(self, raw_query: str, *, limit: int = 15) -> list[TagSuggestion]:
        """Search tags with Chinese colloquial/alias/translation fuzzy matching.

        Ranked strictly by: ``exact -> prefix -> contains -> fuzzy``, tie-broken
        by ``post_count`` (popularity) descending.
        """
        full_query = " ".join(str(raw_query or "").split())
        if not full_query:
            return self.suggestions_for_terms(self._user_terms_order[:limit])

        _prefix, active_token = split_active_token(str(raw_query or ""))
        token_query = active_token.strip()
        if not token_query:
            return []

        queries = [token_query.casefold()]
        full_lower = full_query.casefold()
        if full_lower != queries[0]:
            queries.append(full_lower)

        scored: list[tuple[tuple[int, int, float, int, str], TagSuggestion]] = []
        for entry in self._entries.values():
            best_tier: int | None = None
            best_fuzzy = -1.0
            best_alias = ""

            tag_lower = entry.tag.casefold()
            tag_spaced = tag_lower.replace("_", " ")

            for q in queries:
                for surface, is_alias in (
                    (tag_lower, False),
                    (tag_spaced, False),
                    *((alias, True) for alias in entry.aliases),
                ):
                    matched = _match_text(q, surface)
                    if matched is None:
                        continue
                    tier, fuzzy_score = matched
                    if best_tier is None or tier < best_tier or (tier == best_tier and fuzzy_score > best_fuzzy):
                        best_tier = tier
                        best_fuzzy = fuzzy_score
                        best_alias = surface if is_alias else ""

            if best_tier is None:
                continue

            # Tie-breaker:
            # 1) match tier (0=exact, 1=prefix, 2=contains, 3=fuzzy)
            # 2) popularity (post_count descending)
            # 3) fuzzy similarity descending (only differentiates fuzzy ties)
            # 4) shorter tag & alphabetical determinism
            sort_key = (
                best_tier,
                -entry.post_count,
                -round(best_fuzzy, 4),
                len(entry.tag),
                entry.tag.casefold(),
            )
            suggestion = TagSuggestion(
                tag=entry.tag,
                category=entry.category,
                post_count=entry.post_count,
                display_label=self.display_label_for(entry, matched_alias=best_alias),
                matched_alias=best_alias or entry.display_alias,
                match_tier=best_tier,
                fuzzy_score=best_fuzzy,
            )
            scored.append((sort_key, suggestion))

        scored.sort(key=lambda pair: pair[0])
        return [suggestion for _key, suggestion in scored[: max(1, int(limit))]]

    def related_tags_for(
        self,
        query: str,
        *,
        posts: t.Sequence[DanbooruPost] | None = None,
        limit: int = 10,
    ) -> list[RelatedTagItem]:
        """Return compact related tags for the active query / tag.

        Combines live post co-occurrence, curated related-tag edges, and
        same-favorite-group siblings. Excludes tags already in ``query`` and
        noise tags.
        """
        canonical_query = " ".join(str(query or "").split())
        if not canonical_query:
            return []
        active_tokens = [tok for tok in canonical_query.split() if tok and not tok.startswith("order:")]
        if not active_tokens:
            return []
        excluded = {tok.casefold() for tok in active_tokens}
        # Focus primarily on the last token, while also checking earlier tokens.
        anchor_tokens = list(reversed(active_tokens))
        scores: Counter[str] = Counter()

        # 1. Curated related edges on anchor tokens (high relevance).
        for idx, token in enumerate(anchor_tokens):
            entry = self._lookup_exact(token)
            if entry is None:
                continue
            excluded.add(entry.tag.casefold())
            weight_base = 120 if idx == 0 else 60
            for pos, rel_tag in enumerate(entry.related):
                if rel_tag.casefold() in excluded or rel_tag in NOISE_TAG_BLACKLIST:
                    continue
                scores[rel_tag] += max(10, weight_base - pos * 8)

            # 2. Same favorite group siblings.
            for sibling in self._favorite_group_siblings.get(entry.tag.casefold(), ()):
                if sibling.casefold() in excluded or sibling in NOISE_TAG_BLACKLIST or " " in sibling:
                    continue
                scores[sibling] += 55 if idx == 0 else 25

            # 3. Learned co-occurrence graph across browsed posts.
            co_bucket = self._cooccurrence.get(entry.tag.casefold())
            if co_bucket:
                for rel_tag, count in co_bucket.most_common(limit * 2):
                    if rel_tag.casefold() in excluded or rel_tag in NOISE_TAG_BLACKLIST:
                        continue
                    scores[rel_tag] += count * (20 if idx == 0 else 10)

        # 4. Active tab's currently loaded posts (live co-occurrence).
        if posts:
            self.ingest_posts(posts)
            live_counts: Counter[str] = Counter()
            for post in posts[:30]:
                for attr in (
                    "tag_string_character",
                    "tag_string_copyright",
                    "tag_string_artist",
                    "tag_string_general",
                ):
                    for raw_tag in str(getattr(post, attr, "") or "").split():
                        tag = raw_tag.strip()
                        if not tag or tag.casefold() in excluded or tag in NOISE_TAG_BLACKLIST:
                            continue
                        live_counts[tag] += 1
            for rel_tag, count in live_counts.most_common(limit * 2):
                scores[rel_tag] += count * 15

        if not scores:
            return []

        ranked = sorted(
            scores.items(),
            key=lambda kv: (
                -kv[1],
                -(self._entries.get(kv[0].casefold()).post_count if kv[0].casefold() in self._entries else 0),
                kv[0].casefold(),
            ),
        )
        items: list[RelatedTagItem] = []
        for tag, score in ranked[: max(1, int(limit))]:
            entry = self._entries.get(tag.casefold())
            cat = entry.category if entry is not None else self._infer_default_category(tag)
            alias = entry.display_alias if entry is not None else ""
            items.append(RelatedTagItem(tag=tag, category=cat, alias=alias, score=score))
        return items


__all__ = [
    "CATEGORY_ARTIST",
    "CATEGORY_CHARACTER",
    "CATEGORY_COPYRIGHT",
    "CATEGORY_GENERAL",
    "CATEGORY_META",
    "DanbooruTagCatalog",
    "MATCH_TIER_CONTAINS",
    "MATCH_TIER_EXACT",
    "MATCH_TIER_FUZZY",
    "MATCH_TIER_PREFIX",
    "RelatedTagItem",
    "TagEntry",
    "TagSuggestion",
    "VALID_CATEGORIES",
    "apply_completion_token",
    "category_bar_color",
    "format_post_count",
    "parse_post_count_text",
    "split_active_token",
    "split_aliases",
]
