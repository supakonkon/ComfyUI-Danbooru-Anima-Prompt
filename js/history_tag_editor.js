// History metadata editor. All mutations are draft-only until the save request.
const GROUPS = {
    quality_meta:"品質・メタ", count:"人数", character:"キャラクター",
    series:"作品・シリーズ", artist:"絵師", general:"一般"
};
const CATEGORIES = {
    body_features:"身体特徴", clothing:"服装", pose:"ポーズ", expression:"表情",
    background:"背景", accessories:"アクセサリー", other:"その他"
};
const BLOCKED = new Set(["blacklisted", "rating", "invalid"]);
const normalized = value => String(value ?? "").normalize("NFKC").trim().toLowerCase()
    .replace(/\\([()_])/g, "$1").replace(/\s+/g, "_");
const sameSet = (a,b) => a.size === b.size && [...a].every(t => b.has(t));

export function createHistoryTagDraft(item, descriptions) {
    const original = new Set((Array.isArray(item.tags) ? item.tags : String(item.tags||"").split(/\s+/))
        .map(normalized).filter(Boolean));
    const initialManual = new Set((item.manual_tags||[]).map(normalized));
    const initialExcluded = new Set((item.excluded_tags||[]).map(normalized));
    const manual = new Set(initialManual), excluded = new Set(initialExcluded);
    const rows = new Map(), sources = new Map(), overrides = new Map();
    const addSource = (tag, source) => {
        if (!sources.has(tag)) sources.set(tag,new Set());
        sources.get(tag).add(source);
    };
    const merge = (incoming, source) => {
        for (const row of incoming||[]) {
            const tag = normalized(row.tag);
            if (!tag) continue;
            const prev = rows.get(tag);
            // Original and already registered descriptions remain authoritative
            // for category/status. Later sources can improve confidence.
            if (!prev) rows.set(tag,{...row,tag});
            else if (source !== "保存済み") {
                if (prev.confidence != null && (row.confidence == null || row.confidence > prev.confidence))
                    prev.confidence = row.confidence;
            }
            addSource(tag,source);
        }
    };
    merge(descriptions,"保存済み");
    const active = t => !excluded.has(t) && (original.has(t) || manual.has(t));
    const activeTags = () => [...new Set([...original,...manual])].filter(active);
    const canAdd = (t, threshold=0.35) => {
        if (active(t)) return false;
        if (original.has(t) || initialManual.has(t)) return true; // restore a prior local choice
        const row=rows.get(t);
        return !!row && !BLOCKED.has(row.status) && (row.confidence==null ||
            row.confidence>=threshold && row.confidence<=1);
    };
    const add = (t, threshold=0.35) => {
        if (!canAdd(t,threshold)) return false;
        const keepManual = !original.has(t) || initialManual.has(t);
        if (keepManual && !manual.has(t) && manual.size>=200) return false;
        excluded.delete(t);
        if (keepManual) manual.add(t);
        return true;
    };
    const remove = t => {
        if (!active(t)) return false;
        if (original.has(t)) excluded.add(t);
        manual.delete(t);
        addSource(t,"復元");
        return true;
    };
    const canOverride = t => active(t) && rows.get(t)?.top_group==="general" && !BLOCKED.has(rows.get(t)?.status);
    const setOverride = (tag, value) => {
        if (!canOverride(tag) || (value!==null && !Object.hasOwn(CATEGORIES,value))) return false;
        const initial=rows.get(tag)?.current_override||null;
        if (value===initial) overrides.delete(tag);
        else overrides.set(tag,value);
        return true;
    };
    const getOverride = tag => overrides.has(tag) ? overrides.get(tag) : rows.get(tag)?.current_override||null;
    const pendingOverrides = () => Object.fromEntries([...overrides].filter(([t])=>canOverride(t)));
    const payload = () => ({
        mode:"replace", expected_revision:item.manual_revision||0,
        manual_tags:[...manual].filter(t=>!excluded.has(t)), excluded_tags:[...excluded],
        overrides:pendingOverrides(), create_archive:item.archived===false
    });
    const dirty = () => !sameSet(manual,initialManual) || !sameSet(excluded,initialExcluded) ||
        Object.keys(pendingOverrides()).length>0;
    return {item,original,manual,excluded,rows,sources,merge,active,activeTags,canAdd,add,remove,
        canOverride,setOverride,getOverride,payload,dirty};
}

function installStyle() {
    if (document.getElementById("db-history-editor-style")) return;
    const style=document.createElement("style");
    style.id="db-history-editor-style";
    style.textContent=`
.db-he-panel{position:fixed!important;left:50%;top:50%;transform:translate(-50%,-50%);z-index:10030;
 width:min(1120px,calc(100vw - 32px));height:min(790px,calc(100dvh - 40px));max-height:calc(100vh - 32px);
 display:flex;flex-direction:column;box-sizing:border-box;overflow:hidden;
 color:var(--anima-ink-strong,#edf3fb);background:var(--anima-bg-deep,#141c2a);
 border:1px solid var(--anima-line,#455369);border-radius:14px;box-shadow:0 16px 64px #000b;
 font:14px/1.45 system-ui,sans-serif;outline:none;text-shadow:none}
.db-he-panel *{box-sizing:border-box}
.db-he-header{flex:none;display:flex;align-items:center;gap:12px;padding:12px 17px;cursor:move;
 border-bottom:1px solid var(--anima-line,#455369);background:var(--anima-well,#1e293a)}
.db-he-thumb{height:62px;width:62px;flex:none;object-fit:contain;background:#080e19;border-radius:7px}
.db-he-headtext{flex:1;min-width:0}
.db-he-title{font-size:19px;font-weight:700;line-height:1.25;margin:0 0 3px}
.db-he-subtitle,.db-he-note{color:var(--anima-mute,#aab8cf);font-size:12px}
.db-he-body{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);min-height:0;flex:1;overflow:hidden}
.db-he-side{display:flex;flex-direction:column;min-width:0;min-height:0;padding:15px;gap:10px}
.db-he-side+.db-he-side{border-left:1px solid var(--anima-line,#455369)}
.db-he-sectionhead{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.db-he-sectionhead h3{margin:0;font:700 15px/1.4 system-ui,sans-serif}
.db-he-count{font-size:12px;color:var(--anima-mute,#aab8cf)}
.db-he-scroll{min-height:0;flex:1;overflow:auto;padding:3px 4px 8px 0;scrollbar-gutter:stable}
.db-he-group{margin:0 0 15px}
.db-he-group-title{font-size:12px;color:var(--anima-mute,#aab8cf);margin:0 0 6px;font-weight:700}
.db-he-chips{display:flex;flex-wrap:wrap;align-items:flex-start;gap:6px}
.db-he-chip{display:inline-flex;max-width:100%;align-items:center;gap:0;border:1px solid var(--anima-line,#455369);
 border-radius:7px;background:var(--anima-well,#1e293a);overflow:hidden;color:var(--anima-ink-strong,#e7eef9)}
.db-he-chip.manual{border-color:var(--anima-accent-soft,#6bc9aa);background:color-mix(in srgb,var(--anima-accent-soft,#6bc9aa) 11%,var(--anima-well,#1e293a))}
.db-he-chip.candidate{border-color:color-mix(in srgb,var(--anima-accent-sky,#71b7f5) 55%,var(--anima-line,#455369))}
.db-he-chip.restore{border-style:dashed}
.db-he-chip button,.db-he-chip .db-he-taglabel{font:inherit;font-size:12px;line-height:1.45;color:inherit;text-align:left;
 border:0;background:transparent;min-width:0;padding:6px 8px;margin:0;overflow-wrap:anywhere}
.db-he-chip button{cursor:pointer}
.db-he-chip button:hover:not(:disabled){background:rgba(120,155,195,.20)}
.db-he-chip button:focus-visible,.db-he-btn:focus-visible{outline:2px solid var(--anima-accent-sky,#71b7f5);outline-offset:-2px}
.db-he-chip button:disabled{opacity:.5;cursor:default}
.db-he-chip .db-he-remove{border-left:1px solid var(--anima-line,#455369);flex:none;padding:6px 8px;color:#f6a5a5;font-weight:bold}
.db-he-chip .db-he-remove:hover{background:#682d36}
.db-he-chip .db-he-plus{color:var(--anima-accent-soft,#79dbbb);font-weight:bold;margin-right:4px}
.db-he-inline{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.db-he-input,.db-he-paste{font:inherit;font-size:13px;min-width:0;background:var(--anima-well,#202b3b);
 color:var(--anima-ink-strong,#eee);border:1px solid var(--anima-line,#455369);border-radius:6px;padding:8px}
.db-he-input{flex:1}.db-he-paste{width:100%;min-height:66px;max-height:130px;resize:vertical}
.db-he-btn{flex:none;font:600 12px/1.35 system-ui,sans-serif;padding:8px 12px;border-radius:7px;cursor:pointer;
 color:var(--anima-ink-strong,#e7eef9);background:var(--anima-well,#202b3b);border:1px solid var(--anima-line,#455369)}
.db-he-btn:hover:not(:disabled){border-color:var(--anima-accent-sky,#71b7f5);background:#344a64}
.db-he-btn:disabled{opacity:.45;cursor:default}
.db-he-btn.primary{background:#3265a6;border-color:#6da5e9;color:#fff;font-weight:700}
.db-he-btn.selected{border-color:var(--anima-accent-sky,#71b7f5);background:#253d59}
.db-he-sourcebar{display:flex;align-items:center;gap:5px;flex-wrap:wrap}
.db-he-sourcebar .db-he-btn{padding:5px 9px}
.db-he-suggestions{display:flex;flex-wrap:wrap;gap:5px;max-height:96px;overflow:auto}
.db-he-suggestions:empty{display:none}
.db-he-footer{display:flex;align-items:center;flex:none;gap:9px;padding:12px 16px;border-top:1px solid var(--anima-line,#455369);
 background:var(--anima-well,#1e293a)}
.db-he-status{flex:1;min-width:0;font-size:12px;color:var(--anima-mute,#aab8cf);overflow-wrap:anywhere}
.db-he-status.error{color:#f7a6a6}
.db-he-menu{position:fixed;z-index:10031;min-width:200px;max-width:calc(100vw - 24px);padding:8px;border-radius:9px;
 background:var(--anima-bg-deep,#141c2a);color:var(--anima-ink-strong,#e7eef9);border:1px solid var(--anima-line,#455369);
 box-shadow:0 8px 28px #0009;font:13px/1.4 system-ui,sans-serif}
.db-he-menu button{display:block;width:100%;text-align:left;margin:2px 0;padding:7px;border:0;border-radius:5px;background:transparent;color:inherit;cursor:pointer}
.db-he-menu button:hover,.db-he-menu button.selected{background:var(--anima-well,#263850)}
@media(max-width:760px){.db-he-panel{width:calc(100vw - 16px);height:calc(100dvh - 16px)}
 .db-he-body{grid-template-columns:1fr;overflow:auto}
 .db-he-side{min-height:300px}.db-he-side+.db-he-side{border-left:0;border-top:1px solid var(--anima-line,#455369)}
 .db-he-scroll{max-height:42vh;flex:none}.db-he-header{padding:9px}.db-he-thumb{width:48px;height:48px}}
`;
    document.head.append(style);
}

function el(tag, cls, text) {
    const node=document.createElement(tag);
    if(cls)node.className=cls;
    if(text!=null)node.textContent=text;
    return node;
}

let activeEditor = null;

// Modeless, centered, draggable, with only one draft at a time across browser nodes.
export function openHistoryTagEditor({post, imageUrl, labelFor, request, lookup, onSaved}) {
    const pid=Number(post.id);
    if(activeEditor) {
        if(activeEditor.pid===pid){activeEditor.focus();return null;}
        if(!activeEditor.close())return null;
    }
    installStyle();
    const panel=el("div","db-he-panel");
    panel.setAttribute("role","dialog");
    panel.setAttribute("aria-label","画像のタグ編集");
    panel.tabIndex=-1;
    let draft=null, busy=false, detached=false, menu=null, timer=null, lookupSeq=0, sourceFilter="すべて";
    let message="", error=false;
    const header=el("div","db-he-header"), headText=el("div","db-he-headtext");
    const title=el("h2","db-he-title","タグ編集  ·  #" + pid);
    const subTitle=el("div","db-he-subtitle","履歴を確認中…");
    headText.append(title,subTitle);
    const thumb=el("img","db-he-thumb");
    thumb.src=imageUrl||"";thumb.alt="編集中の画像";
    if(!imageUrl)thumb.hidden=true;
    const closeBtn=el("button","db-he-btn","×");
    closeBtn.type="button";closeBtn.title="閉じる";closeBtn.setAttribute("aria-label","閉じる");
    header.append(thumb,headText,closeBtn);
    const body=el("div","db-he-body"), left=el("section","db-he-side"), right=el("section","db-he-side");
    const leftHead=el("div","db-he-sectionhead"), leftCount=el("span","db-he-count");
    leftHead.append(el("h3",null,"現在のタグ"),leftCount);
    const leftNote=el("div","db-he-note","×で除外・削除。一般タグをクリックすると取り扱いを変更できます。");
    const current=el("div","db-he-scroll");
    left.append(leftHead,leftNote,current);

    const rightHead=el("div","db-he-sectionhead"), rightCount=el("span","db-he-count");
    const btn=(text,fn,primary=false)=>{
        const b=el("button","db-he-btn"+(primary?" primary":""),text);b.type="button";b.onclick=fn;return b;
    };
    const danbooru=btn("Danbooru のタグを取得",()=>fetchCandidates("danbooru"));
    rightHead.append(el("h3",null,"追加候補"),danbooru);
    const input=el("input","db-he-input");input.type="text";input.placeholder="タグ名・日本語で検索 / オリジナル語";
    const add=btn("＋追加",()=>addText(input.value,true));
    const inputRow=el("div","db-he-inline");inputRow.append(input,add);
    const suggestionBox=el("div","db-he-suggestions");
    const paste=el("textarea","db-he-paste");paste.placeholder="WD14 / Tag Extractor の出力を貼り付け";
    const parse=btn("候補に展開",()=>fetchCandidates("WD14"));
    const threshold=el("input");threshold.type="range";threshold.min="0";threshold.max="1";threshold.step=".05";threshold.value=".35";
    threshold.setAttribute("aria-label","候補の最小信頼度");
    const thresholdLabel=el("span","db-he-note","信頼度 35%");
    const controls=el("div","db-he-inline");controls.append(parse,thresholdLabel,threshold);
    const filters=el("div","db-he-sourcebar");
    const candidates=el("div","db-he-scroll");
    const candidateNote=el("div","db-he-note","候補をクリックしたタグだけが左側へ追加されます。");
    right.append(rightHead,inputRow,suggestionBox,paste,controls,filters,candidateNote,rightCount,candidates);
    body.append(left,right);
    const footer=el("div","db-he-footer"), status=el("div","db-he-status");status.setAttribute("role","status");
    const cancel=btn("キャンセル",()=>close());
    const save=btn("保存",()=>saveDraft(),true);
    footer.append(status,cancel,save);
    panel.append(header,body,footer);
    document.body.append(panel);
    panel.focus();

    function destroy(){
        if(detached)return;
        detached=true;clearTimeout(timer);closeMenu();panel.remove();
        window.removeEventListener("resize",clampPanel);
        document.removeEventListener("pointerdown",outsideMenu,true);
        if(activeEditor===handle)activeEditor=null;
    }
    function close(force=false){
        if(busy && !force)return false;
        if(!force && draft?.dirty() && !window.confirm("未保存のタグ変更を破棄しますか？"))return false;
        destroy();return true;
    }
    const handle={pid,close,focus:()=>panel.focus(),destroy};
    activeEditor=handle;
    closeBtn.onclick=()=>close();
    panel.addEventListener("keydown",e=>{
        if(e.key==="Escape"){e.stopPropagation();if(menu)closeMenu();else close();}
    });
    // Explicit viewport-relative positioning avoids native dialog/global CSS offsets.
    let dragged=false;
    function clampPanel(){
        if(!dragged)return;
        const r=panel.getBoundingClientRect();
        panel.style.left=Math.max(8,Math.min(r.left,window.innerWidth-r.width-8))+"px";
        panel.style.top=Math.max(8,Math.min(r.top,window.innerHeight-r.height-8))+"px";
    }
    window.addEventListener("resize",clampPanel);
    header.addEventListener("pointerdown",e=>{
        if(e.button!==0||e.target.closest("button"))return;
        closeMenu();
        const r=panel.getBoundingClientRect(), dx=e.clientX-r.left,dy=e.clientY-r.top;
        panel.style.transform="none";panel.style.left=r.left+"px";panel.style.top=r.top+"px";dragged=true;
        header.setPointerCapture(e.pointerId);
        const move=ev=>{
            panel.style.left=Math.max(8,Math.min(ev.clientX-dx,window.innerWidth-panel.offsetWidth-8))+"px";
            panel.style.top=Math.max(8,Math.min(ev.clientY-dy,window.innerHeight-panel.offsetHeight-8))+"px";
        };
        const end=()=>{header.removeEventListener("pointermove",move);header.removeEventListener("pointerup",end);header.removeEventListener("pointercancel",end);};
        header.addEventListener("pointermove",move);header.addEventListener("pointerup",end);header.addEventListener("pointercancel",end);
    });

    function setMessage(text="",isError=false){message=text;error=isError;renderStatus();}
    const thresholdValue=()=>Number(threshold.value);
    function renderStatus(){
        status.classList.toggle("error",error);
        status.textContent=message || (draft?.dirty()?"未保存の変更があります。":"変更はまだありません。");
        save.disabled=busy||!draft||(!draft.dirty()&&draft.item.archived!==false);
        add.disabled=parse.disabled=danbooru.disabled=busy||!draft;
        cancel.disabled=closeBtn.disabled=busy;
    }
    function tooltip(tag,row,action){
        const auto=CATEGORIES[row?.auto_sub_category]||"未分類";
        const override=draft.getOverride(tag);
        return [tag,row?.top_group==="general"?
            (override?"指定: "+CATEGORIES[override]+" / 自動: "+auto:"自動: "+auto):
            GROUPS[row?.top_group]||"一般",row?.is_danbooru?"Danbooru 辞書":"オリジナル",
            row?.confidence!=null?"信頼度 "+Math.round(row.confidence*100)+"%":"",
            row?.status==="blacklisted"?"出力ブラックリスト対象":"",
            action].filter(Boolean).join("\n");
    }
    const display=tag=>labelFor(tag)||tag;
    const wrapChapter=(root,label,tags,make)=>{
        if(!tags.length)return;
        const section=el("div","db-he-group"), chips=el("div","db-he-chips");
        section.append(el("h4","db-he-group-title",label),chips);
        for(const tag of tags)chips.append(make(tag));
        root.append(section);
    };
    function closeMenu(){if(menu){menu.remove();menu=null;}}
    function outsideMenu(e){if(menu&&!menu.contains(e.target))closeMenu();}
    document.addEventListener("pointerdown",outsideMenu,true);
    function overrideMenu(tag,anchor){
        closeMenu();
        if(!draft.canOverride(tag)||busy)return;
        const row=draft.rows.get(tag);
        menu=el("div","db-he-menu");
        menu.setAttribute("role","menu");
        menu.append(el("div","db-he-note",tag));
        const auto=CATEGORIES[row.auto_sub_category]||"未分類";
        for(const [key,label] of [[null,"指定なし（自動: "+auto+"）"],...Object.entries(CATEGORIES)]){
            const b=el("button",draft.getOverride(tag)===key?"selected":"",label);b.type="button";
            b.setAttribute("role","menuitem");
            b.onclick=()=>{draft.setOverride(tag,key);closeMenu();message="";error=false;render();};
            menu.append(b);
        }
        document.body.append(menu);
        const r=anchor.getBoundingClientRect(),m=menu.getBoundingClientRect();
        menu.style.left=Math.max(8,Math.min(r.left,innerWidth-m.width-8))+"px";
        menu.style.top=Math.max(8,Math.min(r.bottom+4,innerHeight-m.height-8))+"px";
        menu.querySelector("button")?.focus();
    }
    function tagChip(tag){
        const row=draft.rows.get(tag);
        const chip=el("span","db-he-chip"+(!draft.original.has(tag)?" manual":""));
        const classifier=draft.canOverride(tag);
        const main=el(classifier?"button":"span","db-he-taglabel",display(tag));
        main.title=tooltip(tag,row,classifier?"クリックで取り扱い変更":"");
        if(classifier){main.type="button";main.onclick=()=>overrideMenu(tag,main);}
        const remove=el("button","db-he-remove","×");remove.type="button";
        remove.title=(draft.original.has(tag)?"原本タグを除外":"追加タグを削除")+" : "+tag;
        remove.setAttribute("aria-label",remove.title);
        remove.disabled=busy;
        remove.onclick=()=>{draft.remove(tag);message="";error=false;render();};
        chip.append(main,remove);
        return chip;
    }
    function candidateChip(tag){
        const row=draft.rows.get(tag);
        const restore=draft.original.has(tag)||draft.excluded.has(tag)||draft.sources.get(tag)?.has("復元");
        const chip=el("span","db-he-chip candidate"+(restore?" restore":""));
        const b=el("button",null);b.type="button";
        b.append(el("span","db-he-plus",restore?"↶":"+"),document.createTextNode(display(tag)));
        b.title=tooltip(tag,row,restore?"クリックで復元":"クリックで追加");
        b.disabled=busy||!draft.canAdd(tag,thresholdValue());
        b.onclick=()=>{if(!draft.add(tag,thresholdValue())){setMessage("追加タグは最大200件です。",true);return;}message="";error=false;render();};
        chip.append(b);
        return chip;
    }
    function render(){
        if(!draft||detached){renderStatus();return;}
        closeMenu();
        const currentScroll=current.scrollTop,candidateScroll=candidates.scrollTop;
        current.replaceChildren();candidates.replaceChildren();filters.replaceChildren();
        const tags=draft.activeTags();
        leftCount.textContent=tags.length+" 件  ·  追加 "+draft.manual.size+" / 200  ·  除外 "+draft.excluded.size;
        const additions=tags.filter(t=>!draft.original.has(t));
        wrapChapter(current,"追加タグ",additions,tagChip);
        if(!additions.length)current.append(el("p","db-he-note","追加タグなし"));
        for(const [key,label] of Object.entries(GROUPS)){
            const sectionTags=tags.filter(t=>draft.original.has(t)&&(draft.rows.get(t)?.top_group||"general")===key);
            wrapChapter(current,label,sectionTags,tagChip);
        }
        if(!tags.length)current.append(el("p","db-he-note","有効なタグがありません。右側からタグを追加できます。"));
        const pool=[...draft.rows.keys()].filter(t=>!draft.active(t));
        const isRestore=t=>draft.original.has(t)||draft.excluded.has(t)||draft.sources.get(t)?.has("復元");
        const sourceNames=["すべて","復元","Danbooru","WD14","手入力"];
        for(const name of sourceNames){
            const b=btn(name,()=>{sourceFilter=name;candidates.scrollTop=0;render();});
            if(name===sourceFilter)b.classList.add("selected");
            b.setAttribute("aria-pressed",String(name===sourceFilter));filters.append(b);
        }
        const available=pool.filter(t=>draft.canAdd(t,thresholdValue()));
        const visible=available.filter(t=>sourceFilter==="すべて"||
            (sourceFilter==="復元"?isRestore(t):draft.sources.get(t)?.has(sourceFilter)));
        const restores=visible.filter(isRestore), newTags=visible.filter(t=>!isRestore(t));
        wrapChapter(candidates,"除外・削除したタグ（復元）",restores,candidateChip);
        wrapChapter(candidates,"クリックで追加",newTags,candidateChip);
        if(!visible.length)candidates.append(el("p","db-he-note","候補はありません。Danbooru の取得、貼り付け、またはタグ検索から追加できます。"));
        const blocked=pool.filter(t=>BLOCKED.has(draft.rows.get(t)?.status)&&!draft.canAdd(t,thresholdValue())).length;
        const below=pool.filter(t=>!BLOCKED.has(draft.rows.get(t)?.status)&&!draft.canAdd(t,thresholdValue())).length;
        rightCount.textContent=visible.length+" 件"+(below?" · 低信頼度 "+below+" 件":"")+(blocked?" · 除外 "+blocked+" 件":"");
        thresholdLabel.textContent="信頼度 "+Math.round(thresholdValue()*100)+"%";
        current.scrollTop=currentScroll;candidates.scrollTop=candidateScroll;
        renderStatus();
    }
    async function withBusy(fn){
        if(busy||detached)return;
        busy=true;render();
        try{await fn();}catch(e){if(!detached)setMessage(e.message||String(e),true);}
        finally{busy=false;if(!detached)render();}
    }
    async function fetchCandidates(source){
        if(!draft)return;
        if(source==="WD14"&&!paste.value.trim())return setMessage("タグ出力を貼り付けてください。",true);
        await withBusy(async()=>{
            setMessage("候補を取得中…");
            const data=await request("/parse_tags",{
                source:source==="danbooru"?"danbooru":"paste",text:source==="WD14"?paste.value:"",
                min_confidence:0,allow_unarchived:true
            });
            if(detached)return;
            const name=source==="danbooru"?"Danbooru":"WD14";
            draft.merge(data.tags,name);sourceFilter=name;candidates.scrollTop=0;
            setMessage(data.tags.length+" 件を取得しました。追加したいタグをクリックしてください。");
        });
    }
    async function addText(text,direct){
        if(!draft||!String(text||"").trim())return;
        await withBusy(async()=>{
            const data=await request("/parse_tags",{text,single:true,min_confidence:0,allow_unarchived:true});
            if(detached)return;
            draft.merge(data.tags,"手入力");sourceFilter="すべて";
            const row=data.tags[0],tag=row?.tag;
            if(tag&&draft.active(tag))setMessage("既に追加されています: "+tag);
            else if(tag&&direct&&draft.add(tag,thresholdValue())){input.value="";suggestionBox.replaceChildren();setMessage("");}
            else setMessage("追加できません。除外対象・無効タグ・登録上限を確認してください。",true);
        });
    }
    input.addEventListener("keydown",e=>{if(e.key==="Enter"){e.preventDefault();addText(input.value,true);}});
    input.addEventListener("input",()=>{
        clearTimeout(timer);const seq=++lookupSeq,query=input.value.trim();suggestionBox.replaceChildren();
        if(query.length<2)return;
        timer=setTimeout(async()=>{
            try{
                const data=await lookup(query);
                if(detached||seq!==lookupSeq)return;
                for(const item of data.tags||[]){
                    const b=btn(labelFor(item.tag,item.cn)||item.tag,()=>addText(item.tag,true));
                    b.title=item.tag;suggestionBox.append(b);
                }
            }catch(e){/* local search is supplemental; manual input remains usable */}
        },180);
    });
    threshold.oninput=()=>render();

    async function saveDraft(){
        if(!draft||busy)return;
        const payload=draft.payload();
        await withBusy(async()=>{
            setMessage("NAS に保存中…");
            const data=await request("/tags",payload);
            if(detached)return;
            try{onSaved(data.item,payload.overrides);}finally{destroy();}
        });
    }
    withBusy(async()=>{
        setMessage("タグを読み込み中…");
        const data=await request("/parse_tags",{include_existing:true,allow_unarchived:true});
        if(detached)return;
        draft=createHistoryTagDraft(data.item,data.tags);
        subTitle.textContent=data.item.archived?(data.item.use_count?"使用 "+data.item.use_count+" 回 · 履歴に保存済み":"未使用 · 履歴に保存済み"):
            "未使用 · 保存すると履歴を作成します";
        setMessage("");
    });
    return handle;
}
