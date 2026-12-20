
import json
import os
import time
import shutil
import hashlib
import asyncio
import base64
import requests

# 图片代理信号量：原图/sample 仍 3 路（防 CF）；缩略图单独 16 路
_image_proxy_semaphore = None
_thumb_proxy_semaphore = None

def _is_proxy_thumb_url(url):
    if not url:
        return False
    u = str(url).lower()
    return any(s in u for s in (
        "/preview/", "/180x180/", "/360x360/", "/512x512/",
        "/thumbnails/", "thumbnail_", "/data/preview/",
    ))

def _get_image_proxy_semaphore():
    global _image_proxy_semaphore
    if _image_proxy_semaphore is None:
        _image_proxy_semaphore = asyncio.Semaphore(3)
    return _image_proxy_semaphore

def _get_thumb_proxy_semaphore():
    global _thumb_proxy_semaphore
    if _thumb_proxy_semaphore is None:
        _thumb_proxy_semaphore = asyncio.Semaphore(24)
    return _thumb_proxy_semaphore
from requests.adapters import HTTPAdapter
from io import BytesIO

import torch
import numpy as np
from PIL import Image
from server import PromptServer
from aiohttp import web

from .tag_utils import (
    search_posts, get_post_detail, get_tag_categories_batch, classify_tags,
    _request, count_posts, fuzzy_norm_tag, collect_prefix_and_rank, rank_cn_hits,
)
from .config import load_settings, save_settings
from . import danbooru_history as history
from .cloud_translate import cloud_translate, load_user_translations, save_user_translation, clear_cloud_cache

import threading

# ── 分类数据缓存（避免每次点 🔍 都去 D 站查 tag category） ──

# ── 模糊搜索缓存（内存 LRU，10 分钟过期） ─────────────
import csv
_fuzzy_cache = {}
_fuzzy_cache_lock = threading.Lock()

def _get_cached(query):
    with _fuzzy_cache_lock:
        entry = _fuzzy_cache.get(query)
        if entry and time.monotonic() - entry["ts"] < 600:
            return entry["data"]
        if entry:
            del _fuzzy_cache[query]
    return None

def _set_cached(query, data):
    with _fuzzy_cache_lock:
        _fuzzy_cache[query] = {"data": data, "ts": time.monotonic()}
        if len(_fuzzy_cache) > 200:
            for k in list(_fuzzy_cache.keys())[:50]:
                del _fuzzy_cache[k]


def _split_fav_tags(tags_str):
    s = (tags_str or "").strip()
    if not s:
        return []
    if "," in s:
        return [t.strip().replace(" ", "_") for t in s.split(",") if t.strip()]
    return [t.strip() for t in s.split() if t.strip()]


def _fav_cn_lookup(tag):
    t = (tag or "").strip()
    if not t:
        return ""
    return (
        _EN_TO_CN.get(t)
        or _EN_TO_CN.get(t.lower())
        or _EN_TO_CN.get(t.lower().replace(" ", "_"))
        or ""
    )


def _danbooru_parse_fav_cn(raw):
    obj = None
    tags_str = ""
    if isinstance(raw, dict):
        obj = dict(raw)
    else:
        try:
            p = json.loads(raw) if raw else {}
            if isinstance(p, dict):
                obj = dict(p)
            else:
                tags_str = str(raw)
        except Exception:
            tags_str = str(raw)
    if obj is not None:
        tags_str = obj.get("tags") or ""
    return obj, tags_str


def _danbooru_image_fav_need_list(images):
    need = []
    unique_tags = set()
    total = 0
    if not isinstance(images, dict):
        return need, unique_tags, total
    for key, item in list(images.items()):
        if key == "_order" or not isinstance(item, dict):
            continue
        total += 1
        obj, tags_str = _danbooru_parse_fav_cn(item.get("cn") or "")
        if obj is not None and "series" in obj:
            continue
        tags = _split_fav_tags(tags_str)
        unique_tags.update(tags)
        need.append((key, item, obj, tags_str, tags))
    return need, unique_tags, total


def _classify_danbooru_image_cn(obj, tags_str):
    from . import tag_db
    if obj is None:
        obj = {}
    tags = _split_fav_tags(tags_str)
    obj.setdefault("tags", tags_str or obj.get("tags") or "")
    db = tag_db.load_db("danbooru")
    if not db:
        obj.setdefault("series", [])
        obj.setdefault("character", [])
        obj.setdefault("artist", [])
        return obj
    _ensure_cn_index()
    cat_map = tag_db.batch_lookup(list(tags), source="danbooru")
    groups = classify_tags(tags, cat_map)
    obj["series"] = groups.get("series") or []
    obj["character"] = groups.get("character") or []
    obj["artist"] = groups.get("artist") or []
    trans = dict(obj.get("translations") or {}) if isinstance(obj.get("translations"), dict) else {}
    for t in list(obj["series"]) + list(obj["character"]) + list(obj["artist"]):
        cn = _fav_cn_lookup(t)
        if cn:
            trans[t] = cn
    if trans:
        obj["translations"] = trans
    return obj


def danbooru_favorites_backfill_status():
    from favorites import load_favorites
    favs = load_favorites()
    need, _, total = _danbooru_image_fav_need_list(favs.get("images"))
    return {"success": True, "need": len(need), "total": total}


def backfill_favorites_classified(limit=0):
    """Local classify of old image favorites. No live Danbooru post fetch."""
    from favorites import load_favorites, save_favorites
    from . import tag_db
    favs = load_favorites()
    images = favs.get("images")
    if not isinstance(images, dict):
        return {"success": True, "updated": 0, "remaining": 0, "pending": 0}
    need, unique_tags, _total = _danbooru_image_fav_need_list(images)
    pending = len(need)
    db = tag_db.load_db("danbooru")
    if not db:
        return {"success": True, "updated": 0, "remaining": pending, "pending": pending, "reason": "tag_db_unavailable"}
    if not need:
        return {"success": True, "updated": 0, "remaining": 0, "pending": 0}
    try:
        limit = int(limit or 0)
    except Exception:
        limit = 0
    if limit > 0:
        need = need[:limit]
        unique_tags = set()
        for _k, _i, _o, _ts, tags in need:
            unique_tags.update(tags)
    _ensure_cn_index()
    cat_map = tag_db.batch_lookup(list(unique_tags), source="danbooru")
    updated = 0
    for key, item, obj, tags_str, tags in need:
        groups = classify_tags(tags, cat_map)
        series = groups.get("series") or []
        character = groups.get("character") or []
        artist = groups.get("artist") or []
        trans = {}
        for t in list(series) + list(character) + list(artist):
            cn = _fav_cn_lookup(t)
            if cn:
                trans[t] = cn
        if obj is None:
            obj = {"tags": tags_str, "large_url": ""}
        obj["series"] = series
        obj["character"] = character
        obj["artist"] = artist
        if trans:
            existing_t = obj.get("translations")
            if isinstance(existing_t, dict):
                merged = dict(existing_t)
                merged.update(trans)
                obj["translations"] = merged
            else:
                obj["translations"] = trans
        item["cn"] = json.dumps(obj, ensure_ascii=False)
        updated += 1
    if updated:
        save_favorites(favs)
    remaining_need, _, _ = _danbooru_image_fav_need_list(favs.get("images"))
    return {"success": True, "updated": updated, "remaining": len(remaining_need), "pending": pending}

# ── 中文→英文本地索引 ─────────────────────────────
_CN_INDEX = {}
_EN_TO_CN = {}
_CN_INDEX_LOADED = False
_CHAR_INDEX = {}
_CN_PRIO = {}  # cn_name -> 数据源优先级（越大越优先）: 内置0 / json1 / wai_csv1 / enhanced_csv2 / persist3

# ── 内置常用中文→英文角色名映射（确保即使无外部文件也能搜到常见角色） ──
_BUILTIN_CN_MAP = {
    "阿米娅": ["amiya_(arknights)"],
    "能天使": ["exusiai_(arknights)"],
    "德克萨斯": ["texas_(arknights)"],
    "拉普兰德": ["lappland_(arknights)"],
    "银灰": ["silverash_(arknights)"],
    "艾雅法拉": ["eyjafjalla_(arknights)"],
    "伊芙利特": ["ifrit_(arknights)"],
    "塞雷娅": ["saria_(arknights)"],
    "星熊": ["hoshiguma_(arknights)"],
    "推进之王": ["siege_(arknights)"],
    "夜莺": ["nightingale_(arknights)"],
    "闪灵": ["shining_(arknights)"],
    "洁哥": ["angelina_(arknights)"],
    "安洁莉娜": ["angelina_(arknights)"],
    "小火龙": ["ifrit_(arknights)"],
    "煌": ["blaze_(arknights)"],
    "棘刺": ["thorns_(arknights)"],
    "山": ["mountain_(arknights)"],
    "史尔特尔": ["surtr_(arknights)"],
    "42": ["surtr_(arknights)"],
    "凯尔希": ["kal'tsit_(arknights)"],
    "W": ["w_(arknights)"],
    "浊心斯卡蒂": ["skadi_the_corrupting_heart_(arknights)"],
    "斯卡蒂": ["skadi_(arknights)"],
    "歌蕾蒂娅": ["gladiia_(arknights)"],
    "归溟幽灵鲨": ["specter_the_unchained_(arknights)"],
    "幽灵鲨": ["specter_(arknights)"],
    "羽毛笔": ["la_pluma_(arknights)"],
    "号角": ["horn_(arknights)"],
    "风笛": ["bagpipe_(arknights)"],
    "琴柳": ["saileach_(arknights)"],
    "嵯峨": ["saga_(arknights)"],
    "焰尾": ["flametail_(arknights)"],
    "灰毫": ["ashlock_(arknights)"],
    "野鬃": ["wildmane_(arknights)"],
    "远牙": ["fartooth_(arknights)"],
    "弦惊": ["fartooth_(arknights)"],
    "灰烬": ["ash_(arknights)"],
    "霜华": ["frost_(arknights)"],
    "闪击": ["blitz_(arknights)"],
    "战车": ["tachanka_(arknights)"],
    "水陈": ["ch'en_the_holungday_(arknights)"],
    "假日威龙陈": ["ch'en_the_holungday_(arknights)"],
    "陈": ["ch'en_(arknights)"],
    "塔露拉": ["talulah_(arknights)"],
    "霜星": ["frostnova_(arknights)"],
    "爱国者": ["patriot_(arknights)"],
    "M3": ["m3_(arknights)"],
    "红蒂": ["skadi_the_corrupting_heart_(arknights)"],
    "水月": ["mizuki_(arknights)"],
    "归鲨": ["specter_the_unchained_(arknights)"],
    "异德": ["texas_the_omertosa_(arknights)"],
    "缪缪": ["muelsyse_(arknights)"],
    "缪尔赛思": ["muelsyse_(arknights)"],
    "伊芙琳": ["evelyn_(league_of_legends)", "evelynn"],
    "乐芙兰": ["leblanc_(league_of_legends)"],
    "阿狸": ["ahri_(league_of_legends)"],
    "金克丝": ["jinx_(league_of_legends)"],
    "拉克丝": ["lux_(league_of_legends)"],
    "卡莎": ["kai'sa_(league_of_legends)"],
    "阿卡丽": ["akali_(league_of_legends)"],
    "亚索": ["yasuo_(league_of_legends)"],
    "艾希": ["ashe_(league_of_legends)"],
    "蕾姆": ["rem_(re:zero)"],
    "拉姆": ["ram_(re:zero)"],
    "爱蜜莉雅": ["emilia_(re:zero)"],
    "碧蓝档案": ["blue_archive"],
    "ba": ["blue_archive"],
    "初音未来": ["hatsune_miku"],
    "miku": ["hatsune_miku"],
    "甘雨": ["ganyu_(genshin_impact)"],
    "刻晴": ["keqing_(genshin_impact)"],
    "胡桃": ["hu_tao_(genshin_impact)"],
    "雷电将军": ["raiden_shogun_(genshin_impact)"],
    "纳西妲": ["nahida_(genshin_impact)"],
    "草神": ["nahida_(genshin_impact)"],
    "芙宁娜": ["furina_(genshin_impact)"],
    "水神": ["furina_(genshin_impact)"],
    "九条裟罗": ["kujou_sara_(genshin_impact)"],
    "八重神子": ["yae_miko_(genshin_impact)"],
    "神里绫华": ["kamisato_ayaka_(genshin_impact)"],
    "绫华": ["kamisato_ayaka_(genshin_impact)"],
    "琪亚娜": ["kiana_(honkai_impact_3rd)"],
    "布洛妮娅": ["bronya_(honkai_impact_3rd)"],
    "希儿": ["seele_(honkai_impact_3rd)"],
    "板鸭": ["bronya_(honkai_impact_3rd)"],
    "爱莉希雅": ["elysia_(honkai_impact_3rd)"],
    "屑狐狸": ["yae_miko_(genshin_impact)"],
    "派蒙": ["paimon_(genshin_impact)"],
}

def _load_builtin_index():
    """将内置映射加载到 _CN_INDEX"""
    for cn_name, en_tags in _BUILTIN_CN_MAP.items():
        for en_tag in en_tags:
            _CN_INDEX.setdefault(cn_name.strip(), []).append(en_tag)

def _try_copy_from_gallery(our_dir, fn):
    """从 D 站画廊（如果装了的话）复制中文数据"""
    my_dir = os.path.dirname(os.path.abspath(__file__))
    gallery_paths = [
        os.path.abspath(os.path.join(my_dir, "..", "..", "ComfyUI-Danbooru-Gallery", "py", "danbooru_gallery", "zh_cn")),
    ]
    for gp in gallery_paths:
        gfp = os.path.join(gp, fn)
        if os.path.isfile(gfp):
            import shutil
            shutil.copy2(gfp, os.path.join(our_dir, fn))
            return True
    return False

# 多源下载：国内镜像优先，直连 GitHub 兜底
_ZH_URLS = {
    "all_tags_cn.json": [
        "https://ghproxy.com/https://raw.githubusercontent.com/zhangtianruo/ComfyUI-Danbooru-Gallery/main/py/danbooru_gallery/zh_cn/all_tags_cn.json",
    ],
    "wai_characters.csv": [
        "https://ghproxy.com/https://raw.githubusercontent.com/zhangtianruo/ComfyUI-Danbooru-Gallery/main/py/danbooru_gallery/zh_cn/wai_characters.csv",
    ],
}

def _download_zh_cn(url, dest_path):
    """下载单个中文数据文件"""
    try:
        resp = requests.get(url, timeout=15)
        if resp.status_code == 200:
            os.makedirs(os.path.dirname(dest_path), exist_ok=True)
            with open(dest_path, "wb") as f:
                f.write(resp.content)
            return True
    except Exception:
        pass
    return False

def _ensure_cn_index(force_reload=False):
    global _CN_INDEX, _CN_INDEX_LOADED, _CHAR_INDEX, _CN_PRIO
    if _CN_INDEX_LOADED and not force_reload:
        return

    def _add_cn(cn_name, en_tag, prio):
        if not cn_name or not en_tag:
            return
        lst = _CN_INDEX.setdefault(cn_name, [])
        if en_tag not in lst:
            lst.append(en_tag)
        _CN_PRIO[cn_name] = max(_CN_PRIO.get(cn_name, 0), prio)

    # 1) 加载内置映射（不需要任何人，永远可用，优先级 0）
    _load_builtin_index()

    # 2) 优先从 D 站画廊复制完整数据
    my_dir = os.path.dirname(os.path.abspath(__file__))
    our_data_dir = os.path.join(my_dir, "zh_cn")
    os.makedirs(our_data_dir, exist_ok=True)

    gallery_path = os.path.abspath(os.path.join(my_dir, "..", "..", "ComfyUI-Danbooru-Gallery", "py", "danbooru_gallery", "zh_cn"))
    for fn in ["all_tags_cn.json", "wai_characters.csv"]:
        fp = os.path.join(our_data_dir, fn)
        if not os.path.isfile(fp):
            # 尝试画廊复制
            ok = _try_copy_from_gallery(our_data_dir, fn)
            if not ok:
                # 再试在线下载
                for url in _ZH_URLS.get(fn, []):
                    ok = _download_zh_cn(url, fp)
                    if ok:
                        break

    # 3) 读取数据
    src_dir = our_data_dir if os.path.isdir(our_data_dir) else None
    if src_dir:
        jp = os.path.join(src_dir, "all_tags_cn.json")
        if os.path.isfile(jp):
            try:
                with open(jp, "r", encoding="utf-8") as f:
                    for en_tag, cn_name in json.load(f).items():
                        if cn_name and en_tag:
                            _add_cn(cn_name.strip(), en_tag, 1)
            except Exception:
                pass

        # 读角色 CSV（中→英）
        cp = os.path.join(src_dir, "wai_characters.csv")
        if os.path.isfile(cp):
            try:
                with open(cp, "r", encoding="utf-8") as f:
                    for row in csv.reader(f):
                        if len(row) >= 2 and row[0].strip() and row[1].strip():
                            _add_cn(row[0].strip(), row[1].strip(), 1)
            except Exception:
                pass

    # 4) 从 tags_enhanced.csv 加载海量中文名（50,116 条）
    _csv_paths = [
        os.path.join(os.path.dirname(my_dir), "tags_enhanced.csv"),   # 插件根目录
        os.path.join(my_dir, "..", "..", "tags_enhanced.csv"),
    ]
    for csvp in _csv_paths:
        csvp = os.path.normpath(csvp)
        if not os.path.isfile(csvp):
            continue
        # 自动检测编码
        _enc = None
        for _e in ["utf-8", "utf-8-sig", "gbk", "gb2312", "latin-1", "cp1252"]:
            try:
                with open(csvp, "r", encoding=_e) as f:
                    f.read(1024)
                _enc = _e
                break
            except (UnicodeDecodeError, UnicodeError):
                continue
        if _enc is None:
            continue
        try:
            loaded = 0
            with open(csvp, "r", encoding=_enc, newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    en_tag = row.get("name", "").strip()
                    cn_raw = row.get("cn_name", "").strip()
                    if not en_tag or not cn_raw:
                        continue
                    # cn_name 可能是逗号分隔的多个翻译
                    cn_parts = [c.strip() for c in cn_raw.split(",") if c.strip()]
                    # 填入中→英索引（_EN_TO_CN 稍后会自动重建）
                    for cn_part in cn_parts:
                        _add_cn(cn_part, en_tag, 2)
                    loaded += 1
            if loaded:
                print(f"[DanbooruAnima] tags_enhanced.csv の中国語名を読み込みました: {loaded} 件")
            break  # 找到第一个有效文件后退出
        except Exception as e:
            print(f"[DanbooruAnima] tags_enhanced.csv の中国語名の読み込みに失敗: {e}")
            continue

    # 读持久化的英→中映射（保存的是正确的 cn_name，不是搜索词）
    pm = os.path.join(my_dir, "persist_cn.json")
    if os.path.isfile(pm):
        try:
            with open(pm, "r", encoding="utf-8") as f:
                for en_tag, cn_name in json.load(f).items():
                    if cn_name:
                        _add_cn(cn_name, en_tag, 3)
        except Exception:
            pass

    # 5) 用户手动修正表（最高优先级：直接按英文 tag 覆盖）
    try:
        from .cloud_translate import load_user_translations
        _utr = load_user_translations()
        _EN_TO_CN_OVERRIDES = {}
        for en_tag, cn_name in _utr.items():
            if cn_name and en_tag:
                _EN_TO_CN_OVERRIDES[str(en_tag).strip().lower().replace(" ", "_")] = str(cn_name).strip()
    except Exception:
        _EN_TO_CN_OVERRIDES = {}

    # 建立英→中反向索引（选专属度最高的翻译）
    # 一个中文词对应的英文标签越少，越可能是专有翻译而非分类标签
    global _EN_TO_CN
    _EN_TO_CN.clear()
    _cn_sp = {}   # 每个 en_tag 当前最佳翻译的专属度
    _cn_pr = {}   # 每个 en_tag 当前最佳翻译的数据源优先级
    for cn_name, en_tags in _CN_INDEX.items():
        specificity = len(en_tags)  # 越小越专有
        prio = _CN_PRIO.get(cn_name, 0)
        for en_tag in en_tags:
            prev_sp = _cn_sp.get(en_tag)
            prev_pr = _cn_pr.get(en_tag, -1)
            if prev_sp is None or specificity < prev_sp or (specificity == prev_sp and prio > prev_pr):
                _EN_TO_CN[en_tag] = cn_name
                _cn_sp[en_tag] = specificity
                _cn_pr[en_tag] = prio

    # 用户修正表最终覆盖（最高优先级）
    for en_tag, cn_name in _EN_TO_CN_OVERRIDES.items():
        _EN_TO_CN[en_tag] = cn_name

    _CN_INDEX_LOADED = True
    total = sum(len(v) for v in _CN_INDEX.values())

    # 字符索引
    _CHAR_INDEX.clear()
    for cn_name in list(_CN_INDEX.keys()):
        for ch in cn_name:
            if '\u4e00' <= ch <= '\u9fff':
                _CHAR_INDEX.setdefault(ch, set()).add(cn_name)

    print(f"[DanbooruAnima] 中国語検索インデックス準備完了: {len(_CN_INDEX)} 項目、{total} タグ、{len(_CHAR_INDEX)} 漢字、参照元={src_dir or 'なし'}")

_TAG_KEYS = None
_TAG_CN = None
_TAG_KEYS_SIG = None


def _fuzzy_bundle():
    """英文 tag 有序列表 + 中文名。完全匹配用二分，不再按插入顺序截断。"""
    global _TAG_KEYS, _TAG_CN, _TAG_KEYS_SIG
    try:
        from . import tag_db
        db = tag_db.load_db("danbooru") or {}
        extra = tag_db.cn_dict("danbooru")
    except Exception:
        db = {}
        extra = {}
    sig = (len(_EN_TO_CN), len(db), len(extra))
    if _TAG_KEYS is None or _TAG_KEYS_SIG != sig:
        names = set()
        cn = {}
        for tag, name in _EN_TO_CN.items():
            n = fuzzy_norm_tag(tag)
            if not n:
                continue
            names.add(n)
            if name and n not in cn:
                cn[n] = name
        for tag, name in extra.items():
            n = fuzzy_norm_tag(tag)
            if not n:
                continue
            names.add(n)
            if name and n not in cn:
                cn[n] = name
        for tag in db:
            n = fuzzy_norm_tag(tag)
            if n:
                names.add(n)
        _TAG_CN = cn
        _TAG_KEYS = sorted(names)
        _TAG_KEYS_SIG = sig
    return _TAG_KEYS, _TAG_CN


def _search_local(query):
    """本地搜索。完全一致排最前，整词延伸其次，粘连词缀（hairband）靠后。"""
    _ensure_cn_index()
    raw = (query or "").strip()
    if not raw:
        return []
    if any("\u4e00" <= c <= "\u9fff" for c in raw):
        results = rank_cn_hits(raw, _CN_INDEX, _CHAR_INDEX, 50)
        if results:
            return results
        try:
            from .tag_engine import DanbooruTagger
            tagger = DanbooruTagger._instance
            if tagger and tagger.is_loaded:
                semantic = tagger.semantic_search(raw, top_k=10, score_threshold=0.2)
                out = []
                seen = set()
                for item in semantic:
                    tag = item.get("name") or ""
                    if not tag or tag in seen:
                        continue
                    seen.add(tag)
                    out.append({
                        "tag": tag,
                        "cn": item.get("cn_name", ""),
                        "src": "语义",
                        "score": item.get("score", 0),
                    })
                return out
        except Exception:
            pass
        return []

    keys, cn = _fuzzy_bundle()
    return collect_prefix_and_rank(raw, keys, cn.get, 50)

def _save_persist_cn(en_tag, cn_name):
    """持久化保存单个英→中映射，重启不丢"""
    my_dir = os.path.dirname(os.path.abspath(__file__))
    pm = os.path.join(my_dir, "persist_cn.json")
    try:
        data = {}
        if os.path.isfile(pm):
            with open(pm, "r", encoding="utf-8") as f:
                data = json.load(f)
        if en_tag not in data:
            data[en_tag] = cn_name
            with open(pm, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

# ── CDN 连接池 + 磁盘缓存（加速图片加载） ───────────
_CDN_SESSION = requests.Session()
_CDN_SESSION.headers.update({"User-Agent": "Danbooru-Gallery/1.0"})
_cdn_adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16, max_retries=2)
_CDN_SESSION.mount("https://", _cdn_adapter)


class _DonmaiAwareSession:
    """danbooru / cdn.donmai.us 走浏览器验证后的客户端，其它地址仍用原来的连接池。"""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def get(self, url, **kwargs):
        from .security_policy import require_https
        require_https(url)
        kwargs["allow_redirects"] = False
        host = ""
        try:
            from urllib.parse import urlparse
            host = (urlparse(url).hostname or "").lower()
        except Exception:
            host = ""
        if host == "donmai.us" or host.endswith(".donmai.us"):
            from .donmai_client import get as donmai_get
            return donmai_get(url, timeout=kwargs.get("timeout") or 20)
        return self._inner.get(url, **kwargs)


_CDN_SESSION = _DonmaiAwareSession(_CDN_SESSION)

_CDN_CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cdn_cache")

def _clean_old_cache():
    """清理缓存：小图（≤512KB）保留 30 天，大图保留 1h；总大小超 300MB 时删最大文件"""
    try:
        now = time.time()
        total_size = 0
        files_info = []
        for fname in os.listdir(_CDN_CACHE_DIR):
            fpath = os.path.join(_CDN_CACHE_DIR, fname)
            if not os.path.isfile(fpath):
                continue
            sz = os.path.getsize(fpath)
            total_size += sz
            age = now - os.path.getmtime(fpath)
            # 大图（>512KB）超过 1h 删；小图（收藏夹缩略图）保留 30 天
            max_age = 3600 if sz > 512 * 1024 else 86400 * 30
            if age > max_age:
                os.remove(fpath)
            else:
                files_info.append((sz, fpath, os.path.getmtime(fpath)))
        # 总大小 > 300MB 时，从大到小删到 200MB 以下
        if total_size > 300 * 1024 * 1024:
            files_info.sort(key=lambda x: -x[0])
            target = 200 * 1024 * 1024
            for sz, fpath, _ in files_info:
                if total_size <= target:
                    break
                os.remove(fpath)
                total_size -= sz
    except Exception:
        pass

_clean_old_cache()
os.makedirs(_CDN_CACHE_DIR, exist_ok=True)

def _cdn_cache_path(url):
    """根据 URL 返回磁盘缓存路径"""
    from urllib.parse import urlsplit
    ext = os.path.splitext(urlsplit(url).path)[1].lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"):
        ext = ".jpg"
    return os.path.join(_CDN_CACHE_DIR, hashlib.md5(url.encode()).hexdigest() + ext)

def _guess_image_ctype(url, header=None):
    if header:
        h = str(header).split(";")[0].strip().lower()
        if h.startswith("image/"):
            return h
    u = (url or "").lower()
    if ".png" in u:
        return "image/png"
    if ".webp" in u:
        return "image/webp"
    if ".gif" in u:
        return "image/gif"
    return "image/jpeg"

def _read_cache_file(path):
    with open(path, "rb") as f:
        return f.read()

def _write_cache_file(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)

# 启动时预建中文索引，避免第一次点按钮时卡住
_ensure_cn_index()

# ── 帖子详情缓存（5 分钟过期，避免预加载和 browse 重复请求） ──
_post_cache = {}
_post_cache_lock = threading.Lock()

def _norm_pid(post_id):
    """统一 post_id 为 int，避免 str/int 缓存 miss。"""
    if post_id is None or post_id is False:
        return None
    try:
        return int(post_id)
    except (TypeError, ValueError):
        return post_id


def _post_from_selection(sel, pid=None):
    """把前端 selection_data / 搜索简化帖 转成 get_post_detail 同结构。"""
    if not isinstance(sel, dict):
        return None
    pid = pid if pid is not None else sel.get("post_id") or sel.get("id")
    pid = _norm_pid(pid)
    tags = sel.get("tag_string") or sel.get("tags") or ""
    if isinstance(tags, list):
        tags = " ".join(str(t).strip() for t in tags if t)
    file_url = sel.get("file_url") or ""
    large_url = sel.get("large_file_url") or sel.get("large_url") or ""
    preview_url = sel.get("preview_file_url") or sel.get("preview_url") or ""
    sample_url = sel.get("sample_url") or ""
    if not (tags or file_url or large_url or preview_url):
        return None
    is_video = bool(sel.get("is_video"))
    file_ext = sel.get("file_ext") or ""
    if is_video and not file_ext:
        file_ext = "mp4"
    return {
        "id": pid,
        "tag_string": tags,
        "file_url": file_url,
        "large_file_url": large_url or sample_url,
        "preview_file_url": preview_url or large_url or sample_url,
        "file_ext": file_ext,
        "media_asset": sel.get("media_asset") or {},
    }


def _post_tag_data(post):
    """Preserve the API's tag union and use its authoritative categories."""
    if not isinstance(post, dict) or not isinstance(post.get("tag_string"), str):
        raise ValueError("Danbooru post is missing the full tag_string")
    tags = dict.fromkeys(post["tag_string"].split())
    categories = {}
    for field, category in (("general", 0), ("artist", 1), ("copyright", 3),
                            ("character", 4), ("meta", 5)):
        raw = post.get("tag_string_" + field)
        if isinstance(raw, str):
            names = raw.split()
            for tag in names:
                tags[tag] = None
                categories[tag] = category
    expected = post.get("tag_count")
    category_counts = [post.get("tag_count_" + f)
                       for f in ("general", "artist", "copyright", "character", "meta")]
    if all(type(n) is int and n >= 0 for n in category_counts):
        expected = max(expected if type(expected) is int else 0, sum(category_counts))
    if type(expected) is int and expected > len(tags):
        raise ValueError("Danbooru post total tag count is incomplete")
    if not tags and expected != 0:
        raise ValueError("Danbooru post has no recoverable tags")
    return list(tags), categories


def _classify_post_tags(post, fallback=None):
    tags, categories = _post_tag_data(post)
    missing = [tag for tag in tags if tag not in categories]
    if missing:
        resolved = get_tag_categories_batch(missing) if fallback is None else fallback
        categories = {**{t: resolved[t] for t in missing if t in resolved}, **categories}
    return classify_tags(tags, categories), categories


def _seed_post_cache(post, overwrite=False):
    """Cache only validated API records, never client selection hints."""
    tags, _ = _post_tag_data(post)
    pid = _norm_pid(post.get("id"))
    if pid is None:
        raise ValueError("Danbooru post is missing its ID")
    mapped = dict(post, tag_string=" ".join(tags))
    with _post_cache_lock:
        if not overwrite and pid in _post_cache:
            old = _post_cache[pid]
            if old and time.monotonic() - old["ts"] < 300 and old.get("data"):
                return old["data"]
        _post_cache[pid] = {"data": mapped, "ts": time.monotonic()}
        if len(_post_cache) > 200:
            for k in list(_post_cache.keys())[:40]:
                del _post_cache[k]
    return mapped


def _get_post_cached(post_id):
    """Reuse a validated API record or obtain authoritative post detail."""
    post_id = _norm_pid(post_id)
    if isinstance(post_id, int) and post_id >= history._UPLOAD_BASE:
        return None
    with _post_cache_lock:
        entry = _post_cache.get(post_id)
        if entry and time.monotonic() - entry["ts"] < 300:
            return entry["data"]
    try:
        data = get_post_detail(post_id)
        if data and _norm_pid(data.get("id")) == post_id:
            return _seed_post_cache(data, overwrite=True)
    except Exception as exc:
        print(f"[DanbooruAnima] post metadata unavailable: {type(exc).__name__}: {exc}", flush=True)
    return None

# ── browse() 完整结果缓存（点图时预计算，Run 时秒出） ──
_result_cache = {}
_result_cache_lock = threading.Lock()
_building_events = {}  # post_id → Event
_building_lock = threading.Lock()

def _tensor_from_image_bytes(raw):
    img = Image.open(BytesIO(raw)).convert("RGB")
    return torch.from_numpy(np.array(img).astype(np.float32) / 255.0)[None,]


def _cdn_tensor(url, timeout=20):
    """读一张 CDN 图。磁盘缓存坏了就删掉重下。失败返回 None，不把空图写进缓存。"""
    if not url or not isinstance(url, str):
        return None
    url = url.strip()
    from .security_policy import require_https
    try:
        require_https(url)
    except ValueError:
        return None
    cache_path = _cdn_cache_path(url)

    def _read_file(path):
        with open(path, "rb") as handle:
            return _tensor_from_image_bytes(handle.read())

    if os.path.isfile(cache_path) and os.path.getsize(cache_path) > 400:
        try:
            return _read_file(cache_path)
        except Exception:
            try:
                os.remove(cache_path)
            except Exception:
                pass
    try:
        resp = _CDN_SESSION.get(url, timeout=timeout)
    except Exception:
        return None
    content = getattr(resp, "content", b"") or b""
    if getattr(resp, "status_code", 0) != 200 or len(content) < 400:
        return None
    try:
        tensor = _tensor_from_image_bytes(content)
    except Exception:
        return None
    try:
        os.makedirs(_CDN_CACHE_DIR, exist_ok=True)
        with open(cache_path, "wb") as handle:
            handle.write(content)
    except Exception:
        pass
    return tensor


def _cdn_tensor_first(plan):
    """plan: (url, timeout) 按顺序试。同一个地址不重复下。"""
    seen = set()
    for item in plan:
        if not item:
            continue
        url, timeout = item[0], item[1]
        if not url or url in seen:
            continue
        seen.add(url)
        tensor = _cdn_tensor(url, timeout=timeout)
        if tensor is not None:
            return tensor
    return None


def _precache_browse(post_id, original_resolution=False):
    """提前计算 browse()。若另一线程正在构建，等待它完成"""
    post_id = _norm_pid(post_id)
    cache_key = (post_id, original_resolution)
    with _result_cache_lock:
        hit = _result_cache.get(cache_key)
    if hit and hit.get("image") is not None:
        return hit

    with _building_lock:
        evt = _building_events.get(cache_key)
        if evt is not None:
            owner = False
        else:
            evt = threading.Event()
            _building_events[cache_key] = evt
            owner = True
    if not owner:
        evt.wait(timeout=20)
        with _result_cache_lock:
            hit = _result_cache.get(cache_key)
        if hit and hit.get("image") is not None:
            return hit
        return None

    try:
        if history.is_upload_id(post_id):
            raise FileNotFoundError("Uploaded image not found")
        post = _get_post_cached(post_id)
        if not post:
            return None

        plan = []
        if post.get("file_ext", "") in ("mp4", "webm", "gif") or "ugoira" in post.get("tag_string", ""):
            ma = post.get("media_asset") or {}
            variants = [v for v in ((ma.get("variants") or []) if isinstance(ma, dict) else []) if isinstance(v, dict) and v.get("type", "") not in ("original",) and v.get("url")]
            variants.sort(key=lambda v: -(v.get("width") or 0))
            plan.extend((v.get("url"), 8) for v in variants)
        if original_resolution:
            plan.append((post.get("file_url"), 15))
            plan.append((post.get("large_file_url"), 8))
        else:
            plan.append((post.get("large_file_url"), 8))
        plan.append((post.get("preview_file_url"), 6))
        image_tensor = _cdn_tensor_first(plan)

        result = {"image": image_tensor}

        if image_tensor is not None:
            with _result_cache_lock:
                _result_cache[cache_key] = result
        return result
    finally:
        evt.set()
        with _building_lock:
            _building_events.pop(cache_key, None)

# ── 搜索结果缓存（和画廊一样，内存缓存 1 小时） ──
_search_cache = {}
_SEARCH_CACHE_TTL = 3600

def _search_cache_key(tags, page, limit, rating, order=None, before_id=None, before_score=None):
    if isinstance(rating, list):
        rk = ",".join(sorted(r.strip().lower() for r in rating if r and r.strip()))
    else:
        rk = ",".join(sorted(r.strip().lower() for r in (rating or "").split(",") if r.strip()))
    return f"{tags}:{page}:{limit}:{rk}:{order}:{before_id}:{before_score}"

# ── API 路由 ───────────────────────────────────────

_routes_registered = False


def _favorites_get_body(raw_cats):
    from favorites import load_favorites, FOLDER_CATS, sync_folder_lists, slice_favorites
    favs = load_favorites()
    cats = [c.strip() for c in (raw_cats or "").split(",") if c.strip()] or None
    if cats:
        favs = slice_favorites(favs, cats)
        sync_cats = [c for c in cats if c in FOLDER_CATS]
    else:
        sync_cats = list(FOLDER_CATS)
    for cat in sync_cats:
        try:
            sync_folder_lists(favs, cat, ensure=False)
        except Exception:
            pass
    out = {}
    for cat, block in (favs or {}).items():
        if not isinstance(block, dict):
            out[cat] = block
            continue
        if str(cat).startswith("_"):
            out[cat] = block
            continue
        item = dict(block)
        item["_order"] = [k for k in item.keys() if k != "_order"]
        out[cat] = item
    return json.dumps({"success": True, "favorites": out}, ensure_ascii=False, separators=(",", ":"))


def register_routes():
    global _routes_registered
    if _routes_registered:
        return
    _routes_registered = True
    """注册所有 API 路由"""
    history.register_routes(PromptServer.instance.routes)

    @PromptServer.instance.routes.get("/danbooru_anima/default_mapping_status")
    async def mapping_status(request):
        from .tag_classifier import default_mappings_status
        return web.json_response(await asyncio.to_thread(default_mappings_status))

    @PromptServer.instance.routes.get("/danbooru_anima/cf_status")
    async def cf_status(request):
        try:
            from .donmai_client import clearance_active
            active = bool(clearance_active())
        except Exception:
            active = False
        return web.json_response({"active": active})

    @PromptServer.instance.routes.post("/danbooru_anima/search")
    async def search(request):
        """搜索帖子（带内存缓存，1 小时过期）"""
        try:
            data = await request.json()
            tags = data.get("tags", "")
            page = int(data.get("page", 1))
            limit = int(data.get("limit", 12))
            rating = data.get("rating", None)
            order = data.get("order", None)
            force = data.get("force", False)
            before_id = data.get("before_id", None)
            before_score = data.get("before_score", None)
            tail = bool(data.get("tail"))
            # count / 翻页都是同步 HTTP。放在事件循环上会堵住 /prompt，
            # 加载下一页期间点的运行要等这一页回来才进队列。
            def _count_blocking():
                try:
                    return int(count_posts(tags, rating) or 0)
                except Exception:
                    return 0

            total = await asyncio.to_thread(_count_blocking)
            pages = max(1, (total + max(limit, 1) - 1) // max(limit, 1)) if total else 0
            if tail:
                # 真正的末尾：倒序取一页。数字 page 在大结果集上会超时或被站点截到 1000 页。
                before_id = None
                before_score = None
                page = 1
                if order and "score" in str(order).lower():
                    order = "score_asc"
                else:
                    order = "id:asc"
                if total > 0:
                    rem = total % max(limit, 1)
                    if rem:
                        limit = rem
            # 查缓存（before_id / before_score 进 key，避免游标串页）
            ck = _search_cache_key(tags, page, limit, rating, order, before_id, before_score)
            cached = _search_cache.get(ck)
            if (not force) and cached and time.time() - cached["ts"] < _SEARCH_CACHE_TTL:
                hit_posts = ((cached.get("data") or {}).get("posts") or [])
                # 有总数却缓存了空列表：多半是上次超时/500，不能接着骗「没有结果」
                if hit_posts or total <= 0:
                    print(f"[DanbooruAnima] 検索キャッシュにヒット: '{tags}'")
                    hit = dict(cached["data"] or {})
                    hit["total"] = total
                    hit["pages"] = pages
                    hit["tail"] = tail
                    return web.json_response(hit)

            print(f"[DanbooruAnima] 検索: tags='{tags}' page={page} limit={limit} before_id={before_id} before_score={before_score} tail={tail}")

            def _search_blocking():
                return search_posts(tags, page, limit, rating, order, before_id=before_id, before_score=before_score)

            posts = await asyncio.to_thread(_search_blocking)
            validated = []
            missing_categories = set()
            for p in posts:
                try:
                    p = _seed_post_cache(p, overwrite=True)
                except ValueError:
                    p = await asyncio.to_thread(_get_post_cached, p.get("id"))
                    if p is None:
                        raise RuntimeError("Danbooru search returned incomplete post metadata")
                tags_for_post, official_categories = _post_tag_data(p)
                missing_categories.update(t for t in tags_for_post if t not in official_categories)
                validated.append(p)
            posts = validated
            cat_map = await asyncio.to_thread(get_tag_categories_batch, list(missing_categories)) if missing_categories else {}

            simplified = []
            for p in posts:
                is_video = p.get("file_ext", "") in ("mp4", "webm", "gif") or "ugoira" in p.get("tag_string", "")
                groups, _ = _classify_post_tags(p, cat_map)
                tag_list = groups["all"]
                # 翻译
                _translations = {}
                for t in tag_list:
                    cn = _EN_TO_CN.get(t)
                    if cn:
                        _translations[t] = cn
                # 预览图：视频帖取最大档（720 级，与后端输出一致）；图片帖取 500px 内最佳档（瀑布流清晰）
                _sample_url = ""
                _ma = p.get("media_asset", {}) or {}
                _variants = [v for v in (_ma.get("variants", []) if isinstance(_ma, dict) else []) if v.get("type", "") not in ("original",)]
                if _variants:
                    _variants.sort(key=lambda v: -(v.get("width", 0) or 0))
                    if is_video:
                        _best = _variants[0]
                    else:
                        _best = next((v for v in _variants if (v.get("width", 0) or 0) <= 500), None)
                        if _best is None and _variants:
                            _best = _variants[-1]
                    _sample_url = _best.get("url", "") or ""
                simplified.append({
                    "id": p.get("id"),
                    "preview_url": p.get("preview_file_url", "") or p.get("large_file_url", "") or "",
                    "large_url": p.get("large_file_url", "") or p.get("file_url", "") or "",
                    "file_url": p.get("file_url", "") or "",
                    "sample_url": _sample_url,
                    "is_video": is_video,
                    "tags": p.get("tag_string", ""),
                    "rating": p.get("rating", ""),
                    "score": p.get("score", 0),
                    "width": p.get("image_width", 0),
                    "height": p.get("image_height", 0),
                    "classified": groups,
                    "translations": _translations,
                })

            # 空结果且 count>0：不写入缓存，避免把超时冻成「没有结果」
            resp_data = {"success": True, "posts": simplified, "page": page, "total": total, "pages": pages, "tail": tail}
            if simplified or total <= 0:
                _search_cache[ck] = {"data": resp_data, "ts": time.time()}
                if len(_search_cache) > 200:
                    for k in list(_search_cache.keys())[:30]:
                        del _search_cache[k]
            else:
                _search_cache.pop(ck, None)
            print(f"[DanbooruAnima] 検索結果: {len(simplified)} 件 total={total} pages={pages}")
            return web.json_response(resp_data)
        except Exception as e:
            import traceback
            print(f"[DanbooruAnima] 検索に失敗: {e}\n{traceback.format_exc()}")
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.get("/danbooru_anima/refresh_index")
    async def refresh_index(request):
        """手动刷新中文索引"""
        try:
            _CN_INDEX.clear()
            _CHAR_INDEX.clear()
            global _CN_INDEX_LOADED
            _CN_INDEX_LOADED = False
            _ensure_cn_index(force_reload=True)
            total = sum(len(v) for v in _CN_INDEX.values())
            return web.json_response({"success": True, "entries": len(_CN_INDEX), "tags": total})
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.get("/danbooru_anima/build_tag_table_progress")
    async def build_tag_table_progress(request):
        return web.json_response(_build_table_progress)

    @PromptServer.instance.routes.get("/danbooru_anima/build_tag_table")
    async def build_tag_table(request):
        """在后台线程执行，避免阻塞事件循环"""
        _build_table_progress.clear()
        _build_table_progress.update({"current": "启动中...", "total_groups": 0, "done_groups": 0, "result": None})

        def _run():
            try:
                fp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tag_groups.json")
                with open(fp, "r", encoding="utf-8") as f:
                    existing = json.load(f)
                tag_to_groups = existing.get("tag_to_groups", {})
                # 按 tag_group 从 Danbooru API 批量拉取
                api_groups = {
                    "body_parts": "body_features", "hair": "body_features",
                    "attire": "clothing", "sexual_attire": "clothing",
                    "accessories": "accessories",
                    "backgrounds": "background", "locations": "background",
                    "posture": "pose", "gestures": "pose",
                    "facial_expression": "expression",
                    "image_composition": "other", "visual_aesthetic": "other",
                    "colors": "other", "techniques": "other",
                    "flowers": "other", "food": "other", "objects": "other",
                    "vehicles": "other", "weapons": "other", "cards": "other",
                    "plants": "other", "history": "other",
                }
                api_groups_list = list(api_groups.items())
                _build_table_progress["total_groups"] = len(api_groups_list)
                new_tags = 0
                for i, (grp, subcat) in enumerate(api_groups_list):
                    page = 1
                    while page <= 10:
                        url = f"https://danbooru.donmai.us/tags.json?search[tag_group]={grp}&limit=1000&page={page}"
                        _build_table_progress["current"] = f"拉取 {grp} 第{page}页"
                        try:
                            resp = _CDN_SESSION.get(url, timeout=15)
                            if resp.status_code != 200:
                                print(f"[DanbooruAnima] build_tag_table: {grp} page {page} → {resp.status_code}")
                                break
                            items = resp.json()
                            if not items:
                                break
                            for item in items:
                                tag = item.get("name", "")
                                if tag and subcat and tag not in tag_to_groups:
                                    tag_to_groups[tag] = [grp]
                                    new_tags += 1
                            page += 1
                            time.sleep(0.3)
                        except Exception:
                            break
                    _build_table_progress["done_groups"] = i + 1
                existing["tag_to_groups"] = tag_to_groups
                with open(fp, "w", encoding="utf-8") as f:
                    json.dump(existing, f, ensure_ascii=False, indent=2)
                _build_table_progress["result"] = {"success": True, "新增": new_tags, "总数": len(tag_to_groups)}
                _build_table_progress["current"] = "完成"
            except Exception as e:
                import traceback
                traceback.print_exc()
                _build_table_progress["result"] = {"success": False, "error": str(e)}
                _build_table_progress["current"] = f"失败: {e}"

        threading.Thread(target=_run, daemon=True).start()
        return web.json_response({"success": True, "message": "已启动"})

    @PromptServer.instance.routes.get("/danbooru_anima/post/{post_id}")
    async def post_detail(request):
        """获取帖子详情（含完整标签和 category，带缓存）"""
        try:
            post_id = _norm_pid(request.match_info.get("post_id"))
            print(f"[DanbooruAnima] 投稿詳細を取得: post_id={post_id}")
            post = await asyncio.to_thread(_get_post_cached, post_id)
            if not post:
                return web.json_response({"success": False, "error": "Complete post metadata unavailable"}, status=502)

            groups, category_map = await asyncio.to_thread(_classify_post_tags, post)
            tags = groups["all"]
            # Keep post.tags authoritative for postSnap; the display groups
            # reflect local edits for a post reached through ordinary search.
            groups = history.merged_groups(history.read(post_id) or {}, groups)
            print(f"[DanbooruAnima] 投稿 {post_id}: タグ {len(groups['all'])} 件")

            # 中文翻译
            _ensure_cn_index()
            translations = {}
            for t in groups["all"]:
                if _EN_TO_CN:
                    cn = _EN_TO_CN.get(t)
                    if cn:
                        translations[t] = cn

            return web.json_response({
                "success": True,
                "translations": translations,
                "post": {
                    "id": post.get("id"),
                    "preview_url": post.get("preview_file_url", "") or "",
                    "large_url": post.get("large_file_url", "") or "",
                    "file_url": post.get("file_url", "") or "",
                    "tags": tags,
                    "category_map": category_map,
                    "rating": post.get("rating", ""),
                    "score": post.get("score", 0),
                },
                "classified": {
                    "quality_meta": groups["quality_meta"],
                    "count": groups["count"],
                    "character": groups["character"],
                    "series": groups["series"],
                    "artist": groups["artist"],
                    "general": groups["general"],
                    "all": groups["all"],
                }
            })
        except Exception as e:
            import traceback
            print(f"[DanbooruAnima] 投稿詳細の取得に失敗: {e}\n{traceback.format_exc()}")
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.get("/danbooru_anima/translate_post/{post_id}")
    async def translate_post(request):
        """轻量翻译接口：仅本地索引（毫秒），API 补充由 JS 异步调 batch_translate"""
        try:
            post_id = request.match_info.get("post_id")
            post = _get_post_cached(post_id)
            if not post:
                return web.json_response({"success": False, "error": "no post"}, status=404)
            _ensure_cn_index()
            tags = [t.strip() for t in post.get("tag_string", "").split() if t.strip()]
            translations = {}
            for t in tags:
                cn = _EN_TO_CN.get(t)
                if cn:
                    translations[t] = cn
            return web.json_response({"success": True, "translations": translations, "total_tags": len(tags), "translated": len(translations)})
        except Exception as e:
            import traceback
            print(f"[DanbooruAnima] translate_post エラー: {e}\n{traceback.format_exc()}")
            return web.json_response({"success": False, "error": str(e)}, status=500)
    
    @PromptServer.instance.routes.get("/danbooru_anima/diag_index")
    async def diag_index(request):
        """诊断：查看本地中文索引状态"""
        _ensure_cn_index()
        return web.json_response({
            "loaded": _CN_INDEX_LOADED,
            "entries": len(_CN_INDEX),
            "chars": len(_CHAR_INDEX),
            "sample": list(_CN_INDEX.keys())[:5] if _CN_INDEX else [],
        })

    # TLS-bypass diagnostic endpoint disabled.

    @PromptServer.instance.routes.get("/danbooru_anima/image_proxy")
    async def image_proxy(request):
        """CDN 图片代理：缩略图 10 并发+磁盘缓存；原图/sample 仍 3 并发且不落盘。"""
        file_url = request.query.get("url")
        if not file_url:
            return web.json_response({"error": "missing url"}, status=400)
        # SSRF 防护：仅允许已知图片域名
        from urllib.parse import urlparse
        from .security_policy import require_https, raster_type
        try:
            require_https(file_url)
        except ValueError:
            return web.json_response({"error": "invalid URL"}, status=403)
        parsed = urlparse(file_url)
        allowed_hosts = {"gelbooru.com", "us.rule34.xxx", "api.rule34.xxx", "danbooru.donmai.us", "cdn.donmai.us", "donmai.us", "simg4.gelbooru.com", "img3.gelbooru.com", "video-cdn3.gelbooru.com", "videos-cdn.gelbooru.com"}
        host = parsed.hostname or ""
        if not any(host == h or host.endswith('.' + h) for h in allowed_hosts):
            return web.json_response({"error": "invalid host"}, status=403)
        is_thumb = _is_proxy_thumb_url(file_url)
        cache_path = _cdn_cache_path(file_url)
        if cache_path and os.path.isfile(cache_path):
            try:
                cached = await asyncio.to_thread(_read_cache_file, cache_path)
                if cached:
                    return web.Response(
                        body=cached,
                        content_type=raster_type(cached),
                        headers={"Cache-Control": "public, max-age=2592000, immutable", "X-Content-Type-Options": "nosniff"},
                    )
            except Exception:
                pass
        sem = _get_thumb_proxy_semaphore() if is_thumb else _get_image_proxy_semaphore()
        body = None
        ctype = _guess_image_ctype(file_url)
        async with sem:
            try:
                resp = await asyncio.to_thread(_CDN_SESSION.get, file_url, timeout=15)
                if resp.status_code == 200 and resp.content:
                    ctype = raster_type(resp.content)
                    body = resp.content
            except Exception:
                pass
        if not body:
            return web.json_response({"error": "proxy fail"}, status=502)
        if cache_path and len(body) <= 512 * 1024:
            try:
                await asyncio.to_thread(_write_cache_file, cache_path, body)
            except Exception:
                pass
        _cc = "public, max-age=2592000, immutable" if (is_thumb or len(body) <= 512 * 1024) else "public, max-age=86400"
        return web.Response(
            body=body,
            content_type=ctype,
            headers={"Cache-Control": _cc, "X-Content-Type-Options": "nosniff"},
        )

    @PromptServer.instance.routes.post("/danbooru_anima/batch_images")
    async def batch_images(request):
        """批量下载图片并返回 base64，前端分批渲染"""
        try:
            data = await request.json()
            urls = data.get("urls", [])
            if not urls:
                return web.json_response({"success": True, "images": []})
            # 限制最多 6 张
            urls = urls[:6]
            # SSRF 防护
            from urllib.parse import urlparse
            _ah = {"gelbooru.com","us.rule34.xxx","api.rule34.xxx","danbooru.donmai.us","cdn.donmai.us","simg4.gelbooru.com","img3.gelbooru.com","video-cdn3.gelbooru.com","videos-cdn.gelbooru.com"}
            urls = [u for u in urls if any((urlparse(u).hostname or "") == h or (urlparse(u).hostname or "").endswith("." + h) for h in _ah)]
            # 并发下载
            async def _dl(url):
                try:
                    async with _get_image_proxy_semaphore():
                        resp = await asyncio.to_thread(_CDN_SESSION.get, url, timeout=15)
                        if resp.status_code == 200:
                            from .security_policy import raster_type
                            raster_type(resp.content)
                            return {"url": url, "base64": base64.b64encode(resp.content).decode()}
                except Exception:
                    pass
                return {"url": url, "base64": None}
            tasks = [_dl(u) for u in urls]
            results = await asyncio.gather(*tasks)
            return web.json_response({"success": True, "images": results})
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/translate_tags")
    async def translate_tags(request):
        """批量查询标签的中文翻译 — 用户覆盖 > 本地缓存（需传 cloud=true 才调云翻译）"""
        try:
            data = await request.json()
            tags = data.get("tags", [])
            use_cloud = data.get("cloud", False)
            if not tags:
                return web.json_response({"success": True, "translations": {}})
            _ensure_cn_index()
            user_trans = load_user_translations()
            result = {}
            unknown = []
            for t in tags:
                tl = t.strip().lower()
                tl_und = tl.replace(" ", "_")
                if t in user_trans:
                    result[t] = user_trans[t]
                    continue
                if tl in user_trans:
                    result[t] = user_trans[tl]
                    continue
                if tl_und in user_trans:
                    result[t] = user_trans[tl_und]
                    continue
                cn = _EN_TO_CN.get(tl) or _EN_TO_CN.get(tl_und)
                if cn:
                    result[t] = cn.split(",")[0].strip()
                else:
                    unknown.append(t)
            # 只有明确传 cloud=true 才调云翻译
            if unknown and use_cloud:
                settings = load_settings()
                provider = settings.get("translation_provider", "google")
                if provider != "off":
                    api_key = settings.get("translation_api_key", "") or settings.get("llm_api_key", "") or settings.get("api_key", "")
                    model = settings.get("translation_model", "") or settings.get("llm_model", "") or settings.get("model", "")
                    base_url = settings.get("translation_base_url", "") or settings.get("llm_base_url", "") or settings.get("base_url", "")
                    # 解析内置模型预设 → 实际 model/base_url
                    from .config import MODEL_PRESETS
                    mp = MODEL_PRESETS.get(model, None)
                    if mp:
                        model = mp.get("model", model)
                        base_url = mp.get("base_url", "") or base_url
                    for i in range(0, len(unknown), 8):
                        batch = unknown[i:i+8]
                        cloud_results = cloud_translate(batch, provider=provider, api_key=api_key, model=model, base_url=base_url, baidu_appid=settings.get("translation_baidu_appid", ""))
                        for t, cn in cloud_results.items():
                            result[t] = cn
            return web.json_response({"success": True, "translations": result})
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/cloud_translate")
    async def cloud_translate_api(request):
        """云端翻译（不查本地缓存，直接调云服务）"""
        try:
            data = await request.json()
            tags = data.get("tags", [])
            provider = data.get("provider", "google")
            api_key = data.get("api_key", "")
            model = data.get("model", "")
            base_url = data.get("base_url", "")
            as_sentence = data.get("as_sentence", False)
            from_lang = data.get("from_lang", "en")
            to_lang = data.get("to_lang", "zh")
            baidu_appid = data.get("baidu_appid", "")
            if not tags:
                return web.json_response({"success": True, "translations": {}})
            results = cloud_translate(tags, provider=provider, api_key=api_key, model=model, base_url=base_url, as_sentence=as_sentence, from_lang=from_lang, to_lang=to_lang, baidu_appid=baidu_appid)
            return web.json_response({"success": True, "translations": results})
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/llm_models")
    async def llm_models_api(request):
        """按用户填的地址拉取 OpenAI 兼容模型列表。Key 只转发给该地址，不写日志。"""
        try:
            from .cloud_translate import list_llm_models
            data = await request.json()
            models, err = list_llm_models(data.get("base_url", ""), data.get("api_key", ""))
            if err:
                return web.json_response({"success": False, "error": err})
            return web.json_response({"success": True, "models": models})
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/save_translation")
    async def save_translation_api(request):
        """保存用户手动纠正的翻译"""
        try:
            data = await request.json()
            tag = data.get("tag", "").strip()
            cn = data.get("cn", "").strip()
            if not tag:
                return web.json_response({"success": False, "error": "tag required"}, status=400)
            ok = save_user_translation(tag, cn)
            return web.json_response({"success": ok})
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/clear_translation_cache")
    async def clear_translation_cache(request):
        """清除云端翻译缓存"""
        ok = clear_cloud_cache()
        return web.json_response({"success": ok})

    @PromptServer.instance.routes.post("/danbooru_anima/local_tags")
    async def local_tags(request):
        """纯本地模糊搜索（毫秒级），打字时自动触发"""
        try:
            data = await request.json()
            query = data.get("query", "").strip()
            if not query or len(query) < 2:
                return web.json_response({"success": True, "tags": []})
            tags = _search_local(query)
            tags = [t for t in tags if " " not in t["tag"]]
            return web.json_response({"success": True, "tags": tags[:15]})
        except Exception:
            return web.json_response({"success": True, "tags": []})

    @PromptServer.instance.routes.post("/danbooru_anima/fuzzy_tags")
    async def fuzzy_tags(request):
        """
        本地 + 可选云端搜索。
        cloud: true → 本地查完后再调远程语义 API 补充
        cloud: false / 缺省 → 只本地搜索（毫秒级）
        """
        try:
            data = await request.json()
            query = data.get("query", "").strip()
            cloud = False  # Local lookup only in this fork.
            if not query or len(query) < 1:
                return web.json_response({"success": True, "tags": []})

            # 内存缓存（10分钟）— 云端结果不缓存（避免云端数据过期）
            if not cloud:
                cached = _get_cached(query)
                if cached is not None:
                    return web.json_response({"success": True, "tags": cached, "from_cache": True})

            # ── 本地索引搜索 ──
            tags = _search_local(query)

            # ── 云端搜索（仅当 cloud=True 时） ──
            if cloud:
                try:
                    exist = {t["tag"] for t in tags}
                    api_queries = [query]
                    has_cjk = any('\u4e00' <= c <= '\u9fff' for c in query)
                    if has_cjk and '·' not in query:
                        api_queries.append(query + '·')
                    for aq in api_queries:
                        try:
                            ds = requests.post(
                                "https://sakizuki-danboorusearch.hf.space/api/search",
                                json={"query": aq, "limit": 12, "top_k": 5, "show_nsfw": False},
                                timeout=8
                            )
                        except Exception:
                            continue
                        if ds and ds.status_code == 200:
                            try:
                                body = ds.json()
                            except Exception:
                                continue
                            for item in (body.get("results") or body.get("tags") or body.get("data") or []):
                                tag = item.get("tag") or item.get("name") or ""
                                cn = item.get("cn_name") or item.get("translation") or item.get("chinese") or ""
                                if tag:
                                    for cn_part in cn.split(","):
                                        cn_part = cn_part.strip()
                                        if cn_part:
                                            _CN_INDEX.setdefault(cn_part, [])
                                            if tag not in _CN_INDEX[cn_part]:
                                                _CN_INDEX[cn_part].append(tag)
                                                global _EN_TO_CN
                                                if tag not in _EN_TO_CN:
                                                    _EN_TO_CN[tag] = cn_part
                                                for ch in cn_part:
                                                    if ch not in _CHAR_INDEX:
                                                        _CHAR_INDEX[ch] = set()
                                                    _CHAR_INDEX[ch].add(cn_part)
                                                _fuzzy_cache.clear()
                                                _save_persist_cn(tag, cn_part)
                                if tag and tag not in exist:
                                    tags.append({"tag": tag, "cn": cn, "src": "语义"})
                                    exist.add(tag)
                except Exception:
                    pass  # API 失败不影响本地结果
                # 云端结果按 src 排序：本地靠前，语义靠后
                tags.sort(key=lambda t: 0 if t.get("src") == "本地" else 1)

            tags = [t for t in tags if " " not in t["tag"]]
            tags = tags[:50]
            if not cloud:
                _set_cached(query, tags)
            return web.json_response({"success": True, "tags": tags})
        except Exception as e:
            # 只有本地搜索也炸了才走到这里，极少
            return web.json_response({"success": True, "tags": []})



    @PromptServer.instance.routes.post("/danbooru_anima/tag_categories")
    async def tag_categories(request):
        """批量查询 tag category"""
        try:
            data = await request.json()
            tags = data.get("tags", [])
            category_map = get_tag_categories_batch(tags)
            return web.json_response({"success": True, "categories": category_map})
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/set_language")
    async def set_language(request):
        """从浏览器端接收 UI 语言并缓存，使 Python 端也能知道当前语言"""
        try:
            data = await request.json()
            lang = normalize_ui_lang(data.get("language", "en-US") or "en-US")
            with open(_LANG_STORE_PATH, "w", encoding="utf-8") as f:
                json.dump({"language": lang}, f)
            # 更新全局变量，让当前进程生效
            global _COMFY_LANG
            _COMFY_LANG = lang
            print(f"[DanbooruAnima] 言語設定を更新: {lang}")
            return web.json_response({"success": True, "language": lang})
        except Exception as e:
            import traceback
            print(f"[DanbooruAnima] set_language エラー: {e}\n{traceback.format_exc()}")
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.get("/danbooru_anima/settings")
    async def get_settings(request):
        s = load_settings()
        for k in list(s.keys()):
            if "key" in k or "secret" in k or "token" in k: s[k] = "***"
        return web.json_response({"success": True, "settings": s})

    @PromptServer.instance.routes.post("/danbooru_anima/settings")
    async def update_settings(request):
        try:
            data = await request.json()
            with _SETTINGS_WRITE_LOCK:
                settings = load_settings()
                allowed_keys = ("danbooru_username", "danbooru_user_id", "danbooru_api_key", "blacklist_tags", "translation_provider", "translation_api_key", "translation_model", "translation_base_url", "translation_baidu_appid",)
                for key in allowed_keys:
                    if key in data:
                        old_val = settings.get(key)
                        new_val = data[key]
                        if isinstance(new_val, str) and new_val.strip() == "***":
                            continue
                        if old_val != new_val and key in ("original_resolution", "blacklist_tags"):
                            # 原图输出切换 → 清空结果缓存，下次 browse() 重新构建
                            with _result_cache_lock:
                                _result_cache.clear()
                        settings[key] = new_val
                if not save_settings(settings):
                    raise RuntimeError("Settings could not be saved")
            return web.json_response({"success": True})
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.get("/danbooru_anima/danbooru_auth")
    async def danbooru_auth_get(request):
        """总设置读取 D 站登录名和 API Key。通用 settings 接口会把 Key 打成 ***。"""
        s = load_settings()
        return web.json_response({
            "success": True,
            "username": s.get("danbooru_username") or "",
            "user_id": s.get("danbooru_user_id") or "",
            "api_key": "***" if s.get("danbooru_api_key") else "",
        })

    @PromptServer.instance.routes.post("/danbooru_anima/danbooru_auth_test")
    async def danbooru_auth_test(request):
        """用 profile.json 确认这对凭据确实登进了哪个账号。"""
        try:
            data = await request.json()
        except Exception:
            data = {}
        user = str((data or {}).get("username") or "").strip()
        key = str((data or {}).get("api_key") or "").strip()
        settings = load_settings()
        user_id = str((data or {}).get("user_id") or "").strip()
        if key == "***" and user == settings.get("danbooru_username"):
            key = settings.get("danbooru_api_key") or ""
        if not user or not key or key == "***" or not user_id.isascii() or not user_id.isdigit() or int(user_id) <= 0:
            return web.json_response({"success": False, "error": "Danbooru Username, numeric User ID and API Key are required."})
        settings["danbooru_username"] = user
        settings["danbooru_user_id"] = user_id
        settings["danbooru_api_key"] = key
        if not save_settings(settings):
            return web.json_response({"success": False, "error": "Could not save Danbooru credentials."})

        def _public_err(exc):
            text = str(exc or "")
            if key and key in text:
                return "连接失败"
            cut = text.lower().find("basic ")
            if cut >= 0:
                text = text[:cut] + "Basic ***"
            return (text[:240] or "连接失败")

        try:
            from .donmai_client import DonmaiBlocked, get as donmai_get
            resp = await asyncio.to_thread(
                lambda: donmai_get(
                    "https://danbooru.donmai.us/profile.json",
                    timeout=20,
                    auth=(user, key),
                    auth_fallback=False,
                )
            )
        except DonmaiBlocked as e:
            return web.json_response({"success": False, "error": str(e)})
        except Exception as e:
            return web.json_response({"success": False, "error": _public_err(e)})
        code = int(getattr(resp, "status_code", 0) or 0)
        if code == 401:
            return web.json_response({
                "success": False,
                "error": "D 站拒绝了这对用户名和 API Key。请到个人页重新生成 API Key，用户名填登录名。",
            })
        if code == 429:
            return web.json_response({
                "success": False,
                "error": "D 站暂时限流（429）。凭据已保存，过一会儿再测。",
            })
        if code != 200:
            return web.json_response({"success": False, "error": "D 站返回 HTTP %s" % code})
        try:
            body = resp.json() or {}
        except Exception:
            body = {}
        if not isinstance(body, dict) or not body.get("name"):
            return web.json_response({"success": False, "error": "D 站没有返回账号信息，请再试一次。"})
        return web.json_response({
            "success": True,
            "name": body.get("name") or user,
            "level": body.get("level_string") or "",
        })

    @PromptServer.instance.routes.post("/danbooru_anima/danbooru_favorite")
    async def remote_favorite(request):
        from .danbooru_favorites import favorite
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Invalid favorite request")
            result = await asyncio.to_thread(favorite, body.get("pid"), body.get("action", "status"))
            return web.json_response({"success": True, **result})
        except (TypeError, ValueError) as exc:
            return web.json_response({"success": False, "error": str(exc)}, status=400)
        except RuntimeError as exc:
            return web.json_response({"success": False, "error": str(exc)}, status=502)

    # ── 标签收藏夹 API ─────────────────────────────────

    @PromptServer.instance.routes.get("/danbooru_anima/favorites")
    async def get_favorites(request):
        """获取收藏。?cats=artists,characters 可只返回标签分类，避免把图片收藏整包传给弹窗。"""
        try:
            raw_cats = (request.query.get("cats") or "").strip()
            body = await asyncio.to_thread(_favorites_get_body, raw_cats)
            return web.Response(text=body, content_type="application/json")
        except Exception as e:
            import traceback
            print("[DanbooruAnima] GET /favorites に失敗: %s\n%s" % (e, traceback.format_exc()))
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/favorites/add")
    async def add_favorite(request):
        """添加收藏 {tag, category, thumb_url, cn}"""
        try:
            from favorites import load_favorites, save_favorites
            data = await request.json()
            tag = data.get("tag", "").strip()
            category = data.get("category", "general")  # artists/characters/series/general
            thumb_url = data.get("thumb_url", "")
            cn = data.get("cn", "")
            if not tag:
                return web.json_response({"success": False, "error": "tag required"})
            favs = load_favorites()
            if category not in favs:
                favs[category] = {}
            if category == "images" and data.get("cache_classified"):
                obj, tags_str = _danbooru_parse_fav_cn(cn)
                if obj is None:
                    obj = {"tags": str(cn or ""), "large_url": ""}
                    tags_str = obj["tags"]
                if "series" not in obj:
                    obj = _classify_danbooru_image_cn(obj, tags_str)
                    cn = json.dumps(obj, ensure_ascii=False)
            entry = {"thumb": thumb_url, "cn": cn}
            tags = data.get("tags")
            if isinstance(tags, list):
                entry["tags"] = [str(t).strip() for t in tags if str(t).strip()]
            elif isinstance(tags, str) and tags.strip():
                entry["tags"] = [t.strip() for t in tags.replace("，", ",").replace(",", " ").split() if t.strip()]
            cp = (data.get("copyright_name") or data.get("series") or "").strip()
            if cp:
                entry["copyright_name"] = cp
            favs[category][tag] = entry
            save_favorites(favs)
            if category in ("artists", "characters", "series", "general") and thumb_url:
                try:
                    from fav_thumbs import maybe_cache_on_add
                    maybe_cache_on_add("d", tag, thumb_url)
                except Exception:
                    pass
            out = {"success": True}
            if category == "images":
                out["cn"] = entry.get("cn", cn)
            return web.json_response(out)
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/favorites/remove")
    async def remove_favorite(request):
        """删除收藏 {tag, category}"""
        try:
            from favorites import load_favorites, save_favorites
            data = await request.json()
            tag = data.get("tag", "").strip()
            category = data.get("category", "general")
            if not tag:
                return web.json_response({"success": False, "error": "tag required"})
            favs = load_favorites()
            if category in favs and tag in favs[category]:
                del favs[category][tag]
                # 同时从文件夹中移除引用
                if "_folders" in favs and category in favs["_folders"]:
                    for fname in list(favs["_folders"][category].keys()):
                        folder_items = favs["_folders"][category][fname]
                        if tag in folder_items:
                            folder_items.remove(tag)
                save_favorites(favs)
            return web.json_response({"success": True})
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/favorites/star")
    async def favorites_star(request):
        """切换标签星标 {tag, category}"""
        try:
            from favorites import load_favorites, save_favorites
            data = await request.json()
            tag = data.get("tag", "").strip()
            category = data.get("category", "")
            if not tag or category not in ("artists", "characters", "series", "general"):
                return web.json_response({"success": False, "error": "invalid params"})
            favs = load_favorites()
            items = favs.setdefault(category, {})
            info = items.get(tag)
            if not info:
                return web.json_response({"success": False, "error": "tag not found"})
            if isinstance(info, dict):
                info["starred"] = not info.get("starred", False)
            else:
                items[tag] = {"starred": True}
            save_favorites(favs)
            return web.json_response({"success": True, "starred": items[tag].get("starred", False) if isinstance(items[tag], dict) else True})
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/favorites/rate")
    async def favorites_rate(request):
        """Set 0-5 rating on a favorite {tag, category, rating} without wiping other fields."""
        try:
            from favorites import load_favorites, save_favorites
            data = await request.json()
            tag = data.get("tag", "").strip()
            category = data.get("category", "")
            try:
                rating = int(data.get("rating", 0))
            except (TypeError, ValueError):
                rating = 0
            if rating < 0:
                rating = 0
            if rating > 5:
                rating = 5
            if not tag or category not in ("artists", "characters", "series", "general"):
                return web.json_response({"success": False, "error": "invalid params"})
            favs = load_favorites()
            items = favs.setdefault(category, {})
            info = items.get(tag)
            if not info:
                return web.json_response({"success": False, "error": "tag not found"})
            if not isinstance(info, dict):
                items[tag] = {"starred": True, "rating": rating}
                info = items[tag]
            else:
                info["rating"] = rating
            save_favorites(favs)
            starred = bool(info.get("starred") or info.get("star"))
            return web.json_response({"success": True, "rating": rating, "starred": starred})
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/favorites/note")
    async def favorites_note(request):
        """\u8bbe\u7f6e\u6536\u85cf\u6807\u7b7e\u5907\u6ce8\u540d {tag, category, note}\uff08note \u4e3a\u7a7a = \u6e05\u9664\uff09"""
        try:
            from favorites import load_favorites, save_favorites
            data = await request.json()
            tag = data.get("tag", "").strip()
            category = data.get("category", "")
            note = (data.get("note") or "").strip()
            if not tag or category not in ("artists", "characters", "series", "general"):
                return web.json_response({"success": False, "error": "invalid params"})
            favs = load_favorites()
            items = favs.setdefault(category, {})
            if not isinstance(items.get(tag), dict):
                items[tag] = {}
            items[tag]["note"] = note
            save_favorites(favs)
            return web.json_response({"success": True})
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/favorites/folder")
    async def favorites_folder(request):
        """文件夹操作 {action, category, name, new_name, item_keys, target_folder}"""
        try:
            from favorites import (
                load_favorites, save_favorites, folder_create, folder_rename, folder_delete,
                folder_move, folder_remove_from_all, folder_pin, folder_unpin, folder_reorder,
            )
            data = await request.json()
            action = data.get("action")
            category = data.get("category", "")
            if not action or not category:
                return web.json_response({"success": False, "error": "action and category required"})
            if category not in ("artists", "characters", "series", "general", "images"):
                return web.json_response({"success": False, "error": "invalid category"})
            favs = load_favorites()
            extra = {}
            if action == "create":
                ok, err = folder_create(favs, category, data.get("name", ""))
                if not ok: return web.json_response({"success": False, "error": err})
            elif action == "rename":
                ok, err = folder_rename(favs, category, data.get("name", ""), data.get("new_name", ""))
                if not ok: return web.json_response({"success": False, "error": err})
            elif action == "delete":
                ok, err = folder_delete(favs, category, data.get("name", ""))
                if not ok: return web.json_response({"success": False, "error": err})
            elif action == "move":
                ok, err = folder_move(favs, category, data.get("item_keys", []), data.get("target_folder", ""))
                if not ok: return web.json_response({"success": False, "error": err})
            elif action == "remove_from_all":
                ok, err = folder_remove_from_all(favs, category, data.get("item_keys", []))
                if not ok: return web.json_response({"success": False, "error": err})
            elif action == "pin":
                ok, err = folder_pin(favs, category, data.get("name", ""))
                if not ok: return web.json_response({"success": False, "error": err})
            elif action == "unpin":
                ok, err = folder_unpin(favs, category, data.get("name", ""))
                if not ok: return web.json_response({"success": False, "error": err})
            elif action == "reorder":
                ok, err = folder_reorder(favs, category, data.get("pinned"), data.get("order"))
                if not ok: return web.json_response({"success": False, "error": err})
                extra["pinned"] = (favs.get("_folder_pinned") or {}).get(category, [])
                extra["order"] = (favs.get("_folder_order") or {}).get(category, [])
            else:
                return web.json_response({"success": False, "error": f"unknown action: {action}"})
            save_favorites(favs)
            extra["success"] = True
            return web.json_response(extra)
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.get("/danbooru_anima/favorites/export")
    async def export_favorites(request):
        """导出全部收藏为 JSON 文件（直接下载）"""
        try:
            from favorites import load_favorites
            favs = load_favorites()
            body = json.dumps(favs, ensure_ascii=False, indent=2)
            return web.Response(
                body=body,
                content_type="application/json",
                headers={
                    "Content-Disposition": f'attachment; filename="danbooru_favorites_{time.strftime("%Y-%m-%d")}.json"',
                    "Cache-Control": "no-cache",
                }
            )
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/favorites/import")
    async def import_favorites(request):
        """导入收藏：mode=merge（不覆盖）或 overwrite（覆盖）"""
        try:
            from favorites import load_favorites, save_favorites, FOLDER_CATS, sync_folder_lists, merge_folder_name_maps
            data = await request.json()
            imported = data.get("favorites", {})
            mode = data.get("mode", "merge")
            if not isinstance(imported, dict):
                return web.json_response({"success": False, "error": "格式错误，需要 favorites 对象"})
            favs = load_favorites()

            import_folders = imported.pop("_folders", {})
            import_order = imported.pop("_folder_order", {})
            import_pinned = imported.pop("_folder_pinned", {})

            if mode == "overwrite":
                # ── 覆盖模式 ──
                # 1. 记下当前所有图片 ID
                all_current_ids = set()
                for cat, items in favs.items():
                    if isinstance(items, dict) and not cat.startswith("_"):
                        all_current_ids.update(items.keys())
                # 2. 清空文件夹结构
                favs["_folders"] = {}
                favs["_folder_order"] = {}
                favs["_folder_pinned"] = {}
                # 3. 导入数据覆盖/添加
                for cat, tags in imported.items():
                    if not isinstance(tags, dict) or cat.startswith("_"):
                        continue
                    favs[cat] = dict(tags)  # 完全替换
                # 4. 应用导入的文件夹
                for cat, folders in import_folders.items():
                    if not isinstance(folders, dict):
                        continue
                    if cat not in favs["_folders"]:
                        favs["_folders"][cat] = {}
                    for fname, items in folders.items():
                        if not isinstance(items, list):
                            continue
                        favs["_folders"][cat][fname] = list(items)
                if isinstance(import_order, dict):
                    favs["_folder_order"] = dict(import_order)
                if isinstance(import_pinned, dict):
                    favs["_folder_pinned"] = dict(import_pinned)
                # 5. 不在导入数据中的原图片归入未分类
                import_ids = set()
                for cat, items in imported.items():
                    if isinstance(items, dict) and not cat.startswith("_"):
                        import_ids.update(items.keys())
                orphaned = all_current_ids - import_ids
                # 确保这些图片数据还在 favs 中，但不在任何文件夹里
                for oid in orphaned:
                    for cat in list(favs.keys()):
                        if isinstance(favs[cat], dict) and not cat.startswith("_") and oid in favs[cat]:
                            break
                _imported_cnt = sum(len(v) for k, v in imported.items() if isinstance(v, dict) and not k.startswith("_"))
                msg = f"覆盖导入完成：已导入 {_imported_cnt} 条，{len(orphaned)} 条原收藏移到未分类"

            else:
                # ── 合并模式（不覆盖） ──
                if "_folders" not in favs:
                    favs["_folders"] = {}
                cat_count = 0
                new_items = set()
                for cat, tags in imported.items():
                    if not isinstance(tags, dict) or cat.startswith("_"):
                        continue
                    if cat not in favs:
                        favs[cat] = {}
                    for k, v in tags.items():
                        if k not in favs[cat]:
                            favs[cat][k] = v
                            new_items.add(k)
                            cat_count += 1
                # 只添加新图片到文件夹
                for cat, folders in import_folders.items():
                    if not isinstance(folders, dict):
                        continue
                    if cat not in favs["_folders"]:
                        favs["_folders"][cat] = {}
                    for fname, items in folders.items():
                        if not isinstance(items, list):
                            continue
                        if fname not in favs["_folders"][cat]:
                            favs["_folders"][cat][fname] = []
                        for k in items:
                            if k in new_items and k not in favs["_folders"][cat][fname]:
                                favs["_folders"][cat][fname].append(k)
                msg = f"合并完成：新增 {cat_count} 条（已有图片已跳过）"
                favs["_folder_order"] = merge_folder_name_maps(favs.get("_folder_order"), import_order)
                favs["_folder_pinned"] = merge_folder_name_maps(favs.get("_folder_pinned"), import_pinned)

            # 清理孤儿的文件夹引用（不创建占位符）
            for cat, folders in favs.get("_folders", {}).items():
                if cat not in favs:
                    favs[cat] = {}
                for _fname in list(folders.keys()):
                    folders[_fname] = [k for k in folders[_fname] if k in favs[cat]]
                    if not folders[_fname]:
                        del folders[_fname]
            for cat in FOLDER_CATS:
                sync_folder_lists(favs, cat, ensure=False)
            save_favorites(favs)
            return web.json_response({"success": True, "message": msg})
        except Exception as e:
            import traceback
            return web.json_response({"success": False, "error": str(e), "trace": traceback.format_exc()}, status=500)


    @PromptServer.instance.routes.get("/danbooru_anima/favorites/backfill_classified/status")
    async def favorites_backfill_classified_status(request):
        try:
            return web.json_response(danbooru_favorites_backfill_status())
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/favorites/backfill_classified")
    async def favorites_backfill_classified(request):
        """Local tag_db classify for old image favorites. Does not hit Danbooru posts."""
        try:
            try:
                data = await request.json()
            except Exception:
                data = {}
            if not isinstance(data, dict):
                data = {}
            result = backfill_favorites_classified(data.get("limit", 0))
            return web.json_response(result)
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)

    @PromptServer.instance.routes.post("/danbooru_anima/favorites/update_thumb")
    async def update_thumb(request):
        """更新缩略图 {tag, category, thumb_url}"""
        try:
            from favorites import load_favorites, save_favorites
            data = await request.json()
            tag = data.get("tag", "").strip()
            category = data.get("category", "general")
            thumb_url = data.get("thumb_url", "")
            if not tag:
                return web.json_response({"success": False, "error": "tag required"})
            favs = load_favorites()
            if category in favs and tag in favs[category]:
                favs[category][tag]["thumb"] = thumb_url
                save_favorites(favs)
            return web.json_response({"success": True})
        except Exception as e:
            return web.json_response({"success": False, "error": str(e)}, status=500)


    @PromptServer.instance.routes.post("/danbooru_anima/update_csv")
    async def update_csv(request):
        """从 DanbooruSearchOnline 更新 tags_enhanced.csv 并重建缓存"""
        import subprocess, shutil, os
        try:
            plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            csv_path = os.path.join(plugin_dir, "tags_enhanced.csv")
            csv_url = "https://raw.githubusercontent.com/SuzumiyaAkizuki/DanbooruSearchOnline/main/origin_database/tags_enhanced.csv"

            # 下载新 CSV
            print(f"[DanbooruAnima] 最新のタグデータベースを取得中...")
            resp = requests.get(csv_url, timeout=30)
            if resp.status_code != 200:
                return web.json_response({"success": False, "error": f"下载失败: HTTP {resp.status_code}"})

            with open(csv_path, "wb") as f:
                f.write(resp.content)
            print(f"[DanbooruAnima] タグデータベースを更新しました ({len(resp.content)/1024/1024:.1f} MB)")

            # 删除旧缓存，触发重建
            cache_dir = os.path.join(os.path.dirname(__file__), "tags_embedding")
            if os.path.isdir(cache_dir):
                shutil.rmtree(cache_dir)
                print(f"[DanbooruAnima] 旧キャッシュを削除しました")

            # 重置语义引擎的错误状态，下次请求自动重建
            try:
                from .tag_engine import DanbooruTagger
                DanbooruTagger._instance = None
            except:
                pass

            return web.json_response({"success": True, "message": "标签数据库已更新，缓存已清除，下次搜索将自动重建"})
        except Exception as e:
            import traceback
            print(f"[DanbooruAnima] 更新に失敗: {e}\n{traceback.format_exc()}")
            return web.json_response({"success": False, "error": str(e)}, status=500)


# 分类表构建进度（模块级，路由和后台线程共享）
_build_table_progress = {"current": "", "total_groups": 0, "done_groups": 0, "result": None}

# 启动所有 API 路由
register_routes()

# 注册语义搜索 API 路由（vec_search）
try:
    from .vec_search import register_routes as register_vec_routes
    register_vec_routes()
    print("[DanbooruAnima] 意味検索ルートを登録しました")
except ImportError:
    print("[DanbooruAnima] vec_search 未読み込み（依存関係を確認してください）")
except Exception as e:
    print(f"[DanbooruAnima] vec_search ルートの登録に失敗: {e}")

# ── 节点定义 ───────────────────────────────────────

# ── 语言检测 ────────────────────────────────────────
from .ui_lang import detect_ui_lang, normalize_ui_lang
_LANG_STORE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_lang_cache.json")

_COMFY_LANG = detect_ui_lang(_LANG_STORE_PATH)
print(f"[DanbooruAnima] UI言語: {_COMFY_LANG}")

# ── 标签类别翻译 ─────────────────────────────────────
_TRANSLATIONS = {}
_tl_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "translations.json")
if os.path.isfile(_tl_path):
    try:
        with open(_tl_path, "r", encoding="utf-8") as f:
            _TRANSLATIONS = json.load(f)
        print(f"[DanbooruAnima] 翻訳辞書を読み込みました: {list(_TRANSLATIONS.keys())}")
    except Exception as e:
        print(f"[DanbooruAnima] 翻訳辞書の読み込みに失敗: {e}")
else:
    print(f"[DanbooruAnima] 翻訳ファイルが見つかりません: {_tl_path}")

def _tl(key):
    """Legacy helper. Port IDs stay Chinese; UI language is JS / locales."""
    lang = _COMFY_LANG if _COMFY_LANG in _TRANSLATIONS else "en-US"
    return _TRANSLATIONS.get(lang, {}).get(key, _TRANSLATIONS.get("en-US", {}).get(key, key))

_PORT_ALL = "全部标签"
_PORT_QM = "质量/元标签"
_PORT_CNT = "数量标签"
_PORT_CHR = "角色标签"
_PORT_SRS = "系列标签"
_PORT_ART = "画师标签"
_PORT_GEN = "常规标签"
_PORT_UNCLASSIFIED = "未分类标签"

# 融合模式子分类需要的函数
from .tag_classifier import classify_general, _load_tag_groups, default_mappings_revision
from . import user_tag_config as user_config

# The source metadata remains intact. These exclusions apply only to node output.
# Keep a fallback for dictionary entries not detectable by the lexical rule.
_DEFAULT_OUTPUT_BLACKLIST = frozenset({
    "censored", "bar_censor", "mosaic_censoring", "convenient_censoring",
    "bubble_filter", "convenient_arm", "convenient_hair", "convenient_head",
    "convenient_leg", "convenient_necklace", "convenient_tail",
    "convenient_tentacle", "fake_scrollbar", "hair_over_breasts",
    "nude_filter", "outside_of_play_area", "redaction",
})
_CENSORSHIP_WORDS = frozenset({
    "censor", "censored", "censoring", "censorship",
    "uncensor", "uncensored", "uncensoring",
    "decensor", "decensored", "decensoring",
})


_SETTINGS_WRITE_LOCK = threading.RLock()


def _get_user_blacklist_set():
    try:
        raw = load_settings().get("blacklist_tags", "") or ""
        return {user_config.normalize_tag(t) for t in raw.replace(",", " ").split()}
    except Exception:
        return set()


def _get_mandatory_blacklist_set():
    blocked = set(_DEFAULT_OUTPUT_BLACKLIST)
    _, groups, _ = _load_tag_groups()
    blocked.update(user_config.normalize_tag(t) for t in groups.get("censorship", []))
    return blocked


def is_mandatory_blacklisted(tag, mandatory):
    tag = user_config.normalize_tag(tag)
    return tag in mandatory or bool(_CENSORSHIP_WORDS.intersection(tag.split("_")))


def update_output_blacklist(add=(), remove=()):
    """Edit only the user's settings; mandatory exclusions cannot be removed."""
    with _SETTINGS_WRITE_LOCK:
        settings = load_settings()
        raw = settings.get("blacklist_tags", "") or ""
        old = {user_config.normalize_tag(t) for t in raw.replace(",", " ").split()}
        new = (old | set(add)) - set(remove)
        if new != old:
            settings["blacklist_tags"] = ", ".join(sorted(new))
            if not save_settings(settings):
                raise RuntimeError("Blacklist settings could not be saved")
            user_config.clear_browser_cache()


def add_output_blacklist(tags):
    update_output_blacklist(tags)


def _get_blacklist_set():
    """Combine the upstream censorship group with mandatory and user exclusions."""
    return _get_mandatory_blacklist_set() | _get_user_blacklist_set()

class DanbooruBrowser:
    """
    Danbooru Browser
    内嵌浏览器，搜索/浏览 Danbooru 图片，选中后输出按 Anima 分类的 tags
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "selection_data": ("STRING", {"default": "{}", "multiline": True}),
                "rating_filter": ("STRING", {"default": "{}", "multiline": True}),
                "node_settings": ("STRING", {"default": "{}", "multiline": True}),
            },
            "optional": {
                "_tag_fusion": ("STRING", {"default": "{}", "multiline": True}),
            },
            "hidden": {"execution_list": "EXECUTION_LIST"},
        }

    RETURN_TYPES = ("IMAGE", "STRING", "STRING", "STRING", "STRING", "STRING", "STRING", "STRING", "STRING")
    RETURN_NAMES = ("image", _PORT_ALL, _PORT_QM, _PORT_CNT,
                    _PORT_CHR, _PORT_SRS, _PORT_ART, _PORT_GEN, _PORT_UNCLASSIFIED)
    OUTPUT_IS_LIST = (True, False, False, False, False, False, False, False, False)
    FUNCTION = "browse"
    CATEGORY = "Danbooru Anima"

    @classmethod
    def IS_CHANGED(cls, selection_data="{}", node_settings="{}", **kwargs):
        # Integrated Queue jobs have distinct history events even if selections
        # are unchanged. Fingerprint only potentially upstream browser nodes;
        # ComfyUI still decides whether to evaluate each lazy branch.
        from .modal_history import integrated_fingerprint
        fingerprint = integrated_fingerprint()
        fusion = (kwargs or {}).get("_tag_fusion", "") or ""
        blacklist = ""
        try:
            blacklist = (load_settings().get("blacklist_tags", "") or "").strip()
        except Exception:
            pass
        manual_revision = history.selection_revision(selection_data, fusion)
        return f"{selection_data}|{node_settings}|{fusion}|{blacklist}|{fingerprint}|{default_mappings_revision()}|{user_config.revision()}|{manual_revision}"

    @staticmethod
    def _filter_groups(groups, blacklist_set):
        """从所有分类组中移除黑名单标签"""
        def keep(tag):
            normalized = user_config.normalize_tag(tag)
            return (normalized not in blacklist_set
                    and not _CENSORSHIP_WORDS.intersection(normalized.split("_")))
        filtered = {k: list(dict.fromkeys(user_config.normalize_tag(t) for t in v if keep(t))) for k, v in groups.items()}
        if "all" in groups:
            before, after = len(groups["all"]), len(filtered["all"])
            print(f"[DanbooruAnima] tag integrity: source={before}, output={after}, excluded={before-after}", flush=True)
        return filtered

    prepare_history = staticmethod(history.prepare_prompt)
    record_history = staticmethod(history.record)

    @staticmethod
    def modal_history_for(node_id):
        from .modal_history import history_for
        return history_for(node_id)

    def _get_post_tags(self, post_id, blacklist_set, original_resolution=False, skip_image=False, post_hint=None, archived=None):
        """获取单张 post 的图片 tensor + 分类标签组"""
        post_id = _norm_pid(post_id)
        if archived is not None:
            image, groups = history.archived_result(post_id, archived, skip_image)
            return (self._placeholder_image() if skip_image else image), self._filter_groups(groups, blacklist_set)
        # A saved selection can contain stale or partial tags. Use it only
        # for its ID; independent image cache entries never provide tag data.
        local_meta = history.read(post_id)
        if local_meta:
            groups = history.merged_groups(local_meta)
            if skip_image:
                return self._placeholder_image(), self._filter_groups(groups, blacklist_set)
            try:
                chosen = history.choose_image(local_meta, original_resolution)
            except RuntimeError:
                local_meta = history.prepare(post_id)
                chosen = history.choose_image(local_meta, original_resolution)
                groups = history.merged_groups(local_meta)
            image, groups = history.archived_result(post_id, {"groups": groups, "path": chosen["path"]})
            return image, self._filter_groups(groups, blacklist_set)
        post = _get_post_cached(post_id)
        if not post:
            raise RuntimeError("Complete Danbooru post metadata unavailable")
        groups, _ = _classify_post_tags(post)
        groups = history.merged_groups({}, groups)
        groups = self._filter_groups(groups, blacklist_set)

        if skip_image:
            return self._placeholder_image(), groups

        # 需要图片 → 触发下载
        cached = _precache_browse(post_id, original_resolution=original_resolution)
        if cached:
            img = cached["image"] if cached["image"] is not None else self._placeholder_image()
        else:
            img = self._placeholder_image()
        return img, groups

    def browse(self, selection_data="{}", exclude_tags="", node_settings="{}", **kwargs):
        """浏览器的核心方法——支持单选(post_id)、多选(selections)、分序号融合(_tag_fusion)"""
        print("[DanbooruAnima] 画像・タグ出力を実行")
        blacklist_set = _get_blacklist_set()

        try:
            data = json.loads(selection_data) if selection_data else {}
        except json.JSONDecodeError:
            return (self._placeholder_image(), "", "", "", "", "", "", "", "")

        # IMAGE 端口没接线 → 跳过图片下载，仅输出 tag
        _skip_img = not data.get("image_connected", True)
        archive = data.get("_archive") or {}
        # Local CPU runs execute here. Modal jobs already carry a NAS-prepared
        # archive in the prompt; never record them a second time on the worker.
        if not archive and str(history.root()) == "/opt/ComfyUI/input/danbooru_history" and history.root().is_dir():
            import uuid
            local_inputs = {"selection_data": selection_data, "node_settings": node_settings,
                            "_tag_fusion": (kwargs or {}).get("_tag_fusion", "{}")}
            try:
                pids, _ = history.prepare_prompt({"local": {"class_type": "DanbooruBrowser", "inputs": local_inputs}})
                archive = json.loads(local_inputs["selection_data"]).get("_archive") or {}
                from .modal_history import defer_for_integrated
                if defer_for_integrated(kwargs.get("execution_list"), pids):
                    history.record(pids, "local:" + uuid.uuid4().hex)
            except Exception as exc:
                print(f"[Danbooru history] Local archive failed: {exc}")

        user_mappings = archive.get("_user_mappings")

        # 从 node_settings 解析 original_resolution
        try:
            ns = json.loads(node_settings) if node_settings else {}
        except json.JSONDecodeError:
            ns = {}
        _or = bool(ns.get("original_resolution", True))

        # ── 分序号融合模式 ──
        fusion_raw = (kwargs or {}).get("_tag_fusion", "") or ""
        fusion_data = {}
        if fusion_raw.strip():
            try:
                fusion_data = json.loads(fusion_raw)
            except json.JSONDecodeError:
                pass
        if fusion_data and isinstance(fusion_data, dict):
            # 每个 slot → 后置 ID 列表
            # 1号 = quality_meta + count + general(除 body_feature/accessories/clothes)
            # 2号 = character + series + body_feature + clothing + accessories
            # 3号 = artist
            result_groups = {k: [] for k in ("all", "quality_meta", "count", "character",
                                             "series", "artist", "general")}
            # 保存子分类的 general tag，最后按指定顺序合并
            _sub_buckets = {k: [] for k in ("body_features", "clothing", "pose",
                                            "expression", "background", "accessories", "other")}
            _uncategorized = []

            # 图片：优先 1 号 → 2 号 → 3 号
            img_out = None
            for fallback_key in ("1", "2", "3"):
                pids = fusion_data.get(fallback_key, [])
                if pids:
                    for pid in pids:
                        img, _ = self._get_post_tags(pid, blacklist_set, original_resolution=_or, skip_image=_skip_img, archived=archive.get(str(pid)))
                        if img is not None:
                            img_out = [img]
                            break
                    if img_out is not None:
                        break
            if img_out is None:
                img_out = [self._placeholder_image()]
            # ── 标签收集 ──
            for slot_key in ("1", "2", "3"):
                pids = fusion_data.get(slot_key, [])
                if not pids:
                    continue
                for pid in pids:
                    img, groups = self._get_post_tags(pid, blacklist_set, original_resolution=_or, skip_image=_skip_img, archived=archive.get(str(pid)))
                    if groups is None:
                        continue
                    general_tags = groups.get("general", [])
                    # The editor uses this same group selection. The all port
                    # still contains every filtered tag, irrespective of slot.
                    enabled = history.FUSION_CATEGORIES[slot_key]
                    for key in enabled:
                        if key in result_groups:
                            result_groups[key].extend(groups.get(key, []))
                    if slot_key in ("1", "2"):
                        sub, uncat = classify_general(general_tags, user_mappings)
                        for key in enabled:
                            if key in _sub_buckets:
                                _sub_buckets[key].extend(sub.get(key, []))
                        _uncategorized.extend(uncat)
                    result_groups["all"].extend(groups.get("all", []))
            # ── 通用端口输出：按顺序合并子分类 ──
            _order = ["body_features", "clothing", "pose", "expression", "background", "accessories", "other"]
            _general_out = []
            for bk in _order:
                _general_out.extend(_sub_buckets[bk])
            result_groups["general"] = _general_out
            # ── 合并、去重 ──
            out = {}
            for k in result_groups:
                out[k] = ", ".join(dict.fromkeys(result_groups[k]))
            out["unclassified"] = ", ".join(dict.fromkeys(_uncategorized))
            print(f"[DanbooruAnima] グループ別の融合出力: 1={len(fusion_data.get('1',[]))}枚 2={len(fusion_data.get('2',[]))}枚 3={len(fusion_data.get('3',[]))}枚")
            return (img_out, out["all"], out["quality_meta"], out["count"],
                    out["character"], out["series"], out["artist"], out["general"], out["unclassified"])

        # ── 多选分支 ──
        selections = data.get("selections") if isinstance(data, dict) else None
        if selections and len(selections) > 0:
            merge_cfg = data.get("merge", {})
            all_imgs = []
            # 按图片分组收集 tag：all_groups[k] = [ [img1_tags], [img2_tags], ... ]
            all_groups = {k: [] for k in ("quality_meta", "count", "character",
                                          "series", "artist", "general", "all")}
            for sel in selections:
                pid = sel.get("post_id")
                if not pid:
                    continue
                img, groups = self._get_post_tags(pid, blacklist_set, original_resolution=_or, skip_image=_skip_img, post_hint=sel, archived=archive.get(str(pid)))
                if groups is None:
                    continue
                all_imgs.append(img)
                for k in all_groups:
                    all_groups[k].append(groups.get(k, []))
            if not all_imgs:
                return (self._placeholder_image(), "", "", "", "", "", "", "", "")
            out = {}
            for k in ("all", "quality_meta", "count", "character", "series", "artist", "general"):
                img_tag_lists = all_groups[k]  # list of lists
                if merge_cfg.get(k, False):
                    # 合并去重：所有图的 tag 展平后去重
                    merged = sorted(set(t for img_tags in img_tag_lists for t in img_tags))
                    out[k] = ", ".join(merged)
                else:
                    # 不合并：每张图各自保留，用 "=== 图N ===" 显眼分隔
                    parts = []
                    for i, tags in enumerate(img_tag_lists):
                        tag_str = ", ".join(tags)
                        if i == 0:
                            parts.append(tag_str)
                        else:
                            parts.append(f"=== 图{i+1} ===\n{tag_str}")
                    out[k] = "\n".join(parts)
            # 日志：对比合并前后的 tag 总数
            flat_counts = {k: sum(len(t) for t in all_groups[k]) for k in all_groups}
            dedup_counts = {k: len(set(t for img in all_groups[k] for t in img)) for k in all_groups}
            print(f"[DanbooruAnima] 複数選択: 統合設定={merge_cfg}（絵師タグ {flat_counts['artist']}→{dedup_counts['artist']}）")
            return (all_imgs, out["all"], out["quality_meta"], out["count"],
                    out["character"], out["series"], out["artist"], out["general"], "")

        # ── 单选（原有逻辑） ──
        post_id = data.get("post_id") if isinstance(data, dict) else None
        if not post_id:
            return ([self._placeholder_image()], "", "", "", "", "", "", "", "")
        img, groups = self._get_post_tags(post_id, blacklist_set, original_resolution=_or, skip_image=_skip_img, post_hint=data, archived=archive.get(str(post_id)))
        if groups is None:
            return ([self._placeholder_image()], "", "", "", "", "", "", "", "")
        return ([img],
                ", ".join(groups["all"]), ", ".join(groups["quality_meta"]),
                ", ".join(groups["count"]), ", ".join(groups["character"]),
                ", ".join(groups["series"]), ", ".join(groups["artist"]), ", ".join(groups["general"]), "")

    def _fetch_image(self, post):
        """尝试从 CDN 下载图片（优先 sample → 预览缩略图 → 原图）"""
        cdn = post.get("large_file_url") or post.get("preview_file_url") or post.get("file_url") or ""
        if cdn:
            try:
                print(f"[DanbooruAnima] 画像をダウンロード中: {cdn[:60]}...")
                resp = _CDN_SESSION.get(cdn, timeout=5)
                if resp.status_code == 200:
                    img = Image.open(BytesIO(resp.content)).convert("RGB")
                    return torch.from_numpy(np.array(img).astype(np.float32) / 255.0)[None,]
            except Exception:
                pass  # 快速失败

        print("[DanbooruAnima] 画像の取得に失敗したため代替画像を使用")
        return self._placeholder_image()

    def _placeholder_image(self):
        """返回 1x1 灰色占位图，避免下游节点崩溃"""
        img = Image.new("RGB", (1, 1), (128, 128, 128))
        img_np = np.array(img).astype(np.float32) / 255.0
        return torch.from_numpy(img_np)[None,]


@PromptServer.instance.routes.post("/danbooru_anima/export_userdata")
async def export_userdata(request):
    """导出用户自定义数据为 ZIP"""
    import zipfile, io, json, base64, os, re
    try:
        data = await request.json()
        manifest = data.get("manifest", {})
        thumbs = data.get("thumbs", {})  # {tag: base64_data_url}

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
            # 写入 manifest.json
            zf.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
            # 写入缩略图
            for tag, b64 in thumbs.items():
                if not b64:
                    continue
                try:
                    if ',' in b64:
                        b64 = b64.split(',', 1)[1]
                    img_bytes = base64.b64decode(b64)
                    safe = re.sub(r'[^a-z0-9_]', '_', tag.lower())
                    zf.writestr(f'thumbs/{safe}.jpg', img_bytes)
                except:
                    pass

        buf.seek(0)
        return web.Response(
            body=buf.getvalue(),
            headers={
                'Content-Type': 'application/zip',
                'Content-Disposition': 'attachment; filename="anima_userdata.zip"'
            }
        )
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)})


async def import_userdata(request):
    """导入用户数据 ZIP，返回 manifest"""
    import zipfile, io, json, os, re
    try:
        reader = await request.multipart()
        field = await reader.next()
        zip_data = await field.read()

        buf = io.BytesIO(zip_data)
        manifest = {}
        saved_thumbs = 0
        plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        thumbs_dir = os.path.join(plugin_dir, "web", "thumbs")
        os.makedirs(thumbs_dir, exist_ok=True)

        with zipfile.ZipFile(buf, 'r') as zf:
            for name in zf.namelist():
                if name == 'manifest.json':
                    manifest = json.loads(zf.read(name).decode('utf-8'))
                elif name.startswith('thumbs/') and name.endswith('.jpg'):
                    fname = os.path.basename(name)
                    fpath = os.path.join(thumbs_dir, fname)
                    with open(fpath, 'wb') as f:
                        f.write(zf.read(name))
                    saved_thumbs += 1

        return web.json_response({
            "success": True,
            "manifest": manifest,
            "saved_thumbs": saved_thumbs
        })
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)})


@PromptServer.instance.routes.get("/danbooru_anima/thumb_list")
async def thumb_list(request):
    """返回 web/thumbs/ 下所有预制缩略图文件名（不含扩展名）"""
    import os
    try:
        plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        thumbs_dir = os.path.join(plugin_dir, "web", "thumbs")
        names = set()
        if os.path.isdir(thumbs_dir):
            for fn in os.listdir(thumbs_dir):
                if fn.lower().endswith((".jpg", ".jpeg", ".png")):
                    names.add(fn.rsplit(".", 1)[0].lower())
        return web.json_response({"success": True, "thumbs": sorted(names)})
    except Exception:
        return web.json_response({"success": False, "thumbs": []})

@PromptServer.instance.routes.get("/danbooru_anima/thumb/{fname}")
async def serve_thumb(request):
    """直接返回 web/thumbs/ 下的缩略图文件"""
    import os
    try:
        fname = request.match_info.get("fname", "")
        # 防目录穿越
        if ".." in fname or "/" in fname or "\\" in fname:
            raise ValueError("非法文件名")
        plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        from .security_policy import raster_response
        return raster_response(os.path.join(plugin_dir, "web", "thumbs"), fname)
    except Exception:
        return web.Response(status=404)

@PromptServer.instance.routes.post("/danbooru_anima/save_userdata")
async def save_userdata(request):
    """持久化用户数据到插件文件夹（merge 合并写入，不覆盖其他模块的数据）"""
    import os, json
    try:
        data = await request.json()
        plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        fpath = os.path.join(plugin_dir, "user_data.json")
        merged = {}
        if os.path.isfile(fpath):
            try:
                with open(fpath, 'r', encoding='utf-8') as f:
                    old = json.load(f)
                if isinstance(old, dict):
                    merged = old
            except Exception:
                pass
        merged.update(data)
        with open(fpath, 'w', encoding='utf-8') as f:
            json.dump(merged, f, ensure_ascii=False)
        return web.json_response({"success": True})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)})


@PromptServer.instance.routes.get("/danbooru_anima/load_userdata")
async def load_userdata(request):
    """加载持久化的用户数据"""
    import os, json
    try:
        plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        fpath = os.path.join(plugin_dir, "user_data.json")
        if os.path.isfile(fpath):
            with open(fpath, 'r', encoding='utf-8') as f:
                return web.json_response({"success": True, "data": json.load(f)})
        return web.json_response({"success": True, "data": {}})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)})


@PromptServer.instance.routes.post("/danbooru_anima/save_thumb")
async def save_thumb(request):
    """保存裁剪后的缩略图到 web/thumbs/"""
    import base64, os, re
    try:
        data = await request.json()
        tag = data.get("tag", "").strip()
        img_b64 = data.get("image", "")  # base64 data URL or raw base64
        if not tag or not img_b64:
            return web.json_response({"success": False, "error": "缺少 tag 或 image"})
        # 解码 base64
        if "," in img_b64:
            img_b64 = img_b64.split(",", 1)[1]
        img_bytes = base64.b64decode(img_b64)
        # 保存到 web/thumbs/
        plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        thumbs_dir = os.path.join(plugin_dir, "web", "thumbs")
        os.makedirs(thumbs_dir, exist_ok=True)
        safe_name = re.sub(r'[^a-z0-9_]', '_', tag.lower().replace(" ", "_"))
        fname = f"{safe_name}.jpg"
        from .security_policy import image_path, raster_type
        raster_type(img_bytes)
        fpath = image_path(thumbs_dir, fname)
        with fpath.open("wb") as f:
            f.write(img_bytes)
        local_url = f"/danbooru_anima/thumb/{fname}"
        return web.json_response({"success": True, "url": local_url})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)})


NODE_CLASS_MAPPINGS = {
    "DanbooruBrowser": DanbooruBrowser,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "DanbooruBrowser": "D站浏览器 (Danbooru Browser)",
}

try:
    from . import fav_thumbs  # noqa: F401
except Exception:
    try:
        import fav_thumbs  # noqa: F401
    except Exception:
        pass
