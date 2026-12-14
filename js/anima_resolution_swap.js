import { app } from "../../../scripts/app.js";

// Swap the effective dimensions in the existing resolution selector.
// No extra backend inputs or workflow widgets are serialized.
app.registerExtension({
    name: "Anima.ResolutionSwap",
    beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== "AnimaResolutionSelector") return;
        const created = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const result = created?.apply(this, arguments);
            const node = this;
            const find = (...names) => node.widgets?.find(w => names.includes(w.name));
            const assign = (w, value) => {
                w.value = value;
                w.callback?.(value);
            };
            const button = node.addWidget("button", "Swap W ↔ H", null, () => {
                const custom = find("使用自定义分辨率", "use_custom_resolution");
                const preset = find("分辨率", "resolution");
                const w = find("自定义宽度", "custom_width");
                const h = find("自定义高度", "custom_height");
                if (!custom || !preset || !w || !h) throw new Error("Resolution widget schema changed");
                if (custom.value) {
                    const width = w.value, height = h.value;
                    assign(w, height);
                    assign(h, width);
                } else {
                    const dims = String(preset.value).match(/^(\d+)x(\d+)/);
                    if (!dims) throw new Error("Unknown resolution preset");
                    const swapped = dims[2] + "x" + dims[1];
                    const options = typeof preset.options?.values === "function" ? preset.options.values() : preset.options?.values;
                    const option = Array.isArray(options) && options.find(v => String(v).split(" ")[0] === swapped);
                    if (option) assign(preset, option);
                    else {
                        assign(w, Number(dims[2]));
                        assign(h, Number(dims[1]));
                        assign(custom, true);
                    }
                }
                node.graph?.change();
                node.setDirtyCanvas(true, true);
            }, { serialize: false });
            button.serialize = false;
            button.options.serialize = false;
            return result;
        };
    }
});
