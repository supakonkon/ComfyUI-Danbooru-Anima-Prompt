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
    assert.equal(draft.add("censored"),true);
    assert.equal(draft.add("background",.1),true);
    // Raising the threshold after a click does not undo a staged addition.
    assert.deepEqual(draft.payload().manual_tags,["manual_tag","smile","censored","background"]);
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
    assert.match(src,/check\.type="checkbox"/);
    assert.match(src,/right\.append\(candidatePane,splitter\(right,true,[^\n]+,preview\)/);
    assert.doesNotMatch(src,/sourceFilter|WD14.*貼り付け/);
    assert.match(src,/imageSources\(item\)/);
    assert.match(browser,/repair_original/);
});

test("classification keys, unused projection and blacklist registration remain independent",async()=>{
    const {createHistoryTagDraft,unusedReason,GROUPS,CATEGORIES}=await load;
    assert.deepEqual(GROUPS,["quality_meta","count","character","series","artist","general"]);
    assert.deepEqual(CATEGORIES,["body_features","clothing","pose","expression","background","accessories","other"]);
    const draft=createHistoryTagDraft({tags:"1girl highres long_hair blush",manual_tags:[],excluded_tags:[],archived:true},[
        description("1girl","exists_in_post",{top_group:"count"}),
        description("highres","exists_in_post",{top_group:"quality_meta"}),
        description("long_hair","exists_in_post"),
        description("blush","exists_in_post",{auto_sub_category:"expression"}),
        description("censored","blacklisted",{auto_sub_category:null,is_blacklisted:true}),
        description("unknown","ok",{auto_sub_category:null})
    ]);
    const slot1=new Set(["quality_meta","count","pose","expression","background","other","unclassified"]);
    assert.equal(unusedReason(draft,"long_hair",slot1),"未使用");
    assert.equal(unusedReason(draft,"highres",slot1),"");
    assert.equal(unusedReason(draft,"blush",slot1),"");
    assert.equal(draft.add("censored"),true);
    assert.equal(unusedReason(draft,"censored",slot1),"Blacklist");
    assert.equal(draft.add("unknown"),true);
    assert.equal(draft.categoryFor("unknown"),"other");
    assert.deepEqual(draft.payload().overrides,{censored:"other",unknown:"other"});
    assert.equal(draft.canOverride("censored"),true);
    assert.equal(draft.setOverride("long_hair","pose"),true);
    assert.equal(unusedReason(draft,"long_hair",slot1),"");
    assert.equal(draft.setOverride("long_hair","body_features"),true);
    assert.equal(Object.hasOwn(draft.payload().overrides,"long_hair"),false);
    assert.equal(draft.remove("long_hair"),true);
    assert.equal(unusedReason(draft,"long_hair",slot1),"Excluded");
    assert.equal(draft.add("long_hair"),true);
    assert.equal(draft.categoryFor("long_hair"),"body_features");
});

test("verified Anima-booru profile and compact identity metadata are independent",async()=>{
    const {DEFAULT_USAGE,identityGroups,createHistoryTagDraft,unusedReason}=await load;
    assert.deepEqual(DEFAULT_USAGE,["count","pose","expression","background","other"]);
    const specs=[["1girl","count"],["highres","quality_meta"],["series_a","series"],["series_b","series"],
        ["chara_a","character"],["chara_b","character"],["artist_a","artist"],
        ["body","body_features"],["dress","clothing"],["bow","accessories"],
        ["standing","pose"],["smile","expression"],["sky","background"],["composition","other"]];
    const draft=createHistoryTagDraft({tags:specs.map(r=>r[0]).join(" "),archived:true},
        specs.map(([tag,group])=>description(tag,"exists_in_post",{
            top_group:["count","quality_meta","series","character","artist"].includes(group)?group:"general",
            auto_sub_category:group})));
    assert.deepEqual(identityGroups(draft),[["series_a","series_b"],["chara_a","chara_b"],["artist_a"]]);
    for(const [tag,group] of specs)assert.equal(unusedReason(draft,tag),DEFAULT_USAGE.includes(group)?"":"未使用");
    draft.remove("series_a");
    assert.deepEqual(identityGroups(draft),[["series_b"],["chara_a","chara_b"],["artist_a"]]);
});

test("typing search publishes dictionary results before optional semantic supplement",()=>{
    assert.match(src,/const data=await lookup\(q,false\);[\s\S]*?searchLoading=false;[\s\S]*?render\(\);[\s\S]*?lookup\(q,true\)/);
    const browser=fs.readFileSync(path.join(__dirname,"../js/danbooru_browser.js"),"utf8");
    assert.match(browser,/history_search_tags[\s\S]*?local_tags/);
});

test("blacklist stages a global setting without deleting the source tag",async()=>{
    const {createHistoryTagDraft,unusedReason}=await load;
    const draft=createHistoryTagDraft({tags:"blush",archived:true},[
        description("blush","exists_in_post",{auto_sub_category:"expression"})
    ]);
    assert.equal(draft.toggleBlacklist("blush"),true);
    assert.equal(draft.dirty(),true);
    assert.equal(unusedReason(draft,"blush"),"Blacklist");
    assert.deepEqual(draft.payload().blacklist_add,["blush"]);
    assert.deepEqual(draft.payload().excluded_tags,[]);
    assert.equal(draft.toggleBlacklist("blush"),true);
    assert.equal(draft.dirty(),false);
});


test("user blacklist removal is staged, mandatory exclusion survives",async()=>{
    const {createHistoryTagDraft}=await load;
    const draft=createHistoryTagDraft({tags:"blush censored",archived:true},[
        description("blush","blacklisted",{is_user_blacklisted:true,is_blacklisted:true}),
        description("censored","blacklisted",{is_mandatory_blacklisted:true,is_blacklisted:true})
    ]);
    assert.equal(draft.toggleBlacklist("censored"),false);
    assert.equal(draft.toggleBlacklist("blush"),true);
    assert.equal(draft.isBlacklisted("blush"),false);
    assert.deepEqual(draft.payload().blacklist_remove,["blush"]);
    assert.deepEqual(draft.payload().excluded_tags,[]);
    assert.equal(draft.toggleBlacklist("blush"),true);
    assert.equal(draft.dirty(),false);
});

test("a literal custom tag is registered from search without dictionary hits or an early save",async()=>{
    const {createHistoryTagDraft,manualTagFromQuery,registerManualTag}=await load;
    const item={tags:"1girl",manual_tags:[],archived:true,manual_revision:7};
    const draft=createHistoryTagDraft(item,[description("1girl","exists_in_post",{top_group:"count"})]);
    assert.equal(manualTagFromQuery("  My Custom Tag \\(OC\\) "), "my_custom_tag_(oc)");
    for(const invalid of ["","rating:explicit","tag_a,tag_b","tag_a;tag_b","x".repeat(257)])
        assert.equal(manualTagFromQuery(invalid),null);
    const requested=[];
    const request=async(path,body)=>{
        requested.push([path,body]);
        return {tags:[description(body.text,"ok",{is_danbooru:false,auto_sub_category:null})]};
    };
    assert.equal(await registerManualTag(draft,"My Custom Tag \\(OC\\)",request),true);
    assert.deepEqual(requested,[["/parse_tags",{source:"paste",text:"my_custom_tag_(oc)",single:true,min_confidence:0,allow_unarchived:true}]]);
    assert.deepEqual(draft.payload().manual_tags,["my_custom_tag_(oc)"]);
    assert.deepEqual(draft.payload().overrides,{"my_custom_tag_(oc)":"other"});
    assert.deepEqual(item.manual_tags,[]);
    assert.equal(draft.payload().expected_revision,7);
    assert.equal(await registerManualTag(draft,"My Custom Tag \\(OC\\)",request),false);
    assert.equal(requested.length,1);
    await assert.rejects(registerManualTag(draft,"bad_tag",async()=>({tags:[description("different_tag")]})),/タグ名/);
    assert.deepEqual(draft.payload().manual_tags,["my_custom_tag_(oc)"]);
    assert.match(src,/自作タグとして登録:[^\n]+withBusy/);
});

test("WD14 threshold defaults to 10%, but dictionary and Danbooru candidates are not gated by model score",async()=>{
    const {createHistoryTagDraft,candidateThreshold,DEFAULT_WD14_THRESHOLD}=await load;
    assert.equal(DEFAULT_WD14_THRESHOLD,.10);
    const draft=createHistoryTagDraft({tags:"",manual_tags:[],archived:true},[]);
    draft.merge([description("embarrassed","ok",{confidence:.03,auto_sub_category:"expression"}),
                 description("from_above","ok",{confidence:.09,auto_sub_category:"pose"}),
                 description("smile","ok",{confidence:.15,auto_sub_category:"expression"})],"WD14");
    const hits=new Set();
    const threshold=t=>candidateThreshold(draft,t,hits,DEFAULT_WD14_THRESHOLD);
    assert.equal(draft.canAdd("embarrassed",threshold("embarrassed")),false);
    assert.equal(draft.canAdd("from_above",threshold("from_above")),false);
    assert.equal(draft.canAdd("smile",threshold("smile")),true);
    draft.merge([description("embarrassed","ok",{confidence:null,auto_sub_category:"expression"})],"検索");
    hits.add("embarrassed");
    assert.equal(draft.rows.get("embarrassed").confidence,.03);
    assert.equal(draft.add("embarrassed",threshold("embarrassed")),true);
    draft.merge([description("from_above","ok",{confidence:null,auto_sub_category:"pose"})],"Danbooru");
    assert.equal(draft.add("from_above",threshold("from_above")),true);
    assert.deepEqual(draft.payload().manual_tags,["embarrassed","from_above"]);
    assert.match(src,/threshold\.value=String\(DEFAULT_WD14_THRESHOLD\)/);
    assert.match(src,/await ensureSemantic\(\)/);
});
