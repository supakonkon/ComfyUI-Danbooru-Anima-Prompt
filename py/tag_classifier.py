"""
节点②：Tag Classifier
接收原始标签字符串，按 category 分类输出到子类端口
支持用户手动映射（user_tag_mappings.json 覆盖官方分类）
"""
import re
import json
import os
import hashlib
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from .tag_utils import get_tag_categories_batch, classify_tags
from . import user_tag_config as user_config


def _my_dir():
    return os.path.dirname(os.path.abspath(__file__))


def _load_tag_groups():
    fp = os.path.join(_my_dir(), "tag_groups.json")
    if not os.path.isfile(fp):
        return {}, {}, {}
    try:
        with open(fp, "r", encoding="utf-8") as f:
            d = json.load(f)
        return (
            d.get("tag_to_groups") or {},
            d.get("group_to_tags") or {},
            d.get("group_bucket") or {},
        )
    except Exception:
        return {}, {}, {}


def _load_user_mappings():
    try:
        return user_config.read(user_config.MAP_FILE)
    except (OSError, ValueError):
        return {}


SUB_CATS = {
    "body_features": {"hair", "hair_color", "hair_styles", "eyes_tags", "skin_color", "body_parts"},
    "clothing": {"attire", "legwear", "handwear", "headwear"},
    "pose": {"posture", "gestures"},
    "expression": {"face_tags"},
    "background": {"backgrounds"},
    "accessories": {"accessories"},
    "other": {"image_composition", "lighting", "patterns", "visual_aesthetic", "colors", "focus_tags"},
}
ALL_SUB_KEYS = list(SUB_CATS.keys())

# nudity / covering 页里混有身体暴露标签。只有服装组只剩这两页、
# 同时又落在具体身体组里时，身体组优先。
_BROAD_CLOTHING_GROUPS = {"nudity", "covering"}
_ANATOMY_GROUPS = {
    "breasts_tags", "shoulders", "body_parts", "ass", "ears_tags",
    "feet", "skin_color", "wings", "injury", "tail", "penis",
    "nose", "eyebrows",
}


def _bucket_map(group_bucket):
    if group_bucket:
        return group_bucket
    built = {}
    for bucket, names in SUB_CATS.items():
        for name in names:
            built[name] = bucket
    return built


def _pick_bucket(groups, bucket_of):
    by_bucket = {}
    for group in groups:
        bucket = bucket_of.get(group)
        if not bucket or bucket not in ALL_SUB_KEYS:
            continue
        by_bucket.setdefault(bucket, set()).add(group)
    if "expression" in by_bucket:
        return "expression"
    if "pose" in by_bucket:
        return "pose"
    if "accessories" in by_bucket:
        return "accessories"
    if "clothing" in by_bucket and "body_features" in by_bucket:
        clothing_groups = by_bucket["clothing"]
        body_groups = by_bucket["body_features"]
        if clothing_groups <= _BROAD_CLOTHING_GROUPS and (body_groups & _ANATOMY_GROUPS):
            return "body_features"
        return "clothing"
    if "clothing" in by_bucket:
        return "clothing"
    if "body_features" in by_bucket:
        return "body_features"
    if "background" in by_bucket:
        return "background"
    if "other" in by_bucket:
        return "other"
    return None


# 标签后缀 → 子类映射
_SUFFIX_RULES = [
    (["_hair", "_haired", "twintails", "ponytail", "ahoge", "bangs",
      "_eyes", "_eyebrow", "_eyelash",
      "_ear", "_ears", "_nose", "_lip", "_lips", "_tongue",
      "_breast", "_breasts", "_nipple", "_nipples",
      "_hand", "_hands", "_finger", "_fingers", "_arm", "_arms",
      "_foot", "_feet", "_leg", "_legs", "_thigh", "_thighs",
      "_skin", "_tail", "_wing", "_wings", "_horn", "_horns",
      "_cheek", "_chin", "_neck", "_waist", "_hip", "_hips",
      "_belly", "_navel", "_abs", "_muscle", "_muscles",
      "_fur", "_scales", "_fin", "_tentacle", "_tentacles"], "body_features"),
    (["_shirt", "_skirt", "_dress", "_boots", "_sleeves", "_necktie", "_collar",
      "_uniform", "_socks", "_stockings", "_pants", "_shorts", "_gloves",
      "_ribbon", "_jacket", "_coat", "_cape", "_hat", "_scarf", "_belt",
      "_bow", "_apron", "_shoe", "_sandals", "_loafers", "_heels",
      "_thighhighs", "_pantyhose", "_choker", "_bracelet", "_ring",
      "_trim", "_lace", "_frill", "_bowtie"], "clothing"),
    (["_pose", "sitting", "standing", "lying", "kneeling", "crouching",
      "spread_legs", "leg_up", "arms_up", "hand_up", "hands_up",
      "pointing", "waving", "gesture", "from_side", "from_behind",
      "from_above", "from_below", "full_body", "crotch_up"], "pose"),
    (["smile", "smirk", "frown", "pout", "blush", "angry", "sad",
      "happy", "teeth", "tongue_out", "open_mouth", "closed_mouth",
      "tear", "crying", "expressionless", "excited", "surprised",
      "embarrassed", "annoyed", "disgust"], "expression"),
    (["_background", "outdoors", "indoor", "night", "day", "sunset",
      "cityscape", "nature", "beach", "forest", "room", "street",
      "simple_background", "white_background", "gradient_background",
      "cloud", "sky"], "background"),
    (["_ornament", "_band", "_glass", "_glasses", "_headphone",
      "_headset", "_ribbon", "_pin", "_brooch", "sunglasses"], "accessories"),
]


def _pattern_match(tag):
    t = tag.lower()
    for suffixes, cat in _SUFFIX_RULES:
        for sfx in suffixes:
            if t == sfx or t.endswith("_" + sfx) or t.endswith(sfx):
                return cat
    return None


def _load_pattern_rules():
    try:
        return user_config.read(user_config.PATTERN_FILE)
    except (OSError, ValueError):
        return {}


_DEFAULT_MAPPING_URL = ("https://raw.githubusercontent.com/supakonkon/"
                        "ComfyUI-Danbooru-Anima-Prompt/main/py/default_tag_mappings.json")
_DEFAULT_MAPPING_LOCK = threading.Lock()
_DEFAULT_MAPPING_REMOTE = None
_DEFAULT_MAPPING_ETAG = None
_DEFAULT_MAPPING_NEXT_CHECK = 0.0
_DEFAULT_MAPPING_WARNED = False
_DEFAULT_MAPPING_ERROR = None
_DEFAULT_MAPPING_BLOB = None
_DEFAULT_MAPPING_LIMIT = 1024 * 1024


def _load_local_default_mappings():
    fp = os.path.join(_my_dir(), "default_tag_mappings.json")
    with open(fp, "r", encoding="utf-8") as f:
        return json.load(f)


def _load_default_mappings():
    """Use the GitHub main dictionary; check on demand, no deploy or daemon.

    Keep the last valid remote mapping in memory. Never modify the checked-out
    repository file: it remains the offline fallback on a fresh start.
    """
    global _DEFAULT_MAPPING_REMOTE, _DEFAULT_MAPPING_ETAG
    global _DEFAULT_MAPPING_NEXT_CHECK, _DEFAULT_MAPPING_WARNED
    global _DEFAULT_MAPPING_ERROR, _DEFAULT_MAPPING_BLOB
    if os.environ.get("ANIMA_DEFAULT_TAG_MAPPINGS_SYNC", "1") == "0":
        return _load_local_default_mappings()
    with _DEFAULT_MAPPING_LOCK:
        now = time.monotonic()
        if now >= _DEFAULT_MAPPING_NEXT_CHECK:
            _DEFAULT_MAPPING_NEXT_CHECK = now + 60.0
            headers = {"Accept": "application/json", "Cache-Control": "no-cache"}
            if _DEFAULT_MAPPING_ETAG is not None:
                headers["If-None-Match"] = _DEFAULT_MAPPING_ETAG
            try:
                with urlopen(Request(_DEFAULT_MAPPING_URL, headers=headers), timeout=2) as response:
                    raw = response.read(_DEFAULT_MAPPING_LIMIT + 1)
                    if len(raw) > _DEFAULT_MAPPING_LIMIT:
                        raise ValueError("Default mapping exceeds size limit")
                    mapping = json.loads(raw)
                    if not isinstance(mapping, dict) or any(
                            not isinstance(k, str) or not k or
                            not isinstance(v, str) or v not in ALL_SUB_KEYS
                            for k, v in mapping.items()):
                        raise ValueError("Invalid default tag mapping schema")
                    blob = hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()
                    if blob != _DEFAULT_MAPPING_BLOB:
                        print(f"[DanbooruAnima] Default tag mappings synced from GitHub main: {len(mapping)} entries, blob={blob}", flush=True)
                    _DEFAULT_MAPPING_REMOTE = mapping
                    _DEFAULT_MAPPING_BLOB = blob
                    _DEFAULT_MAPPING_ETAG = response.headers.get("ETag")
                    _DEFAULT_MAPPING_WARNED = False
                    _DEFAULT_MAPPING_ERROR = None
            except HTTPError as exc:
                exc.close()
                if exc.code != 304 or _DEFAULT_MAPPING_REMOTE is None:
                    _DEFAULT_MAPPING_ERROR = f"HTTP {exc.code}"
                    if not _DEFAULT_MAPPING_WARNED:
                        print("[DanbooruAnima] Default mapping sync deferred:", exc.code, flush=True)
                    _DEFAULT_MAPPING_WARNED = True
                else:
                    _DEFAULT_MAPPING_WARNED = False
                    _DEFAULT_MAPPING_ERROR = None
            except Exception as exc:
                _DEFAULT_MAPPING_ERROR = type(exc).__name__
                if not _DEFAULT_MAPPING_WARNED:
                    print("[DanbooruAnima] Default mapping sync deferred:", type(exc).__name__, flush=True)
                _DEFAULT_MAPPING_WARNED = True
        if _DEFAULT_MAPPING_REMOTE is not None:
            return dict(_DEFAULT_MAPPING_REMOTE)
    return _load_local_default_mappings()


def _mapping_revision(mapping):
    effective = json.dumps(mapping, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(effective.encode("utf-8")).hexdigest()


def default_mappings_revision():
    return _mapping_revision(_load_default_mappings())


def default_mappings_status():
    """Read the live effective dictionary, not the checkout's bundled fallback."""
    mapping = _load_default_mappings()
    enabled = os.environ.get("ANIMA_DEFAULT_TAG_MAPPINGS_SYNC", "1") != "0"
    with _DEFAULT_MAPPING_LOCK:
        remote = enabled and _DEFAULT_MAPPING_REMOTE is not None
        if remote:
            mapping = dict(_DEFAULT_MAPPING_REMOTE)
        source = "github_main" if remote else "local"
        error = _DEFAULT_MAPPING_ERROR if enabled else None
        blob = _DEFAULT_MAPPING_BLOB if remote else None
    with user_config.LOCK:
        user_map = {user_config.normalize_tag(k): v for k, v in _load_user_mappings().items()}
        patterns = {user_config.normalize_tag(k): v for k, v in _load_pattern_rules().items()}
    normalized = [user_config.normalize_tag(t) for t in mapping]
    direct = sum(tag in user_map for tag in normalized)
    patterned = sum(tag not in user_map and any(
        keyword in tag and cat in ALL_SUB_KEYS for keyword, cat in patterns.items())
        for tag in normalized)
    return {"source": source, "sync_enabled": enabled, "sync_error": error,
            "github_blob": blob, "entries": len(mapping), "revision": _mapping_revision(mapping),
            "user_overrides": direct, "pattern_overrides": patterned}


def classify_general(tags, _user_mappings=None):
    tag_to_groups, _group_to_tags, group_bucket = _load_tag_groups()
    bucket_of = _bucket_map(group_bucket)
    supplied = user_config.decode_snapshot(_user_mappings) if _user_mappings is not None else None
    if supplied is None:
        with user_config.LOCK:
            supplied = {"mappings": _load_user_mappings(), "patterns": _load_pattern_rules()}
    user_map = {user_config.normalize_tag(k): v for k, v in supplied["mappings"].items()}
    pattern_rules = {user_config.normalize_tag(k): v for k, v in supplied["patterns"].items()}
    default_map = {user_config.normalize_tag(k): v for k, v in _load_default_mappings().items()}
    result = {k: [] for k in ALL_SUB_KEYS}
    uncategorized = []
    for tag in tags:
        key = user_config.normalize_tag(tag)
        if key in user_map:
            cat = user_map[key]
            if cat in result:
                result[cat].append(tag)
            else:
                uncategorized.append(tag)
            continue

        # 批量模式规则：tag 包含 keyword → 归入对应分类
        matched = False
        if pattern_rules:
            t_lower = key
            for keyword, cat in pattern_rules.items():
                if keyword in t_lower and cat in result:
                    result[cat].append(tag)
                    matched = True
                    break
        if matched:
            continue
        picked = default_map.get(key) or _pick_bucket(tag_to_groups.get(key, []), bucket_of)
        if picked:
            result[picked].append(tag)
            continue
        cat = _pattern_match(key)
        if cat:
            result[cat].append(tag)
        else:
            uncategorized.append(tag)
    return result, uncategorized


def re_split_tags(text):
    parts = re.split(r'[,，、\n]+', text)
    result = []
    for part in parts:
        for token in part.strip().split():
            token = token.strip()
            if token:
                result.append(token)
    return result


class DanbooruTagClassifier:
    """标签分类器：输入原始标签 → 自动查 category → 按 Anima 结构分到子类"""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "原始标签": ("STRING", {
                    "multiline": True, "default": "",
                    "placeholder": "输入标签，用逗号或空格分隔"
                }),
                "分类模式": (["Danbooru", "Gelbooru"], {"default": "Danbooru"}),
            },
            "optional": {
                "启用API查询": ("BOOLEAN", {"default": True}),
                "使用本地数据库": ("BOOLEAN", {"default": True}),
                "_user_mappings": ("STRING", {"default": "{}"}),
            }
        }

    RETURN_TYPES = (
        "STRING", "STRING", "STRING", "STRING", "STRING", "STRING",
        "STRING", "STRING", "STRING", "STRING", "STRING", "STRING", "STRING", "STRING",
    )
    RETURN_NAMES = (
        "全部标签", "质量/元标签", "计数标签", "角色标签",
        "系列标签", "画师标签",
        "身体特征标签", "服装标签", "姿势标签",
        "表情标签", "背景标签", "配饰标签",
        "其他标签",
        "未分类标签",
    )
    FUNCTION = "classify"
    CATEGORY = "Danbooru Anima"

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return default_mappings_revision() + "|" + user_config.revision(kwargs.get("_user_mappings"))

    @classmethod
    def VALIDATE_INPUTS(cls, 分类模式="Danbooru"):
        if 分类模式 in ("Danbooru", "Gelbooru", "D站模式", "G站模式"):
            return True
        return "Unknown tag source"

    def classify(self, 原始标签="", 分类模式="Danbooru", 启用API查询=True, 使用本地数据库=True, _user_mappings=None):
        if not 原始标签 or not 原始标签.strip():
            return ("",) * 14

        tags = [user_config.normalize_tag(t) for t in re_split_tags(原始标签)]
        is_gel = 分类模式 in ("G站模式", "Gelbooru")

        category_map = {}
        if is_gel:
            # G站模式：本地 gelbooru_tags.csv + 可选 API
            try:
                from . import tag_db
                category_map = tag_db.batch_lookup(tags, source="gelbooru")
                if 启用API查询:
                    remaining = [t for t in tags if t not in category_map]
                    if remaining:
                        from .gelbooru_api import get_tags_batch
                        api = get_tags_batch(remaining)
                        category_map.update(api)
            except Exception:
                pass
        elif 启用API查询 and tags:
            try:
                category_map = get_tag_categories_batch(tags, use_local_db=使用本地数据库)
            except Exception:
                pass

        elif 使用本地数据库:
            from . import tag_db
            category_map = tag_db.batch_lookup(tags)

        base = classify_tags(tags, category_map)

        if is_gel:
            from .gelbooru_browser import classify_general_gelbooru
            sub, uncategorized = classify_general(base.get("general", []), _user_mappings)
            if uncategorized:
                gel_sub, gel_left = classify_general_gelbooru(uncategorized)
                for key in ALL_SUB_KEYS:
                    sub[key].extend(gel_sub.get(key, []))
                uncategorized = gel_left
        else:
            sub, uncategorized = classify_general(base.get("general", []), _user_mappings)

        return (
            ", ".join(base.get("all", [])),
            ", ".join(base.get("quality_meta", [])),
            ", ".join(base.get("count", [])),
            ", ".join(base.get("character", [])),
            ", ".join(base.get("series", [])),
            ", ".join(base.get("artist", [])),
            ", ".join(sub.get("body_features", [])),
            ", ".join(sub.get("clothing", [])),
            ", ".join(sub.get("pose", [])),
            ", ".join(sub.get("expression", [])),
            ", ".join(sub.get("background", [])),
            ", ".join(sub.get("accessories", [])),
            ", ".join(sub.get("other", [])),
            ", ".join(uncategorized),
        )


NODE_CLASS_MAPPINGS = {"DanbooruTagClassifier": DanbooruTagClassifier}
NODE_DISPLAY_NAME_MAPPINGS = {"DanbooruTagClassifier": "🏷 标签分类器 (Tag Classifier)"}

