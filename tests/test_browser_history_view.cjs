const assert=require("node:assert/strict");
const test=require("node:test");
const fs=require("node:fs");
const path=require("node:path");
const load=import("data:text/javascript;base64,"+Buffer.from(fs.readFileSync(path.join(__dirname,"../js/browser_history_view.js"))).toString("base64"));

test("history uses effective tags, Japanese aliases, ID, and real use dates/counts",async()=>{
    const {historyRows,ratingMode,ratingsFor}=await load;
    const rows=[{id:1,rating:"g",tags:"old_tag blue_hair",excluded_tags:["old_tag"],manual_tags:["blush"],use_count:5,last_used:"2026-12-01"},
        {id:2,rating:"e",classified:{all:["standing"]},use_count:2,last_used:"2026-12-20"},
        {id:3,source:"upload",name:"portrait.png",use_count:0,uploaded_at:"2026-12-20"}];
    const ids=(mode,q="",rating="all")=>historyRows(rows,mode,q,rating,t=>t==="blush"?"頬染め":"").map(p=>p.id);
    assert.deepEqual(ids("latest"),[2,1,3]);
    assert.deepEqual(ids("count"),[1,2,3]);
    assert.deepEqual(ids("latest","頬染め hair"),[1]);
    assert.deepEqual(ids("latest","old_tag"),[]);
    assert.deepEqual(ids("latest","portrait"),[3]);
    assert.deepEqual(ids("latest","","explicit"),[2]);
    assert.deepEqual(ids("latest","","non_explicit"),[1]);
    assert.equal(ratingMode(false,["general","explicit"]),"all");
    assert.deepEqual(ratingsFor("non_explicit"),["general","sensitive","questionable"]);
});

test("history file drop intercepts before the canvas importer and leaves other drops alone",async()=>{
    const {bindHistoryFileDrop}=await load;
    const listeners=new Map(),root={
        addEventListener(type,fn,capture){assert.equal(capture,true);listeners.set(type,fn);},
        removeEventListener(type,fn,capture){assert.equal(capture,true);assert.equal(listeners.get(type),fn);listeners.delete(type);}
    };
    const container={isConnected:true,contains:()=>false},uploads=[];
    const remove=bindHistoryFileDrop(container,files=>uploads.push(files),root);
    const file={name:"original.png"};
    function event(inside,types,files=[]){
        const calls=[];
        return {calls,composedPath:()=>inside?[container,root]:[root],dataTransfer:{types,files},
            preventDefault:()=>calls.push("default"),stopPropagation:()=>calls.push("propagation"),
            stopImmediatePropagation:()=>calls.push("immediate")};
    }
    const over=event(true,["Files"]);
    listeners.get("dragover")(over);
    assert.deepEqual(over.calls,["default","propagation","immediate"]);
    assert.equal(over.dataTransfer.dropEffect,"copy");
    assert.deepEqual(uploads,[]);
    const inside=event(true,["Files"],[file]);
    listeners.get("drop")(inside);
    assert.deepEqual(inside.calls,["default","propagation","immediate"]);
    assert.deepEqual(uploads,[[file]]);
    for(const ignored of [event(false,["Files"],[file]),event(true,["text/plain"])]){
        listeners.get("drop")(ignored);
        assert.deepEqual(ignored.calls,[]);
    }
    container.isConnected=false;
    listeners.get("drop")(event(true,["Files"],[file]));
    assert.deepEqual(uploads,[[file]]);
    remove();
    assert.equal(listeners.size,0);
});

test("image upload is an always-visible toolbar action, not an extra history-only row",()=>{
    const browser=fs.readFileSync(path.join(__dirname,"../js/danbooru_browser.js"),"utf8");
    assert.match(browser,/searchBar\.append\(modeBar,uploadHistoryBtn,uploadFile,repairHistoryBtn,/);
    assert.match(browser,/bindHistoryFileDrop\(container,uploadImages\)/);
    assert.match(browser,/removeHistoryFileDrop\(\);/);
    assert.doesNotMatch(browser,/if\(!_historyMode\|\|_historyLoading\|\|uploadingHistory/);
});
