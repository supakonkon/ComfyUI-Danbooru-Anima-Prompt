import { app } from "../../../scripts/app.js";
import { api } from "../../../scripts/api.js";

// A marked standard LoadImage serializes a selected profile's literal filename.
// This uses ComfyUI's per-widget prompt serialization hook; no graphToPrompt,
// global LoadImage behavior, or Modal Bridge code is replaced.
const CHARS = ["Wild", "Chara 1", "Chara 2", "Chara 3", "Chara 4", "Chara 5"];
const STYLES = ["指定なし", "Danbooru Direct", "絵師1", "絵師2", "絵師3", "絵師4", "絵師5"];
const CARRIER = "anima_reference_carrier";
const widget = (node, name) => node?.widgets?.find(w => w.name === name);
const fail = message => { throw new Error("Anima references: " + message); };

function selected(controller, name, allowed) {
    const slot = controller.inputs?.findIndex(p => p.name === name);
    const src = slot >= 0 && controller.getInputNode?.(slot);
    if (!src || src.type !== "CustomCombo") fail("Connect a native Custom Combo to " + name);
    const value = widget(src, "choice")?.value;
    if (!allowed.includes(value)) fail("Unknown choice: " + value);
    return value;
}
function profiles(controller) {
    const value = JSON.parse(widget(controller, "profiles_json")?.value || "{}");
    if (!value || typeof value !== "object" || Array.isArray(value)) fail("Invalid profile data");
    return value;
}
function ref(controller, name, field) {
    const value = profiles(controller)[name]?.[field];
    if (value == null) return "";
    if (typeof value !== "string") fail(name + ": invalid " + field);
    return value.trim();
}
function filename(value, label) {
    if (typeof value !== "string" || !value.trim()) fail(label + ": select a file");
    // LoadImage and the existing Modal input root validation remain authoritative.
    return value;
}
function controllerFor(node, binding) {
    const ctrl = node.graph?.getNodeById(binding.controller);
    const isStyle = ["s1", "s2"].includes(binding.role);
    if (!ctrl || ctrl.type !== (isStyle ? "AnimaStyleSnapRefs" : "AnimaCharaSnapRefs")) fail("Carrier controller missing");
    const slot = ctrl.inputs?.findIndex(p => p.name === binding.role);
    if (slot < 0 || ctrl.getInputNode?.(slot)?.id !== node.id) fail("Carrier connection changed: " + binding.role);
    return ctrl;
}
// Preflight only facts already available in the active source widgets.
// The backend's final prompt remains authoritative for routing.
function inputNode(node, name) {
    const slot = node?.inputs?.findIndex(p => p.name === name);
    return slot >= 0 ? node.getInputNode?.(slot) : null;
}
function singlePost(browser) {
    try {
        const data = JSON.parse(widget(browser, "selection_data")?.value || "{}");
        return data.post_id ? data : Array.isArray(data.selections) && data.selections.length === 1 ? data.selections[0] : null;
    } catch (_) { return null; }
}
function knownCount(ctrl) {
    const source = inputNode(ctrl, "prompt");
    if (source?.type !== "ComfySwitchNode") return null;
    const browserMode = widget(source, "switch")?.value;
    if (typeof browserMode !== "boolean") return null;
    const branch = inputNode(source, browserMode ? "on_true" : "on_false");
    let count = "";
    if (!browserMode && branch?.type === "AnimaRandomPrompt") {
        try { count = JSON.parse(widget(branch, "last_roll_json")?.value || "{}").display_count || ""; } catch (_) {}
        count ||= widget(branch, "count_tags")?.value || "";
    } else if (browserMode && branch?.type === "AnimaPromptConverter") {
        const db = inputNode(branch, "count_tags");
        const post = db?.type === "DanbooruBrowser" && singlePost(db);
        count = post?.tags || "";
    }
    const girls = String(count).toLowerCase().replace(/_/g," ").match(/\b(\d+)\s*girls?\b/g) || [];
    const n = Math.max(0, ...girls.map(x => Number.parseInt(x, 10)));
    return n === 1 || n === 2 ? n : null;
}
function resolveFilename(node, useFallback = true) {
    const binding = node.properties?.[CARRIER];
    if (!binding) return filename(widget(node, "image")?.value, node.title);
    const ctrl = controllerFor(node, binding);
    const fallback = () => {
        if (!useFallback) fail("Invalid carrier fallback");
        const n = node.graph?.getNodeById(binding.fallback);
        if (!n || n.properties?.[CARRIER]?.role !== "a1") fail("Character A fallback carrier missing");
        return resolveFilename(n, false);
    };
    const role = binding.role;
    if (role === "s1" || role === "s2") {
        const name = selected(ctrl, "choice", STYLES);
        if (name === STYLES[1] && Number(widget(ctrl, "style_strength")?.value) > 0) {
            const db = inputNode(ctrl, "danbooru");
            if (db?.type === "DanbooruBrowser" && !singlePost(db)) fail("Danbooru Direct: select exactly one image");
        }
        if (name === STYLES[0] || name === STYLES[1] || Number(widget(ctrl, "style_strength")?.value) <= 0) return fallback();
        const file = ref(ctrl, name, role === "s1" ? "image1" : "image2");
        return role === "s1" ? filename(file, name + " reference 1") : file || fallback();
    }
    const name = selected(ctrl, role === "b1" ? "chara_b" : "chara_a", CHARS);
    if (name === "Wild") return filename(widget(node, "image")?.value, node.title);
    const file = ref(ctrl, name, role === "a2" ? "image2" : "image1");
    if (!file && ((role === "a2" && knownCount(ctrl) === 1) || (role === "b1" && knownCount(ctrl) === 2))) {
        fail(name + ": configure " + (role === "a2" ? "reference 2" : "reference 1"));
    }
    // Optional secondary carriers use the already selected primary file if
    // unconfigured. The backend rejects a missing profile field if that role
    // is actually needed. An unused slot is never used as a reference.
    return role === "a1" ? filename(file, name + " reference 1") : file || fallback();
}
function installCarrier(node) {
    const image = widget(node, "image");
    if (!image || image._animaReferenceBound || !node.properties?.[CARRIER]) return;
    image._animaReferenceBound = true;
    image.serializeValue = () => resolveFilename(node);
}
function el(tag, attrs = {}, text = "") {
    const n = document.createElement(tag);
    Object.assign(n, attrs);
    if (text) n.textContent = text;
    return n;
}
function row(parent, title, field) {
    const lab = el("label", { style: "display:grid;grid-template-columns:140px minmax(0,1fr);gap:8px;align-items:start;margin:8px 0" });
    lab.append(el("span", {}, title), field);
    parent.append(lab);
}
async function editProfiles(node) {
    const isStyle = node.type === "AnimaStyleSnapRefs";
    const wired = node.type === "AnimaWiredCharaSnapRefs";
    const choices = isStyle ? STYLES.slice(2) : CHARS;
    const data = profiles(node);
    let files = [];
    if (!wired) {
        const response = await api.fetchApi("/object_info/LoadImage");
        if (!response.ok) fail("Cannot read LoadImage options");
        const info = (await response.json()).LoadImage?.input?.required?.image;
        files = Array.isArray(info?.[0]) ? info[0] : info?.[1]?.options;
        if (!Array.isArray(files)) fail("LoadImage options unavailable");
    }
    const dialog = el("dialog", { style: "width:min(780px,92vw);max-height:85vh;overflow:auto;padding:20px;background:#20232b;color:#eee;border:1px solid #777;border-radius:8px" });
    const pick = el("select");
    for (const name of choices) pick.append(el("option", { value: name }, name));
    const first = el("select"), second = el("select");
    for (const select of [first, second]) {
        select.append(el("option", {value:""}, "(未設定)"));
        for (const file of files) select.append(el("option", { value: file }, file));
    }
    const character = el("textarea", { rows: 3 }), outfit = el("textarea", { rows: 3 });
    const wildNote = el("p", {}, "Wild の画像は既存の Wild LoadImage ノードで指定します。");
    let current = choices[0];
    function store() {
        const p = { ...(data[current] || {}) };
        if (!wired && current !== "Wild") {
            p.image1 = first.value;
            p.image2 = second.value;
        }
        if (!isStyle) {
            p.character_prompt = character.value;
            p.outfit_prompt = outfit.value;
        }
        data[current] = p;
    }
    function setFile(select, value) {
        if (value && !Array.from(select.options).some(o => o.value === value)) {
            select.append(el("option", { value }, value + " (not in current file list)"));
        }
        select.value = value || "";
    }
    function load() {
        const p = data[current] || {};
        first.disabled = second.disabled = current === "Wild";
        wildNote.hidden = current !== "Wild";
        setFile(first, p.image1);
        setFile(second, p.image2);
        character.value = p.character_prompt || "";
        outfit.value = p.outfit_prompt || "";
    }
    pick.onchange = () => { store(); current = pick.value; load(); };
    dialog.append(el("h3", {}, isStyle ? "Style presets" : "Chara presets"));
    row(dialog, "Preset", pick);
    if (!wired) {
        row(dialog, "Reference 1", first);
        row(dialog, "Reference 2", second);
    } else dialog.append(el("p", {}, "参照画像は各 Chara の LoadImage ノードで指定します。"));
    if (!isStyle) {
        dialog.append(wildNote);
        row(dialog, "Character prompt", character);
        row(dialog, "Outfit prompt", outfit);
    }
    const save = el("button", {}, "保存");
    const cancel = el("button", {}, "キャンセル");
    save.onclick = () => {
        store();
        const w = widget(node, "profiles_json");
        w.value = JSON.stringify(data);
        w.callback?.(w.value);
        node.graph?.change();
        node.setDirtyCanvas(true, true);
        dialog.close();
    };
    cancel.onclick = () => dialog.close();
    dialog.append(save, cancel);
    dialog.addEventListener("close", () => dialog.remove(), { once: true });
    load();
    document.body.append(dialog);
    dialog.showModal();
}

app.registerExtension({
    name: "Anima.ReferenceProfiles",
    beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name === "LoadImage") {
            const prev = nodeType.prototype.onConfigure;
            nodeType.prototype.onConfigure = function () {
                const result = prev?.apply(this, arguments);
                installCarrier(this);
                return result;
            };
            return;
        }
        if (!["AnimaCharaSnapRefs", "AnimaStyleSnapRefs", "AnimaWiredCharaSnapRefs"].includes(nodeData.name)) return;
        const prev = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const result = prev?.apply(this, arguments);
            const n = this;
            const raw = widget(n, "profiles_json");
            if (raw) {
                raw.computeSize = () => [0, -4];
                raw.draw = () => {};
                raw.hidden = true;
                raw.serialize = true;
                raw.options ||= {};
                raw.options.hidden = true;
                if (raw.element) raw.element.style.display = "none";
            }
            const button = n.addWidget("button", nodeData.name === "AnimaWiredCharaSnapRefs" ? "キャラ・衣装プロンプト設定" : "Configure presets", null, () => editProfiles(n).catch(e => alert(e.message)), { serialize: false });
            button.serialize = false;
            button.options.serialize = false;
            return result;
        };
    }
});

// Preset lists keep stable backend keys and the original first five slots.
// Extra typed slots are declared by Python, but materialized only by +1.
const INITIAL_PRESETS = 5;
const PRESET_LABELS = {
    AnimaCharaPresetSwitch: {
        source: "AnimaCharaPreset", defaultTitle: "Chara Reference Set",
        choices: CHARS, slots: [null, "Chara1", "Chara2", "Chara3", "Chara4", "Chara5"],
        prefix: "Chara", type: "ANIMA_CHARA_REF", specialCount: 1,
    },
    AnimaStylePresetSwitch: {
        source: "AnimaStylePreset", defaultTitle: "Style Reference Set",
        choices: STYLES, slots: [null, null, "Artist1", "Artist2", "Artist3", "Artist4", "Artist5"],
        prefix: "Artist", type: "ANIMA_STYLE_REF", specialCount: 2,
    },
};

function configurePresetSchema(nodeData, spec) {
    const optional = nodeData.input?.optional;
    const choices = nodeData.input?.required?.choice?.[0];
    if (!optional || !Array.isArray(choices)) return;
    const numbered = Object.keys(optional)
        .filter(key => new RegExp("^" + spec.prefix + "[1-9][0-9]*$").test(key))
        .sort((a, b) => Number(a.slice(spec.prefix.length)) - Number(b.slice(spec.prefix.length)));
    if (choices.length !== numbered.length + spec.specialCount) return;
    spec.choices = [...choices];
    spec.slots = [...Array(spec.specialCount).fill(null), ...numbered];
    // Only change the frontend definition. Python still validates EVERY
    // declared socket, including those restored from a saved workflow.
    for (const key of numbered.slice(INITIAL_PRESETS)) delete optional[key];
}

function visibleEntries(node, spec) {
    const present = new Set((node.inputs || []).map(input => input.name));
    return spec.choices.map((choice, i) => ({ choice, slot: spec.slots[i] }))
        .filter(e => !e.slot || present.has(e.slot));
}
function presetLabels(node, spec, entries) {
    const raw = entries.map(({choice, slot}) => {
        if (!slot || !node.graph) return choice;
        const source = inputNode(node, slot);
        if (source?.type !== spec.source) return choice;
        const title = String(source.title || "").trim();
        return title && title !== spec.defaultTitle ? title : choice;
    });
    return raw.map((label, i) =>
        raw.indexOf(label) !== raw.lastIndexOf(label) && entries[i].slot
            ? label + " [" + entries[i].choice + "]"
            : label
    );
}

// Graph lifecycle and title-change events work in both Vue Nodes and
// classic canvas. Do not depend on the legacy canvas drawing callback.
const installedPresetLabels = new WeakMap();
const observedPresetGraphs = new WeakSet();
const presetSpec = node => PRESET_LABELS[node?.comfyClass || node?.type || node?.constructor?.comfyClass];

function installPresetLabels(node, spec) {
    if (installedPresetLabels.has(node)) return installedPresetLabels.get(node);
    let labelsByChoice = new Map();
    let previousLabels = null;
    let previousChoices = null;
    const currentChoices = () => visibleEntries(node, spec).map(e => e.choice);
    const refresh = () => {
        const choice = widget(node, "choice");
        if (!choice?.options) return;
        const entries = visibleEntries(node, spec);
        const values = entries.map(e => e.choice);
        const labels = presetLabels(node, spec, entries);
        const changed = !previousLabels || labels.length !== previousLabels.length ||
            labels.some((label, i) => label !== previousLabels[i]) ||
            !previousChoices || values.some((value, i) => value !== previousChoices[i]);
        labelsByChoice = new Map(entries.map((e, i) => [e.choice, labels[i]]));
        // A dynamic value provider also works when the native combo is
        // promoted onto a subgraph host: its copied provider sees the same list.
        if (choice.options.values !== currentChoices) choice.options.values = currentChoices;
        if (changed || typeof choice.options.getOptionLabel !== "function") {
            choice.options.getOptionLabel = value => labelsByChoice.get(value) ?? String(value ?? "");
            previousLabels = labels;
            previousChoices = values;
        }
        let dirty = changed;
        for (let i = 0; i < entries.length; i++) {
            if (!entries[i].slot) continue;
            const input = node.inputs?.find(p => p.name === entries[i].slot);
            if (input && input.label !== labels[i]) {
                input.label = labels[i];
                dirty = true;
            }
        }
        if (dirty) node.setDirtyCanvas?.(true, true);
    };
    installedPresetLabels.set(node, refresh);

    const add = node.addWidget("button", "+1 preset", null, () => {
        const present = new Set((node.inputs || []).map(p => p.name));
        const key = spec.slots.find(slot => slot && !present.has(slot));
        if (!key) return;
        node.addInput(key, spec.type);
        refresh();
        node.graph?.change();
        node.setDirtyCanvas?.(true, true);
    }, { serialize: false });
    add.serialize = false;
    add.options.serialize = false;

    const remove = node.addWidget("button", "−1 empty preset", null, () => {
        // Never detach a connected preset, remove a selected value, or alter
        // the original five socket positions used by existing workflows.
        const entries = visibleEntries(node, spec).filter(e => e.slot);
        if (entries.length <= INITIAL_PRESETS) return;
        const last = entries.at(-1);
        const index = node.inputs.findIndex(p => p.name === last.slot);
        if (index < 0 || node.inputs[index].link != null || widget(node, "choice")?.value === last.choice) return;
        node.removeInput(index);
        refresh();
        node.graph?.change();
        node.setDirtyCanvas?.(true, true);
    }, { serialize: false });
    remove.serialize = false;
    remove.options.serialize = false;

    const added = node.onAdded;
    node.onAdded = function (...args) {
        const result = added?.apply(this, args);
        observePresetGraph(this.graph);
        if (!app.configuringGraph) refresh();
        return result;
    };
    const connected = node.onConnectionsChange;
    node.onConnectionsChange = function (...args) {
        const result = connected?.apply(this, args);
        if (!app.configuringGraph) refresh();
        return result;
    };
    const configured = node.onGraphConfigured;
    node.onGraphConfigured = function (...args) {
        const result = configured?.apply(this, args);
        observePresetGraph(this.graph);
        refresh();
        return result;
    };
    observePresetGraph(node.graph);
    if (!app.configuringGraph) refresh();
    return refresh;
}

function refreshPresetGraph(graph) {
    if (!graph) return;
    observePresetGraph(graph);
    for (const node of graph.nodes || graph._nodes || []) {
        const spec = presetSpec(node);
        if (spec) installPresetLabels(node, spec)();
        if (node.subgraph) refreshPresetGraph(node.subgraph);
    }
}

function observePresetGraph(graph) {
    if (!graph?.events?.addEventListener || observedPresetGraphs.has(graph)) return;
    observedPresetGraphs.add(graph);
    graph.events.addEventListener("node:property:changed", event => {
        if (event.detail?.property !== "title" || app.configuringGraph) return;
        const source = graph.getNodeById?.(event.detail.nodeId);
        const type = source?.comfyClass || source?.type;
        if (type === "AnimaCharaPreset" || type === "AnimaStylePreset") {
            refreshPresetGraph(graph);
        }
    });
}

app.registerExtension({
    name: "Anima.ReferencePresetLabels",
    beforeRegisterNodeDef(_nodeType, nodeData) {
        const spec = PRESET_LABELS[nodeData.name];
        if (spec) configurePresetSchema(nodeData, spec);
    },
    nodeCreated(node) {
        const spec = presetSpec(node);
        if (spec) installPresetLabels(node, spec);
    },
    afterConfigureGraph(_missing, _app, context) {
        refreshPresetGraph(context?.graph || app.rootGraph || app.graph);
    },
    afterLoadGraph() {
        refreshPresetGraph(app.rootGraph || app.graph);
    },
});
