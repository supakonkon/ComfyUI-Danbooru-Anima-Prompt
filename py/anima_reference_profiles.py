"""Reference routing for Anima workflows; file transport stays with standard LoadImage."""
import json
import re

CHARS = ("Wild", "Chara 1", "Chara 2", "Chara 3", "Chara 4", "Chara 5")
STYLES = ("指定なし", "Danbooru Direct", "絵師1", "絵師2", "絵師3", "絵師4", "絵師5")


def main_count(prompt):
    # Explicit count tags take precedence over generic crowd descriptions.
    # SnapRef routes at most two reference subjects, not every person in frame.
    text = str(prompt or "").lower().replace("_", " ")
    counts = {"girl": 0, "boy": 0, "other": 0}
    for n, kind in re.findall(r"(?<!\w)(\d+)\s*(girls?|boys?|others?)(?!\w)", text):
        kind = kind.rstrip("s")
        counts[kind] = max(counts[kind], int(n))
    multiple = set(re.findall(r"\bmultiple\s+(girls|boys|others)\b", text))
    if counts["girl"]:
        return min(2, counts["girl"])
    if "girls" in multiple:
        return 2
    n = counts["boy"] + counts["other"]
    if n:
        return min(2, n)
    return 2 if multiple else 1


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

# Fixed preset combos and explicit, lazy LoadImage inputs. No filename overrides.
class AnimaCharaChoice:
    CATEGORY = "Danbooru Anima"
    FUNCTION = "select"
    RETURN_TYPES = ("STRING", "INT")
    RETURN_NAMES = ("STRING", "INDEX")

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"choice": (list(CHARS), {"default": CHARS[0]})}}

    def select(self, choice):
        return choice, CHARS.index(choice)


class AnimaStyleChoice(AnimaCharaChoice):
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"choice": (list(STYLES), {"default": STYLES[0]})}}

    def select(self, choice):
        return choice, STYLES.index(choice)


def char_slot(choice, ref, second_subject=False):
    i = CHARS.index(choice)
    if i == 0:
        return "b1" if second_subject else ("a1" if ref == 1 else "a2")
    return f"chara{i}_{ref}"


class AnimaWiredCharaSnapRefs:
    CATEGORY = "Danbooru Anima"
    FUNCTION = "route"
    RETURN_TYPES = AnimaCharaSnapRefs.RETURN_TYPES
    RETURN_NAMES = AnimaCharaSnapRefs.RETURN_NAMES

    @classmethod
    def INPUT_TYPES(cls):
        spec = AnimaCharaSnapRefs.INPUT_TYPES()
        spec["optional"].update({
            f"chara{i}_{j}": ("IMAGE", {"lazy": True})
            for i in range(1, 6) for j in (1, 2)
        })
        return spec

    def _selection(self, prompt, chara_a, chara_b, profiles_json):
        n = main_count(prompt)
        a = profile(profiles_json, chara_a, CHARS)
        b = profile(profiles_json, chara_b, CHARS) if n == 2 else None
        first = char_slot(chara_a, 1)
        second = char_slot(chara_b, 1, True) if n == 2 else char_slot(chara_a, 2)
        return n, a, b, first, second

    def check_lazy_status(self, prompt, chara_a, chara_b, profiles_json, include_outfit, **images):
        _, _, _, first, second = self._selection(prompt, chara_a, chara_b, profiles_json)
        return list(dict.fromkeys(k for k in (first, second) if images.get(k) is None))

    def route(self, prompt, chara_a, chara_b, profiles_json, include_outfit=True, **images):
        n, a, b, first, second = self._selection(prompt, chara_a, chara_b, profiles_json)
        chars = [a, b] if b is not None else [a]
        identity = append_tags("", *(p["character_prompt"] for p in chars))
        outfit = append_tags("", *(p["outfit_prompt"] for p in chars)) if include_outfit else ""
        return (require_image(images.get(first), first), require_image(images.get(second), second),
                n == 2, append_tags(prompt, identity, outfit), identity, outfit)


class AnimaWiredStyleSnapRefs:
    CATEGORY = "Danbooru Anima"
    FUNCTION = "route"
    INPUT_IS_LIST = True
    RETURN_TYPES = AnimaStyleSnapRefs.RETURN_TYPES
    RETURN_NAMES = AnimaStyleSnapRefs.RETURN_NAMES

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "choice": ("STRING", {"forceInput": True}),
            "style_strength": ("FLOAT", {"default": 1.0, "min": 0.0, "max": 2.0, "step": 0.05}),
            "use_style2": ("BOOLEAN", {"default": False, "label_on": "Style2 ON", "label_off": "Style2 OFF"}),
        }, "optional": {
            "danbooru": ("IMAGE", {"lazy": True}),
            **{f"artist{i}_{j}": ("IMAGE", {"lazy": True}) for i in range(1, 6) for j in (1, 2)}
        }}

    def _selection(self, choice, style_strength, use_style2):
        name = single(choice, "Style choice")
        i = STYLES.index(name)
        strength = float(single(style_strength, "Style strength"))
        if i == 0 or strength <= 0:
            return [], 0.0
        if i == 1:
            return ["danbooru"], strength
        k = i - 1
        keys = [f"artist{k}_1"]
        if single(use_style2, "Style2"):
            keys.append(f"artist{k}_2")
        return keys, strength

    def check_lazy_status(self, choice, style_strength, use_style2, **images):
        keys, _ = self._selection(choice, style_strength, use_style2)
        return [k for k in keys if missing(images.get(k))]

    def route(self, choice, style_strength, use_style2, **images):
        keys, strength = self._selection(choice, style_strength, use_style2)
        refs = [require_image(single(images.get(k), k), k) for k in keys]
        return (refs[0] if refs else None, refs[1] if len(refs) > 1 else None, strength)


NODE_CLASS_MAPPINGS.update({
    "AnimaCharaChoice": AnimaCharaChoice,
    "AnimaStyleChoice": AnimaStyleChoice,
    "AnimaWiredCharaSnapRefs": AnimaWiredCharaSnapRefs,
    "AnimaWiredStyleSnapRefs": AnimaWiredStyleSnapRefs,
})
NODE_DISPLAY_NAME_MAPPINGS.update({
    "AnimaCharaChoice": "Chara Preset Combo",
    "AnimaStyleChoice": "Style Preset Combo",
    "AnimaWiredCharaSnapRefs": "Chara SnapRefs (Wired)",
    "AnimaWiredStyleSnapRefs": "Style SnapRefs (Wired)",
})

# A preset is a typed pair, not two unrelated sockets on the final router.
# Declare every supported socket to ComfyUI so prompt validation and lazy
# dependency resolution still apply to presets added by the front end.
# The UI starts with the original five; only explicitly added slots are shown.
PRESET_CAPACITY = 64
class AnimaCharaPreset:
    CATEGORY = "Danbooru Anima"
    FUNCTION = "pack"
    RETURN_TYPES = ("ANIMA_CHARA_REF",)
    RETURN_NAMES = ("Chara",)

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "reference1": ("IMAGE",),
            "character_prompt": ("STRING", {"default": "", "multiline": True}),
            "outfit_prompt": ("STRING", {"default": "", "multiline": True}),
        }, "optional": {"reference2": ("IMAGE",)}}

    def pack(self, reference1, character_prompt="", outfit_prompt="", reference2=None):
        return ((require_image(reference1, "Reference 1"),
                 require_image(reference2, "Reference 2") if reference2 is not None else None,
                 character_prompt, outfit_prompt),)


class AnimaStylePreset:
    CATEGORY = "Danbooru Anima"
    FUNCTION = "pack"
    RETURN_TYPES = ("ANIMA_STYLE_REF",)
    RETURN_NAMES = ("Style",)

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"reference1": ("IMAGE",)}, "optional": {"reference2": ("IMAGE",)}}

    def pack(self, reference1, reference2=None):
        return ((require_image(reference1, "Style 1"),
                 require_image(reference2, "Style 2") if reference2 is not None else None),)


class AnimaCharaPresetSwitch:
    CATEGORY = "Danbooru Anima"
    FUNCTION = "select"
    RETURN_TYPES = ("ANIMA_CHARA_REF",)
    RETURN_NAMES = ("Selected Chara",)
    KEYS = ("Wild",) + tuple(f"Chara{i}" for i in range(1, PRESET_CAPACITY + 1))
    CHOICES = ("Wild",) + tuple(f"Chara {i}" for i in range(1, PRESET_CAPACITY + 1))

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"choice": (list(cls.CHOICES), {"default": cls.CHOICES[0]})},
                "optional": {k: ("ANIMA_CHARA_REF", {"lazy": True}) for k in cls.KEYS}}

    def check_lazy_status(self, choice, **presets):
        key = self.KEYS[self.CHOICES.index(choice)]
        return [key] if presets.get(key) is None else []

    def select(self, choice, **presets):
        key = self.KEYS[self.CHOICES.index(choice)]
        pair = presets.get(key)
        if pair is None:
            raise ValueError("Missing Chara preset: " + choice)
        return (pair,)


class AnimaCharaPairRouter:
    CATEGORY = "Danbooru Anima"
    FUNCTION = "route"
    RETURN_TYPES = AnimaCharaSnapRefs.RETURN_TYPES
    RETURN_NAMES = AnimaCharaSnapRefs.RETURN_NAMES

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"prompt": ("STRING", {"forceInput": True}),
                             "include_outfit": ("BOOLEAN", {"default": True})},
                "optional": {"A": ("ANIMA_CHARA_REF", {"lazy": True}),
                             "B": ("ANIMA_CHARA_REF", {"lazy": True})}}

    def check_lazy_status(self, prompt, include_outfit, A=None, B=None):
        return (["A"] if A is None else []) + (["B"] if main_count(prompt) == 2 and B is None else [])

    def route(self, prompt, include_outfit=True, A=None, B=None):
        n = main_count(prompt)
        if A is None or (n == 2 and B is None):
            raise ValueError("Required character preset is missing")
        used = (A, B) if n == 2 else (A,)
        identity = append_tags("", *(p[2] for p in used))
        outfit = append_tags("", *(p[3] for p in used)) if include_outfit else ""
        return (require_image(A[0], "Character A"),
                require_image(B[0] if n == 2 else A[1], "Character B / reference 2"),
                n == 2, append_tags(prompt, identity, outfit), identity, outfit)


class AnimaStylePresetSwitch:
    CATEGORY = "Danbooru Anima"
    FUNCTION = "route"
    INPUT_IS_LIST = True
    RETURN_TYPES = AnimaStyleSnapRefs.RETURN_TYPES
    RETURN_NAMES = AnimaStyleSnapRefs.RETURN_NAMES
    KEYS = tuple(f"Artist{i}" for i in range(1, PRESET_CAPACITY + 1))
    CHOICES = STYLES[:2] + tuple(f"絵師{i}" for i in range(1, PRESET_CAPACITY + 1))

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "choice": (list(cls.CHOICES), {"default": cls.CHOICES[0]}),
            "style_strength": ("FLOAT", {"default": 1.0, "min": 0.0, "max": 2.0, "step": 0.05}),
            "use_style2": ("BOOLEAN", {"default": False, "label_on": "Style2 ON", "label_off": "Style2 OFF"}),
        }, "optional": {"Danbooru": ("IMAGE", {"lazy": True}),
                         **{k: ("ANIMA_STYLE_REF", {"lazy": True}) for k in cls.KEYS}}}

    def _selection(self, choice, style_strength):
        index = self.CHOICES.index(single(choice, "Style choice"))
        strength = float(single(style_strength, "Style strength"))
        if index == 0 or strength <= 0:
            return None, 0.0
        return ("Danbooru" if index == 1 else self.KEYS[index - 2]), strength

    def check_lazy_status(self, choice, style_strength, use_style2, **presets):
        key, _ = self._selection(choice, style_strength)
        return [key] if key and missing(presets.get(key)) else []

    def route(self, choice, style_strength, use_style2, **presets):
        key, strength = self._selection(choice, style_strength)
        if key is None:
            return None, None, 0.0
        ref = single(presets.get(key), key)
        if key == "Danbooru":
            return require_image(ref, key), None, strength
        return (require_image(ref[0], key),
                require_image(ref[1], key + " Style2") if single(use_style2, "Style2") else None,
                strength)


for _cls, _title in (
    (AnimaCharaPreset, "Chara Reference Set"),
    (AnimaStylePreset, "Style Reference Set"),
    (AnimaCharaPresetSwitch, "Chara Preset Switch"),
    (AnimaCharaPairRouter, "Chara SnapRefs"),
    (AnimaStylePresetSwitch, "Style Preset Switch"),
):
    NODE_CLASS_MAPPINGS[_cls.__name__] = _cls
    NODE_DISPLAY_NAME_MAPPINGS[_cls.__name__] = _title
