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
