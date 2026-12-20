"""Reference routing for Anima workflows; file transport stays with standard LoadImage."""
import json
import re

CHARS = ("Wild", "Chara 1", "Chara 2", "Chara 3", "Chara 4", "Chara 5")
STYLES = ("指定なし", "Danbooru Direct", "絵師1", "絵師2", "絵師3", "絵師4", "絵師5")


def main_count(prompt):
    # A/B routing is opt-in via the explicit 2girls count tag only.
    # Other counts and generic crowd tags use both references of Chara A.
    text = str(prompt or "").lower()
    return 2 if re.search(r"(?<![\w-])2(?:[ _]*)girls(?![\w-])", text) else 1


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

# Enumerate only the initial sockets in object_info; accept additional typed
# sockets by name via ComfyUI's documented V1 dynamic optional input mechanism.
# No preallocated bank, no finite combo table.
class PresetInputs(dict):
    def __init__(self, initial, prefix, socket_type):
        super().__init__(initial)
        self.pattern = re.compile(re.escape(prefix) + r"[1-9][0-9]*")
        self.socket_type = socket_type

    def __contains__(self, key):
        return super().__contains__(key) or (
            isinstance(key, str) and self.pattern.fullmatch(key) is not None)

    def __getitem__(self, key):
        if super().__contains__(key):
            return super().__getitem__(key)
        if key in self:
            return (self.socket_type, {"lazy": True})
        raise KeyError(key)

    def get(self, key, default=None):
        return self[key] if key in self else default


def preset_key(choice, label_prefix, socket_prefix):
    if isinstance(choice, str):
        match = re.fullmatch(re.escape(label_prefix) + r"([1-9][0-9]*)", choice)
        if match:
            return socket_prefix + match.group(1)
    raise ValueError("Unknown reference preset: " + str(choice))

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
    # Only the special input and one unconnected preset on a new node.
    # Previously saved CharaN inputs are accepted dynamically by PresetInputs.
    KEYS = ("Wild", "Chara1")
    CHOICES = CHARS[:2]

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"choice": (list(cls.CHOICES), {"default": cls.CHOICES[0]})},
                "optional": PresetInputs({k: ("ANIMA_CHARA_REF", {"lazy": True}) for k in cls.KEYS},
                                         "Chara", "ANIMA_CHARA_REF")}

    @staticmethod
    def _key(choice):
        return "Wild" if choice == "Wild" else preset_key(choice, "Chara ", "Chara")

    @classmethod
    def VALIDATE_INPUTS(cls, choice):
        if choice is None:  # linked widget value is validated at execution
            return True
        try:
            cls._key(choice)
            return True
        except ValueError as exc:
            return str(exc)

    def check_lazy_status(self, choice, **presets):
        key = self._key(choice)
        return [key] if presets.get(key) is None else []

    def select(self, choice, **presets):
        key = self._key(choice)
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


def style_choices(value):
    """Scalar = legacy single choice; JSON list = explicit ordered cycling."""
    if isinstance(value, str) and value.startswith("["):
        try:
            choices = json.loads(value)
        except ValueError as exc:
            raise ValueError("Invalid Style choice list") from exc
        if not isinstance(choices, list) or not 1 <= len(choices) <= 256:
            raise ValueError("Select 1–256 Style presets")
        if any(not isinstance(name, str) or name == STYLES[0] for name in choices):
            raise ValueError("指定なし is a single choice, not a cycling reference")
        if len(set(choices)) != len(choices):
            raise ValueError("Duplicate Style choice")
        return True, choices
    return False, [value]


class AnimaStylePresetSwitch:
    CATEGORY = "Danbooru Anima"
    FUNCTION = "route"
    INPUT_IS_LIST = True
    RETURN_TYPES = (*AnimaStyleSnapRefs.RETURN_TYPES, "ANIMA_STYLE_PLAN")
    RETURN_NAMES = (*AnimaStyleSnapRefs.RETURN_NAMES, "Style Plan")
    KEYS = ("Artist1",)
    CHOICES = STYLES[:3]

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "choice": (list(cls.CHOICES), {"default": cls.CHOICES[0]}),
            "style_strength": ("FLOAT", {"default": 1.0, "min": 0.0, "max": 2.0, "step": 0.05}),
            "use_style2": ("BOOLEAN", {"default": False, "label_on": "Style2 ON", "label_off": "Style2 OFF"}),
        }, "optional": PresetInputs({"Danbooru": ("IMAGE", {"lazy": True}),
                                     **{k: ("ANIMA_STYLE_REF", {"lazy": True}) for k in cls.KEYS}},
                                    "Artist", "ANIMA_STYLE_REF")}

    @staticmethod
    def _key(choice):
        if choice == STYLES[0]:
            return None
        if choice == STYLES[1]:
            return "Danbooru"
        return preset_key(choice, "絵師", "Artist")

    @classmethod
    def VALIDATE_INPUTS(cls, choice):
        try:
            value = single(choice, "Style choice")
            if value is not None:
                _, choices = style_choices(value)
                for name in choices:
                    cls._key(name)
            return True
        except ValueError as exc:
            return str(exc)

    def _selection(self, choice, style_strength):
        cycle, names = style_choices(single(choice, "Style choice"))
        keys = [self._key(name) for name in names]
        strength = float(single(style_strength, "Style strength"))
        if strength <= 0 or keys == [None]:
            return cycle, [], 0.0
        return cycle, keys, strength

    def check_lazy_status(self, choice, style_strength, use_style2, **presets):
        _, keys, _ = self._selection(choice, style_strength)
        return [key for key in keys if missing(presets.get(key))]

    def route(self, choice, style_strength, use_style2, **presets):
        cycle, keys, strength = self._selection(choice, style_strength)
        second_on = single(use_style2, "Style2")
        groups = []
        for key in keys:
            ref = single(presets.get(key), key)
            if key == "Danbooru":
                first, second = require_image(ref, key), None
            else:
                first = require_image(ref[0], key)
                # A cycling list may mix one- and two-reference presets.
                second = (require_image(ref[1], key + " Style2")
                          if second_on and (ref[1] is not None or not cycle) else None)
            groups.append((key, (first, second)))
        plan = {"cycle": cycle, "strength": strength, "groups": groups}
        if cycle and groups:
            # Multi-style is a Modal-only operation. Never silently apply just
            # the first Style to legacy IMAGE outputs in a normal local graph.
            from comfy_execution.graph import ExecutionBlocker
            blocked = ExecutionBlocker("Connect Style Plan to Modal Generate for multiple Style choices")
            return blocked, blocked, strength, plan
        first, second = groups[0][1] if groups else (None, None)
        return first, second, strength, plan


for _cls, _title in (
    (AnimaCharaPreset, "Chara Reference Set"),
    (AnimaStylePreset, "Style Reference Set"),
    (AnimaCharaPresetSwitch, "Chara Preset Switch"),
    (AnimaCharaPairRouter, "Chara SnapRefs"),
    (AnimaStylePresetSwitch, "Style Preset Switch"),
):
    NODE_CLASS_MAPPINGS[_cls.__name__] = _cls
    NODE_DISPLAY_NAME_MAPPINGS[_cls.__name__] = _title
