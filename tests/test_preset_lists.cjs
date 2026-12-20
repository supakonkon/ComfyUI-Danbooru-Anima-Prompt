const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

test("both preset switches autogrow on connection and preserve saved sockets and choice", () => {
    const extensions = [];
    const graph = { nodes: [], change() {} };
    const app = { registerExtension: x => extensions.push(x), configuringGraph: false, rootGraph: graph };
    const source = fs.readFileSync(path.join(__dirname, "../js/anima_reference_profiles.js"), "utf8");
    vm.runInNewContext(source.replace(/^import .*;$/gm, ""), { app });
    const ext = extensions.find(x => x.name === "Anima.ReferencePresetLabels");

    for (const spec of [
        { node: "AnimaCharaPresetSwitch", source: "AnimaCharaPreset", prefix: "Chara",
          label: "Chara ", type: "ANIMA_CHARA_REF", special: "Wild", specialChoices: ["Wild"] },
        { node: "AnimaStylePresetSwitch", source: "AnimaStylePreset", prefix: "Artist",
          label: "絵師", type: "ANIMA_STYLE_REF", special: "Danbooru",
          specialChoices: ["指定なし", "Danbooru Direct"] }
    ]) {
        const initialValues = [...spec.specialChoices, spec.label + "1"];
        function createNode(inputs, selected = initialValues[0]) {
            const n = {
                type: spec.node,
                inputs: [{ name: spec.special, link: null }, ...inputs],
                widgets: [{ name: "choice", value: selected, options: { values: [...initialValues] } }],
                graph,
                getInputNode(index) { return this.inputs[index]?.source; },
                addInput(name, type) { this.inputs.push({ name, type, link: null }); },
                removeInput(i) {
                    assert.equal(this.inputs[i].link, null, "Never remove a connected slot");
                    this.inputs.splice(i, 1);
                },
                addWidget(type,name,value,callback,options) {
                    assert.equal(spec.node,"AnimaStylePresetSwitch");
                    assert.equal(type,"button");assert.equal(name,"Style 選択…");assert.equal(options.serialize,false);
                    const w={type,name,value,callback,options};this.widgets.push(w);return w;
                },
                setDirtyCanvas() {}
            };
            graph.nodes.push(n);
            ext.nodeCreated(n);
            return n;
        }
        function port(i, link = null) {
            return { name: spec.prefix + i, type: spec.type, link };
        }
        function connect(n, i, link) {
            const slot = n.inputs.findIndex(p => p.name === spec.prefix + i);
            n.inputs[slot].link = link;
            n.inputs[slot].source = { type: spec.source, title: "Reference " + i };
            n.onConnectionsChange(1, slot, true, { id: link }, n.inputs[slot]);
        }

        const n = createNode([port(1)]);
        const choice = n.widgets[0], promotedProvider = choice.options.values;
        assert.equal(n.inputs.length, 2);
        connect(n, 1, 10);
        assert.equal(n.inputs.length, 3);
        assert.equal(n.inputs.at(-1).name, spec.prefix + "2");
        assert.equal(n.inputs.at(-1).link, null);
        assert.equal(n.inputs.at(-1).type, spec.type);
        assert.equal(choice.options.getOptionLabel(spec.label + "1"), "Reference 1");
        assert.equal(promotedProvider().at(-1), spec.label + "2");
        connect(n, 1, 10);
        n.onConnectionsChange(2, 0, true, null, null);
        assert.equal(n.inputs.length, 3);
        choice.value = spec.label + "2";
        connect(n, 2, 20);
        assert.equal(n.inputs.at(-1).name, spec.prefix + "3");
        assert.equal(choice.value, spec.label + "2");

        // The restored graph owns its existing sockets; the object_info
        // definition is not the source of truth. Restore beyond the old five.
        app.configuringGraph = true;
        const saved = Array.from({ length: 64 }, (_, i) => port(i + 1, i < 7 ? 101 + i : null));
        const restored = createNode(saved, spec.label + "7");
        restored.properties = { anima_preset_count: 5 }; // old extension metadata
        restored.onConfigure({});
        assert.equal(restored.inputs.length, 65);
        app.configuringGraph = false;
        restored.onAfterGraphConfigured();
        const restoredChoice = restored.widgets[0];
        assert.deepEqual(restored.inputs.slice(1, 8).map(p => p.link), [101, 102, 103, 104, 105, 106, 107]);
        assert.equal(restored.inputs.at(-1).name, spec.prefix + "8");
        assert.equal(restoredChoice.value, spec.label + "7");
        assert.equal(restoredChoice.options.values().at(-1), spec.label + "8");
        // Simulate the real frontend replacing choices from object_info.
        restoredChoice.options.values = [...initialValues];
        ext.refreshComboInNodes();
        assert.equal(restoredChoice.value, spec.label + "7");
        assert.equal(restoredChoice.options.values().at(-1), spec.label + "8");
        ext.afterLoadGraph();
        assert.equal(restored.inputs.length, 9);
        // Sparse connected slots and a selected (but empty) slot keep their
        // original names; no link or selection is renumbered to a default.
        app.configuringGraph = true;
        const sparse = createNode(Array.from({ length: 64 }, (_, i) =>
            port(i + 1, i === 11 ? 112 : i === 1 ? 102 : null)), spec.label + "8");
        sparse.onConfigure({});
        app.configuringGraph = false;
        sparse.onAfterGraphConfigured();
        assert.deepEqual(sparse.inputs.slice(1).map(p => p.name),
            [spec.prefix + "2", spec.prefix + "8", spec.prefix + "12", spec.prefix + "13"]);
        assert.deepEqual(sparse.inputs.slice(1).map(p => p.link), [102, null, 112, null]);
        assert.equal(sparse.widgets[0].value, spec.label + "8");
    }
});

test("Style choice stores click order in the existing combo and restores old output slots", () => {
    const extensions = [];
    const graph = {nodes: []};
    const app = {registerExtension: x => extensions.push(x), configuringGraph: false, rootGraph: graph};
    let dialog;
    class Element {
        constructor(tag) { this.tag = tag; this.children = []; this._style = {}; this.attrs={}; this.value=""; }
        set style(value) { this._style = {}; }
        get style() { return this._style; }
        append(...items) { this.children.push(...items); }
        replaceChildren(...items) { this.children = items; }
        setAttribute(name,value) { this.attrs[name]=value; }
        addEventListener(event, cb) { this[event] = cb; }
        remove() {}
        showModal() { dialog = this; }
        close() {}
    }
    const document = {createElement: tag => new Element(tag), body: new Element("body")};
    const source = fs.readFileSync(path.join(__dirname, "../js/anima_reference_profiles.js"), "utf8");
    vm.runInNewContext(source.replace(/^import .*;$/gm, ""), {app, document});
    const ext = extensions.find(x => x.name === "Anima.ReferencePresetLabels");
    const choice = {name:"choice",value:"絵師1",options:{values:["指定なし","Danbooru Direct","絵師1"]}};
    const oldOutputs = [{name:"Style1",type:"IMAGE",links:[7]},{name:"Style2",type:"IMAGE",links:[8]},{name:"style_strength",type:"FLOAT",links:[9]}];
    const n = {
        type:"AnimaStylePresetSwitch", graph, widgets:[choice], outputs:[...oldOutputs],
        inputs:[{name:"Danbooru",link:11},{name:"Artist1",link:12,source:{type:"AnimaStylePreset",title:"A"}},
                {name:"Artist3",link:13,source:{type:"AnimaStylePreset",title:"B"}}],
        getInputNode(i) { return this.inputs[i].source; },
        addInput(name,type) { this.inputs.push({name,type,link:null}); },
        addOutput(name,type) { this.outputs.push({name,type}); },
        addWidget(type,name,value,callback,options) { const w={type,name,value,callback,options};this.widgets.push(w);return w; },
        setDirtyCanvas() {}
    };
    graph.nodes.push(n);
    ext.nodeCreated(n);
    assert.deepEqual(n.outputs.slice(0,3),oldOutputs);
    assert.equal(n.outputs[3].type,"ANIMA_STYLE_PLAN");
    assert.ok(choice.options.values().includes("複数選択…"));
    const picker=n.widgets.find(w=>w.name==="Style 選択…");
    assert.equal(picker.options.serialize,false);
    picker.callback();
    assert.equal(choice.value,"絵師1");
    const available=dialog.children[1].children[0],list=available.children[2];
    const ordered=dialog.children[1].children[1].children[1];
    const choose=label=>list.children.find(b=>b.attrs["aria-label"]?.endsWith(": "+label)).onclick();
    // Initially A. Add B, then move B before A without deselecting/reselecting.
    choose("B");
    assert.deepEqual(ordered.children.map(row=>row.children[1].textContent),["A","B"]);
    ordered.children[1].children[2].onclick();
    assert.deepEqual(ordered.children.map(row=>row.children[1].textContent),["B","A"]);
    // Filter available references without discarding the selected order.
    available.children[1].value="絵師1";available.children[1].oninput();
    assert.equal(list.children.length,1);
    assert.deepEqual(ordered.children.map(row=>row.children[1].textContent),["B","A"]);
    assert.equal(choice.value,"絵師1");
    dialog.children[2].children.find(b=>b.textContent==="適用").onclick();
    assert.deepEqual(JSON.parse(choice.value),["絵師3","絵師1"]);
    assert.equal(choice.options.getOptionLabel(choice.value),"B → A");
    assert.ok(choice.options.values().includes(choice.value));
    // Menu action still works for promoted subgraph widgets; cancel preserves choice.
    choice.value="複数選択…";choice.callback(choice.value);
    assert.deepEqual(JSON.parse(choice.value),["絵師3","絵師1"]);
    dialog.children[2].children.find(b=>b.textContent==="キャンセル").onclick();
    assert.deepEqual(JSON.parse(choice.value),["絵師3","絵師1"]);
    // Switching back through the original combo needs no recabling.
    choice.value = "Danbooru Direct";
    choice.callback(choice.value);
    assert.equal(choice.value,"Danbooru Direct");
});
