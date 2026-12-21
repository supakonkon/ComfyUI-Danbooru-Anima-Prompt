const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../js/00_anima_queue_snapshot.js'), 'utf8')
    .replace(/^import .*;\s*$/m, '');
const clone = value => JSON.parse(JSON.stringify(value));

function fixture(modal = true) {
    const browser = {id: 7, type: "DanbooruBrowser", widgets: [{name:"selection_data",value:"a"}]};
    const generator = {id: 8, type: "ModalGenerate", mode: 0, outputs:[{links:[9]}],
        widgets:[{name:"batch_size",value:99}]};
    const graph = {_nodes: modal ? [browser, generator] : [browser]};
    const requests = [], submitted = [];
    let processing = false;
    const items = [];
    const app = {rootGraph:graph, registerExtension() {},
        async graphToPrompt(g) {
            assert.equal(g, graph);
            const output = {"7": {class_type:"DanbooruBrowser",inputs:{selection_data:browser.widgets[0].value}}};
            if (modal) output["inner:8"] = {class_type:"ModalGenerate",
                inputs:{batch_size:["primitive",0],init_repeat:9,seed:123}};
            return {output};
        },
        async queuePrompt(number, count = 1, options = {}) {
            requests.push({number,count,options});
            items.push({count});
            if (processing) return false;
            processing = true;
            await Promise.resolve(); // v1.61.21 waits before its LIFO pop
            try {
                while(items.length) {
                    const item = items.pop();
                    for(let i=0;i<item.count;i++) submitted.push(clone(await this.graphToPrompt(graph)));
                }
                return true;
            } finally {processing = false;}
        }
    };
    vm.runInNewContext(source, {app,console});
    return {app, browser, generator, requests, submitted};
}

test("native count becomes exactly one Modal queue item, overriding old Init Repeat and linked batch", async () => {
    const f = fixture();
    await f.app.queuePrompt(0,4,{intent:{trigger_source:"button"}});
    assert.equal(f.requests.length,1);
    assert.equal(f.requests[0].count,1);
    assert.equal(f.submitted.length,1);
    assert.deepEqual(f.submitted[0].output["inner:8"].inputs,{batch_size:4,init_repeat:0,seed:123});
    assert.equal(f.generator.widgets[0].value,99);
    await f.app.queuePrompt(0,1);
    assert.equal(f.submitted[1].output["inner:8"].inputs.batch_size,1);
});

test("rapid clicks keep actual count and selection together in native LIFO order", async () => {
    const f = fixture();
    const first = f.app.queuePrompt(0,4);
    f.browser.widgets[0].value = "b";
    const second = f.app.queuePrompt(0,2);
    await Promise.all([first,second]);
    assert.deepEqual(f.submitted.map(p => [
        p.output["inner:8"].inputs.batch_size,p.output["7"].inputs.selection_data
    ]), [[2,"b"],[4,"a"]]);
    assert.equal(f.browser.widgets[0].value,"b");
});

test("non-Modal and scoped execution keep native queue count", async () => {
    const ordinary=fixture(false);
    await ordinary.app.queuePrompt(0,3);
    assert.equal(ordinary.requests[0].count,3);
    assert.equal(ordinary.submitted.length,3);
    const modal=fixture();
    await modal.app.queuePrompt(0,3,{queueNodeIds:["7"]});
    assert.equal(modal.requests[0].count,3);
    assert.deepEqual(modal.submitted[0].output["inner:8"].inputs.batch_size,["primitive",0]);
    modal.generator.mode=4;
    await modal.app.queuePrompt(0,2);
    assert.equal(modal.requests[1].count,2);
});

test("explicit queue-each remains intentional; each selected image gets the requested Modal batch", async () => {
    const f=fixture();
    f.browser._animaQueueEachList=()=>["image-a","image-b"];
    await f.app.queuePrompt(0,4);
    assert.deepEqual(f.requests.map(r=>r.count),[1,1]);
    assert.deepEqual(f.submitted.map(p=>[p.output["7"].inputs.selection_data,p.output["inner:8"].inputs.batch_size]),
        [["image-a",4],["image-b",4]]);
});
