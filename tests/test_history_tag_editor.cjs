const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const src = fs.readFileSync(path.join(__dirname,"../js/history_tag_editor.js"),"utf8");
const load = import("data:text/javascript;base64,"+Buffer.from(src).toString("base64"));
const description=(tag,status="ok",extra={})=>({tag,status,top_group:"general",confidence:null,
    auto_sub_category:"body_features",current_override:null,...extra});

test("candidate acquisition is draft-only; only individual clicks become additions",async()=>{
    const {createHistoryTagDraft}=await load;
    const item={tags:"1girl long_hair blue_eyes",manual_tags:["manual_tag"],excluded_tags:["blue_eyes"],
        manual_revision:4,archived:true};
    const draft=createHistoryTagDraft(item,[
        description("1girl","exists_in_post",{top_group:"count"}),
        description("long_hair","exists_in_post"),description("blue_eyes","excluded_from_post"),
        description("manual_tag","exists_in_manual")
    ]);
    assert.deepEqual(draft.activeTags(),["1girl","long_hair","manual_tag"]);
    draft.merge([description("smile","ok",{confidence:.95}),description("background","low_confidence",{confidence:.2}),
        description("censored","blacklisted")],"WD14");
    assert.equal(draft.dirty(),false);
    assert.deepEqual(draft.payload().manual_tags,["manual_tag"]);
    assert.equal(draft.add("smile"),true);
    assert.equal(draft.add("background"),false);
    assert.equal(draft.add("censored"),false);
    assert.equal(draft.add("background",.1),true);
    // Raising the threshold after a click does not undo a staged addition.
    assert.deepEqual(draft.payload().manual_tags,["manual_tag","smile","background"]);
    assert.equal(draft.payload().expected_revision,4);
    assert.deepEqual(item.manual_tags,["manual_tag"]);
});

test("source exclusion, manual deletion, restoration and overrides remain separate",async()=>{
    const {createHistoryTagDraft}=await load;
    const draft=createHistoryTagDraft({tags:"long_hair 1girl",manual_tags:["flower"],excluded_tags:[],archived:true},[
        description("long_hair","exists_in_post"),description("1girl","exists_in_post",{top_group:"count"}),
        description("flower","exists_in_manual")
    ]);
    assert.equal(draft.setOverride("1girl","pose"),false);
    assert.equal(draft.setOverride("long_hair","pose"),true);
    assert.equal(draft.remove("long_hair"),true);
    assert.deepEqual(draft.payload().excluded_tags,["long_hair"]);
    assert.deepEqual(draft.payload().overrides,{});
    assert.equal(draft.remove("flower"),true);
    assert.deepEqual(draft.payload().manual_tags,[]);
    assert.equal(draft.add("long_hair"),true);
    assert.deepEqual(draft.payload().excluded_tags,[]);
    assert.deepEqual(draft.payload().overrides,{long_hair:"pose"});
    assert.equal(draft.setOverride("long_hair",null),true);
    assert.equal(draft.add("flower"),true);
    assert.equal(draft.dirty(),false);
});

test("unused preview preserves a zero-use archive creation flag until explicit save",async()=>{
    const {createHistoryTagDraft}=await load;
    const draft=createHistoryTagDraft({tags:"test",manual_tags:[],excluded_tags:[],archived:false,manual_revision:0},
        [description("test","exists_in_post")]);
    assert.equal(draft.dirty(),false);
    assert.equal(draft.payload().create_archive,true);
    assert.equal(draft.payload().expected_revision,0);
    draft.remove("test");
    assert.deepEqual(draft.payload().excluded_tags,["test"]);
});

test("image information opens the same editor from its action toolbar; editor is centered and chip-based",()=>{
    const browser=fs.readFileSync(path.join(__dirname,"../js/danbooru_browser.js"),"utf8");
    assert.match(browser,/class="db-tag-image-actions"/);
    assert.match(browser,/class="db-tag-edit"/);
    assert.match(browser,/edit\.onclick = \(\) => openHistoryTagEditor\(_tagOverlayPost\)/);
    assert.doesNotMatch(browser,/overlayContent\.prepend\(edit\)/);
    assert.match(src,/left:50%;top:50%;transform:translate\(-50%,-50%\)/);
    assert.doesNotMatch(src,/type\s*=\s*["']checkbox["']/);
});
