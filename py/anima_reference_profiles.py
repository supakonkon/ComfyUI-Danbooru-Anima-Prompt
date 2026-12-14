"""Reference routing for Anima workflows; file transport stays with standard LoadImage."""
import json
import re

CHARS = ("Wild", "Chara 1", "Chara 2", "Chara 3", "Chara 4", "Chara 5")
STYLES = ("指定なし", "Danbooru Direct", "絵師1", "絵師2", "絵師3", "絵師4", "絵師5")


def main_count(prompt):
    text = str(prompt or "").lower().replace("_", " ")
    if re.search(r"\bmultiple\s+(?:girls|boys|others)\b", text):
        raise ValueError("SnapRef reference routing supports one or two main characters.")
    counts = {"girl": 0, "boy": 0, "other": 0}
    for n, kind in re.findall(r"(?<!\w)(\d+)\s*(girls?|boys?|others?)(?!\w)", text):
        kind = kind.rstrip("s")
        counts[kind] = max(counts[kind], int(n))
    # The user's female-focus workflow treats incidental boys as non-reference subjects.
    n = counts["girl"] or (counts["boy"] + counts["other"]) or 1
    if n not in (1, 2):
        raise ValueError("SnapRef reference routing supports one or two main characters.")
    return n


def profile(raw, choice, allowed):
    if choice not in allowed:
        raise ValueError(f"Unknown reference profile: {choice}")
    try:
        data = json.loads(raw or "{}")
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid reference profile JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("Reference profiles must be an object")
    p = data.get(choice, {})
    if not isinstance(p, dict):
        raise ValueError(f"Invalid reference profile: {choice}")
    fields = ("image1", "image2", "character_prompt", "outfit_prompt")
    for key in fields:
        if not isinstance(p.get(key, ""), str):
            raise ValueError(f"{choice}: {key} must be a string")
    return {key: p.get(key, "").strip() for key in fields}


def require_file(p, choice, field):
    if not p[field]:
        raise ValueError(f"{choice}: configure {field} before running")


def require_image(image, label):
    if image is None or not hasattr(image, "shape") or len(image.shape) != 4:
        raise ValueError(f"{label}: no reference image")
    if image.shape[0] != 1 or min(image.shape[1:3]) <= 1:
        raise ValueError(f"{label}: expected one valid still image, not a batch or placeholder")
    return image


def append_tags(base, *extra):
    old = str(base or "")
    seen = {x.strip().lower().replace("_", " ") for x in old.split(",")}
    added = []
    for group in extra:
        for tag in str(group or "").split(","):
            tag = tag.strip()
            key = tag.lower().replace("_", " ")
            if tag and key not in seen:
                seen.add(key)
                added.append(tag)
    return ", ".join(x for x in (old.rstrip(" ,"), ", ".join(added)) if x) if added else old


class AnimaCharaSnapRefs:
    CATEGORY = "Danbooru Anima"
    FUNCTION = "route"
    RETURN_TYPES = ("IMAGE", "IMAGE", "BOOLEAN", "STRING", "STRING", "STRING")
    RETURN_NAMES = ("Character", "Character_2", "two_characters", "prompt", "character_prompt", "outfit_prompt")

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "prompt": ("STRING", {"forceInput": True}),
            "chara_a": ("STRING", {"forceInput": True}),
            "chara_b": ("STRING", {"forceInput": True}),
            "profiles_json": ("STRING", {"default": "{}", "multiline": True}),
            "include_outfit": ("BOOLEAN", {"default": True}),
        }, "optional": {
            "a1": ("IMAGE", {"lazy": True}),
            "a2": ("IMAGE", {"lazy": True}),
            "b1": ("IMAGE", {"lazy": True}),
        }}

    def _select(self, prompt, chara_a, chara_b, profiles_json):
        n = main_count(prompt)
        a = profile(profiles_json, chara_a, CHARS)
        b = profile(profiles_json, chara_b, CHARS) if n == 2 else None
        if chara_a != "Wild":
            require_file(a, chara_a, "image1")
            if n == 1:
                require_file(a, chara_a, "image2")
        if n == 2 and chara_b != "Wild":
            require_file(b, chara_b, "image1")
        return n, a, b

    def check_lazy_status(self, prompt, chara_a, chara_b, profiles_json, include_outfit, a1=None, a2=None, b1=None):
        n, _, _ = self._select(prompt, chara_a, chara_b, profiles_json)
        return [key for key, image in (("a1", a1), ("b1", b1)) if image is None] if n == 2 else [
            key for key, image in (("a1", a1), ("a2", a2)) if image is None]

    def route(self, prompt, chara_a, chara_b, profiles_json, include_outfit=True, a1=None, a2=None, b1=None):
        n, a, b = self._select(prompt, chara_a, chara_b, profiles_json)
        chars = [a, b] if b is not None else [a]
        identity = append_tags("", *(p["character_prompt"] for p in chars))
        outfit = append_tags("", *(p["outfit_prompt"] for p in chars)) if include_outfit else ""
        return (require_image(a1, "Character A"), require_image(b1 if n == 2 else a2, "Character B" if n == 2 else "Character A reference 2"),
                n == 2, append_tags(prompt, identity, outfit), identity, outfit)


def single(values, label):
    if not isinstance(values, (tuple, list)) or len(values) != 1:
        raise ValueError(f"{label}: expected one value")
    return values[0]


def missing(values):
    return values is None or len(values) == 0 or all(v is None for v in values)


class AnimaStyleSnapRefs:
    CATEGORY = "Danbooru Anima"
    FUNCTION = "route"
    INPUT_IS_LIST = True
    RETURN_TYPES = ("IMAGE", "IMAGE", "FLOAT")
    RETURN_NAMES = ("Style1", "Style2", "style_strength")

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "choice": ("STRING", {"forceInput": True}),
            "profiles_json": ("STRING", {"default": "{}", "multiline": True}),
            "style_strength": ("FLOAT", {"default": 1.0, "min": 0.0, "max": 2.0, "step": 0.05}),
        }, "optional": {
            "danbooru": ("IMAGE", {"lazy": True}),
            "s1": ("IMAGE", {"lazy": True}),
            "s2": ("IMAGE", {"lazy": True}),
        }}

    def _select(self, choice, profiles_json, style_strength):
        name = single(choice, "Style choice")
        p = profile(single(profiles_json, "Style profiles"), name, STYLES)
        strength = float(single(style_strength, "Style strength"))
        if name not in STYLES[:2] and strength > 0:
            require_file(p, name, "image1")
        return name, p, strength

    def check_lazy_status(self, choice, profiles_json, style_strength, danbooru=None, s1=None, s2=None):
        name, p, strength = self._select(choice, profiles_json, style_strength)
        if name == STYLES[0] or strength <= 0:
            return []
        if name == STYLES[1]:
            return ["danbooru"] if missing(danbooru) else []
        return (["s1"] if missing(s1) else []) + (["s2"] if p["image2"] and missing(s2) else [])

    def route(self, choice, profiles_json, style_strength, danbooru=None, s1=None, s2=None):
        name, p, strength = self._select(choice, profiles_json, style_strength)
        if name == STYLES[0] or strength <= 0:
            return (None, None, 0.0)
        if name == STYLES[1]:
            return (require_image(single(danbooru, "Danbooru Direct"), "Danbooru Direct"), None, strength)
        first = require_image(single(s1, "Style1"), "Style1")
        second = require_image(single(s2, "Style2"), "Style2") if p["image2"] else None
        return (first, second, strength)


NODE_CLASS_MAPPINGS = {"AnimaCharaSnapRefs": AnimaCharaSnapRefs, "AnimaStyleSnapRefs": AnimaStyleSnapRefs}
NODE_DISPLAY_NAME_MAPPINGS = {"AnimaCharaSnapRefs": "Chara SnapRefs", "AnimaStyleSnapRefs": "Style SnapRefs"}
