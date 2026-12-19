const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

test("preset list adds typed sockets, shows named choices and preserves restored links", () => {
    const extensions = [];
    const app = { registerExtension: x => extensions.push(x), configuringGraph: false };
    const source = fs.readFileSync(path.join(__dirname, "../js/anima_reference_profiles.js"), "utf8");
    vm.runInNewContext(source.replace(/^import .*;$/gm, ""), { app });
    const ext = extensions.find(x => x.name === "Anima.ReferencePresetLabels");
    const keys = Array.from({ length: 5 }, (_, i) => "Artist" + (i + 1));
    const values = ["指定なし", "Danbooru Direct", ...keys.map((_, i) => "絵師" + (i + 1))];
    const data = { name: "AnimaStylePresetSwitch", input: {
        required: { choice: [values] },
        optional: { Danbooru: ["IMAGE"], ...Object.fromEntries(keys.map(k => [k, ["ANIMA_STYLE_REF"]])) }
    }};
    assert.deepEqual(Object.keys(data.input.optional), ["Danbooru", ...keys.slice(0, 5)]);
    function createNode(extra = []) {
        const n = {
            type: data.name,
            inputs: [...Object.keys(data.input.optional).map(name => ({ name, link: null })), ...extra],
            widgets: [{name: "choice", value: "指定なし", options: { values }}],
            graph: { change() {} },
            getInputNode(index) { return this.inputs[index]?.source; },
            addWidget(type, name, value, callback, options) {
                const w = {type, name, value, callback, options};
                this.widgets.push(w);
                return w;
            },
            addInput(name, type) { this.inputs.push({ name, type, link: null }); },
            removeInput(i) { this.inputs.splice(i, 1); },
            setDirtyCanvas() {}
        };
        ext.nodeCreated(n);
        return n;
    }
    const n = createNode(), choice = n.widgets[0];
    assert.deepEqual(Array.from(choice.options.values()), values.slice(0, 7));
    n.widgets.find(w => w.name === "+1 preset").callback();
    assert.equal(n.inputs.at(-1).name, "Artist6");
    assert.equal(n.inputs.at(-1).type, "ANIMA_STYLE_REF");
    assert.equal(choice.options.values().at(-1), "絵師6");
    n.inputs.at(-1).link = 123;
    n.inputs.at(-1).source = { type: "AnimaStylePreset", title: "My style" };
    n.onConnectionsChange();
    assert.equal(choice.options.getOptionLabel("絵師6"), "My style");
    n.widgets.find(w => w.name === "−1 empty preset").callback();
    assert.equal(n.inputs.at(-1).link, 123);

    const restored = createNode([{ name: "Artist6", type: "ANIMA_STYLE_REF", link: 123 }]);
    assert.equal(restored.widgets[0].options.values().at(-1), "絵師6");
    assert.equal(restored.inputs.at(-1).link, 123);
    assert.equal(restored.widgets.find(w => w.name === "+1 preset").options.serialize, false);
    const bank = Array.from({ length: 59 }, (_, i) => ({ name: "Artist" + (i + 6),
        type: "ANIMA_STYLE_REF", link: i === 2 ? 456 : null }));
    const legacy = createNode(bank);
    legacy.onGraphConfigured();
    assert.equal(legacy.inputs.at(-1).name, "Artist8");
    assert.equal(legacy.inputs.at(-1).link, 456);
    assert.equal(legacy.inputs.length, 9);
    legacy.widgets.find(w => w.name === "+1 preset").callback();
    assert.equal(legacy.inputs.at(-1).name, "Artist9");
    assert.equal(legacy.inputs.length, 10);
    legacy.onGraphConfigured();
    assert.equal(legacy.inputs.length, 10);
});
