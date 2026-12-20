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

// Like native Autogrow, append one empty socket when the last numbered
// input becomes connected. Keep the existing V1 socket names stable: a
// preset choice addresses that name, so moving/renumbering links is unsafe.
const PRESET_LABELS = {
    AnimaCharaPresetSwitch: {
        source: "AnimaCharaPreset", defaultTitle: "Chara Reference Set",
        special: ["Wild"], prefix: "Chara", labelPrefix: "Chara ", type: "ANIMA_CHARA_REF",
    },
    AnimaStylePresetSwitch: {
        source: "AnimaStylePreset", defaultTitle: "Style Reference Set",
        special: STYLES.slice(0, 2), prefix: "Artist", labelPrefix: "絵師", type: "ANIMA_STYLE_REF",
    },
};

function presetNumber(name, spec) {
    const match = new RegExp("^" + spec.prefix + "([1-9][0-9]*)$").exec(name || "");
    return match ? Number(match[1]) : 0;
}
function visibleEntries(node, spec) {
    const numbered = (node.inputs || []).map(input => ({ slot: input.name, n: presetNumber(input.name, spec) }))
        .filter(e => Number.isSafeInteger(e.n) && e.n > 0).sort((a, b) => a.n - b.n);
    return [...spec.special.map(choice => ({ choice, slot: null })),
        ...numbered.map(({slot, n}) => ({ choice: spec.labelPrefix + n, slot }))];
}
function ensureStylePlanOutput(node, spec) {
    // Old workflow snapshots can restore only the original three outputs.
    // Append the new port, never renumber existing output links.
    if (stylePresetSpec(spec) && Array.isArray(node.outputs) &&
        !node.outputs.some(output => output.type === "ANIMA_STYLE_PLAN")) {
        node.addOutput("Style Plan", "ANIMA_STYLE_PLAN");
    }
}
function ensureSparePreset(node, spec) {
    ensureStylePlanOutput(node, spec);
    // Workflow inputs, not the node definition or a stored counter, are the
    // authority. Never cut back an existing node to an initial slot count.
    const entries = visibleEntries(node, spec).filter(e => e.slot);
    const last = entries.at(-1);
    if (last && node.inputs.find(input => input.name === last.slot)?.link == null) return;
    const n = last ? presetNumber(last.slot, spec) + 1 : 1;
    node.addInput(spec.prefix + n, spec.type);
    node.setDirtyCanvas?.(true, true);
}
// Restore/migrate after graph links and widget values have been restored.
// Keep actual connected slots and the selected slot by their existing names,
// and exactly one spare after the highest retained number. In particular,
// do not preserve a legacy bank of 64 empty sockets or use a starting count.
function decodeStyleChoices(value) {
    if (typeof value !== "string" || !value.startsWith("[")) return null;
    try {
        const choices = JSON.parse(value);
        return Array.isArray(choices) && choices.length && choices.every(x => typeof x === "string") ? choices : null;
    } catch { return null; }
}

const MULTI_ACTION = "複数選択…";
const stylePresetSpec = spec => spec.type === "ANIMA_STYLE_REF";
function selectedChoices(node, spec) {
    const value = widget(node, "choice")?.value;
    return stylePresetSpec(spec) ? (decodeStyleChoices(value) || [value]) : [value];
}

function reconcilePresetInputs(node, spec) {
    ensureStylePlanOutput(node, spec);
    const selected = selectedChoices(node, spec);
    const numbered = (node.inputs || []).filter(input => presetNumber(input.name, spec));
    const retained = numbered.filter(input => input.link != null ||
        selected.includes(spec.labelPrefix + presetNumber(input.name, spec)));
    const spare = Math.max(0, ...retained.map(input => presetNumber(input.name, spec))) + 1;
    const spareName = spec.prefix + spare;
    let removed = false;
    // Native removeInput keeps other connections and their target slots
    // aligned. Iterate backwards and never remove a linked or selected input.
    for (let i = node.inputs.length - 1; i >= 0; i--) {
        const input = node.inputs[i];
        const n = presetNumber(input.name, spec);
        if (!n || input.link != null || input.name === spareName ||
            selected.includes(spec.labelPrefix + n)) continue;
        node.removeInput(i);
        if (!node.inputs.includes(input)) removed = true;
    }
    if (!node.inputs.some(input => input.name === spareName))
        node.addInput(spareName, spec.type);
    if (removed && node.size && typeof node.computeSize === "function") {
        // Same height refit as native Autogrow; keep width and position.
        node.size = [node.size[0], node.computeSize([...node.size])[1]];
    }
    node.setDirtyCanvas?.(true, true);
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

// The existing combo is the sole choice state. The command opens an ordered
// multi-picker and writes a JSON array back into the same serialized widget.
// This picker mutates only a draft. The combo remains the only serialized
// choice value, including when promoted into a subgraph.
function openStyleChoices(node, spec, previous, apply) {
    const options = visibleEntries(node, spec);
    const labels = presetLabels(node, spec, options);
    const connected = options.map((entry, i) => ({ ...entry, label: labels[i] }))
        .filter(e => e.choice !== STYLES[0] &&
            node.inputs?.some(p => p.name === (e.slot || "Danbooru") && p.link != null));
    const byName = new Map(connected.map(e => [e.choice, e]));
    const selected = decodeStyleChoices(previous) || (previous !== STYLES[0] ? [previous] : []);
    const chosen = selected.filter(name => byName.has(name));
    const dialog = el("dialog", { style: "width:min(760px,94vw);max-height:86vh;overflow:hidden;padding:0;background:#18212e;color:#edf2fa;border:1px solid #46566c;border-radius:12px;box-shadow:0 20px 80px #000b;font:14px/1.4 system-ui" });
    dialog.setAttribute("aria-label","Style選択");
    const header=el("div",{style:"display:flex;align-items:center;justify-content:space-between;padding:15px 18px;border-bottom:1px solid #46566c;gap:12px"});
    const title=el("h3",{style:"margin:0;font-size:18px"},"Style 選択");
    const count=el("span",{style:"color:#aebed0;font-variant-numeric:tabular-nums"});
    header.append(title,count);
    const body=el("div",{style:"display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:14px;padding:14px 18px;max-height:58vh;overflow:auto"});
    const paneStyle="display:flex;flex-direction:column;min-width:0;gap:8px";
    const available=el("section",{style:paneStyle}), ordered=el("section",{style:paneStyle});
    const toolbar=el("div",{style:"display:flex;align-items:center;justify-content:space-between;gap:8px"});
    const search=el("input",{type:"search",placeholder:"Style名で絞り込み",style:"width:100%;box-sizing:border-box;padding:9px 10px;border:1px solid #52627b;border-radius:6px;background:#101823;color:inherit"});
    const availableList=el("div",{style:"display:flex;flex-direction:column;gap:4px;max-height:40vh;overflow:auto;padding-right:3px"});
    const orderList=el("div",{style:"display:flex;flex-direction:column;gap:4px;max-height:40vh;overflow:auto;padding-right:3px"});
    const orderHeading=el("div",{style:"display:flex;align-items:center;justify-content:space-between;gap:8px"});
    const cycle=el("div",{style:"font-size:12px;color:#aebed0;overflow-wrap:anywhere;padding:4px 0"});
    const actions=el("div",{style:"display:flex;justify-content:flex-end;gap:8px;padding:12px 18px;border-top:1px solid #46566c;background:#202b3b"});
    const button=(label,fn,primary=false)=>{
        const b=el("button",{type:"button",style:"border:1px solid #52627b;border-radius:6px;padding:7px 10px;background:"+(primary?"#326baf":"#253348")+";color:#edf2fa;cursor:pointer;font:inherit"},label);
        b.onclick=fn;return b;
    };
    const addAll=button("全選択",()=>{
        for(const e of connected)if(!chosen.includes(e.choice)&&chosen.length<256)chosen.push(e.choice);
        redraw();
    });
    const clear=button("クリア",()=>{chosen.length=0;redraw();});
    toolbar.append(el("strong",{},"接続済み Style"),addAll);
    orderHeading.append(el("strong",{},"生成順"),clear);
    available.append(toolbar,search,availableList);ordered.append(orderHeading,orderList,cycle);
    body.append(available,ordered);
    function move(index,delta){
        const to=index+delta;
        if(to<0||to>=chosen.length)return;
        [chosen[index],chosen[to]]=[chosen[to],chosen[index]];
        redraw();
    }
    function toggle(name){
        const i=chosen.indexOf(name);
        if(i>=0)chosen.splice(i,1);
        else if(chosen.length<256)chosen.push(name);
        redraw();
    }
    function redraw(){
        const query=String(search.value||"").normalize("NFKC").toLowerCase().trim();
        count.textContent=chosen.length+" / "+connected.length+" 選択中";
        const availScroll=availableList.scrollTop, orderScroll=orderList.scrollTop;
        availableList.replaceChildren();orderList.replaceChildren();
        let shown=0;
        for(const entry of connected){
            if(query&&!((entry.label+" "+entry.choice).normalize("NFKC").toLowerCase().includes(query)))continue;
            shown++;
            const index=chosen.indexOf(entry.choice);
            const b=button("",()=>toggle(entry.choice));
            b.setAttribute("aria-pressed",String(index>=0));
            b.setAttribute("aria-label",(index>=0?"選択解除: ":"選択: ")+entry.label);
            b.style.display="flex";b.style.alignItems="center";b.style.gap="9px";b.style.textAlign="left";
            b.style.background=index>=0?"#263f58":"#202b3b";
            b.style.borderColor=index>=0?"#6d9bc4":"#36465b";
            b.append(el("span",{style:"flex:none;width:22px;text-align:center;color:"+(index>=0?"#9bcaff":"#aebed0")},index>=0?"✓":"＋"),
                     el("span",{style:"flex:1;min-width:0;overflow-wrap:anywhere"},entry.label));
            if(index>=0)b.append(el("span",{style:"color:#9bcaff;font-size:12px"},String(index+1)));
            availableList.append(b);
        }
        if(!shown)availableList.append(el("p",{style:"margin:6px;color:#aebed0"},connected.length?"一致するStyleがありません。":"Style Reference Setを接続してください。"));
        chosen.forEach((name,index)=>{
            const row=el("div",{style:"display:flex;align-items:center;gap:5px;background:#202b3b;border:1px solid #36465b;border-radius:6px;padding:6px"});
            const label=el("span",{style:"flex:1;min-width:0;overflow-wrap:anywhere"},byName.get(name).label);
            const up=button("↑",()=>move(index,-1)),down=button("↓",()=>move(index,1)),remove=button("×",()=>toggle(name));
            up.disabled=index===0;down.disabled=index===chosen.length-1;
            up.setAttribute("aria-label",byName.get(name).label+"を前へ");
            down.setAttribute("aria-label",byName.get(name).label+"を後へ");
            remove.setAttribute("aria-label",byName.get(name).label+"の選択解除");
            row.append(el("span",{style:"flex:none;width:23px;color:#9bcaff;text-align:center;font-variant-numeric:tabular-nums"},String(index+1)),label,up,down,remove);
            orderList.append(row);
        });
        if(!chosen.length)orderList.append(el("p",{style:"margin:6px;color:#aebed0"},"左側からStyleを選択"));
        cycle.textContent=chosen.length?"末尾まで生成したら先頭へ戻ります。":"未選択で適用すると「指定なし」になります。";
        addAll.disabled=!connected.length||chosen.length>=Math.min(connected.length,256);
        clear.disabled=!chosen.length;
        availableList.scrollTop=availScroll;orderList.scrollTop=orderScroll;
    }
    search.oninput=redraw;
    actions.append(button("キャンセル",()=>dialog.close()),button("適用",()=>{
        apply(chosen.length?JSON.stringify(chosen):STYLES[0]);dialog.close();
    },true));
    dialog.append(header,body,actions);
    dialog.addEventListener("close",()=>dialog.remove(),{once:true});
    document.body.append(dialog);redraw();dialog.showModal();
    search.focus?.();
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
    let previousSelection = null;
    let lastChoice = widget(node, "choice")?.value;
    let wrappedChoice = null;
    let pickerButton = null;
    const currentChoices = () => {
        const values = visibleEntries(node, spec).map(e => e.choice);
        if (stylePresetSpec(spec)) {
            const current = widget(node, "choice")?.value;
            if (decodeStyleChoices(current)) values.unshift(current);
            values.unshift(MULTI_ACTION);
        }
        return values;
    };
    const refresh = () => {
        const choice = widget(node, "choice");
        if (!choice?.options) return;
        const entries = visibleEntries(node, spec);
        const values = entries.map(e => e.choice);
        const labels = presetLabels(node, spec, entries);
        const changed = !previousLabels || (stylePresetSpec(spec) && choice.value !== previousSelection) || labels.length !== previousLabels.length ||
            labels.some((label, i) => label !== previousLabels[i]) ||
            !previousChoices || values.length !== previousChoices.length ||
            values.some((value, i) => value !== previousChoices[i]);
        labelsByChoice = new Map(entries.map((e, i) => [e.choice, labels[i]]));
        if (stylePresetSpec(spec) && (!pickerButton || !node.widgets?.includes(pickerButton)) && typeof node.addWidget === "function") {
            // One click from the node, without opening the combo menu first.
            pickerButton = node.addWidget("button", "Style 選択…", null, () => {
                const current = widget(node, "choice");
                if (!current) return;
                openStyleChoices(node, spec, current.value, value => {
                    current.value = value;
                    current.callback?.(value);
                    node.setDirtyCanvas?.(true, true);
                });
            }, { serialize: false });
            if (pickerButton) pickerButton.serialize = false;
        }
        if (stylePresetSpec(spec) && wrappedChoice !== choice) {
            wrappedChoice = choice;
            const original = choice.callback;
            choice.callback = function(value, ...args) {
                if (value === MULTI_ACTION) {
                    const previous = lastChoice === MULTI_ACTION ? STYLES[0] : (lastChoice ?? STYLES[0]);
                    choice.value = previous;
                    openStyleChoices(node, spec, previous, next => {
                        choice.value = next;
                        lastChoice = next;
                        original?.call(this, next, ...args);
                        refresh();
                        node.setDirtyCanvas?.(true, true);
                    });
                    return;
                }
                lastChoice = value;
                const result = original?.call(this, value, ...args);
                refresh();
                return result;
            };
        }
        if (choice.value !== MULTI_ACTION) lastChoice = choice.value;
        // A copied provider on a promoted subgraph widget still sees live
        // inputs. Replace the provider when the list changes so the Vue combo
        // also invalidates its cached options. The frontend's node-def refresh
        // can replace it with the server's initial static array; restore it.
        const optionsReset = typeof choice.options.values !== "function";
        if (changed || optionsReset || typeof choice.options.getOptionLabel !== "function") {
            choice.options.values = () => currentChoices();
            choice.options.getOptionLabel = value => {
                const chosen = stylePresetSpec(spec) && decodeStyleChoices(value);
                return chosen ? chosen.map(k => labelsByChoice.get(k) || k).join(" → ") :
                    labelsByChoice.get(value) ?? String(value ?? "");
            };
            previousLabels = labels;
            previousChoices = values;
            previousSelection = choice.value;
        }
        let dirty = changed || optionsReset;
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

    const added = node.onAdded;
    node.onAdded = function (...args) {
        const result = added?.apply(this, args);
        observePresetGraph(this.graph);
        if (!app.configuringGraph) {
            ensureSparePreset(this, spec);
            refresh();
        }
        return result;
    };
    const connected = node.onConnectionsChange;
    node.onConnectionsChange = function (type, slot, isConnected, ...args) {
        const result = connected?.apply(this, [type, slot, isConnected, ...args]);
        if (!app.configuringGraph && type === 1) { // LiteGraph.INPUT
            // A real connection to the last numbered input adds exactly one.
            // An output event or an intermediate input does not grow the list.
            if (presetNumber(this.inputs?.[slot]?.name, spec)) {
                if (isConnected) {
                    ensureSparePreset(this, spec);
                } else {
                    // Native Autogrow also defers compaction until after the
                    // disconnect event, when a dragged connection can settle.
                    requestAnimationFrame(() => {
                        if (!this.graph || app.configuringGraph) return;
                        reconcilePresetInputs(this, spec);
                        refresh();
                    });
                }
            }
            refresh();
        }
        return result;
    };
    const configured = node.onConfigure;
    node.onConfigure = function (...args) {
        const result = configured?.apply(this, args);
        // Inputs and saved choice were restored by LiteGraph. Rebuild only
        // the combo options, never assign to its value or rewrite the links.
        refresh();
        return result;
    };
    const afterConfigured = node.onAfterGraphConfigured;
    node.onAfterGraphConfigured = function (...args) {
        const result = afterConfigured?.apply(this, args);
        observePresetGraph(this.graph);
        reconcilePresetInputs(this, spec);
        refresh();
        return result;
    };
    observePresetGraph(node.graph);
    if (!app.configuringGraph) {
        ensureSparePreset(node, spec);
        refresh();
    }
    return refresh;
}

function refreshPresetGraph(graph, reconcile = false) {
    if (!graph) return;
    observePresetGraph(graph);
    for (const node of graph.nodes || graph._nodes || []) {
        const spec = presetSpec(node);
        if (spec) {
            const refresh = installPresetLabels(node, spec);
            if (reconcile) reconcilePresetInputs(node, spec);
            else ensureSparePreset(node, spec);
            refresh();
        }
        if (node.subgraph) refreshPresetGraph(node.subgraph, reconcile);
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
    nodeCreated(node) {
        const spec = presetSpec(node);
        if (spec) installPresetLabels(node, spec);
    },
    afterConfigureGraph(_missing, _app, context) {
        refreshPresetGraph(context?.graph || app.rootGraph || app.graph, true);
    },
    afterLoadGraph() {
        refreshPresetGraph(app.rootGraph || app.graph, true);
    },
    refreshComboInNodes() {
        // Called after ComfyUI replaces combo options from object_info and
        // before it copies options to promoted subgraph widgets.
        refreshPresetGraph(app.rootGraph || app.graph);
    },
});
