// History editor: source data, local registration, classification and output
// eligibility are separate. Only Save commits tag/mapping changes.
export const GROUPS = ["quality_meta","count","character","series","artist","general"];
export const CATEGORIES = ["body_features","clothing","pose","expression","background","accessories","other"];
// Anima-booru's verified prompt path: Browser count -> Converter;
 // general -> classifier pose/expression/background/other -> concat -> Converter.
 // Identity is metadata, not part of this composition prompt; fusion slots
 // are a separate execution concern and must not change this editing profile.
export const DEFAULT_USAGE = ["count","pose","expression","background","other"];
export const DEFAULT_WD14_THRESHOLD = 0.10;
// An explicit dictionary search is not a model prediction; a low WD14 score must not hide it.
export function candidateThreshold(draft, tag, searchHits, threshold){
    return searchHits.has(tag)||draft.sources.get(tag)?.has("Danbooru") ? 0 : threshold;
}
export const IDENTITY_GROUPS = ["series","character","artist"];
export function identityGroups(draft){
    return IDENTITY_GROUPS.map(key=>draft.activeTags().filter(tag=>draft.categoryFor(tag)===key));
}
const INVALID = new Set(["rating","invalid"]);
const normalized = value => String(value ?? "").normalize("NFKC").trim().toLowerCase()
    .replace(/\\([()_])/g,"$1").replace(/\s+/g,"_");
const sameSet = (a,b) => a.size===b.size && [...a].every(t=>b.has(t));
// The dictionary is an autocomplete source, not a registration whitelist.
export function manualTagFromQuery(value){
    const tag=normalized(value);
    return tag&&[...tag].length<=256&&!/[,;、\s\x00-\x1f\x7f]/u.test(tag)&&!tag.startsWith("rating:")?tag:null;
}

export async function registerManualTag(draft, value, request){
    const tag=manualTagFromQuery(value);
    if(!tag||draft.active(tag))return false;
    const data=await request("/parse_tags",{source:"paste",text:tag,single:true,min_confidence:0,allow_unarchived:true});
    const row=(data.tags||[]).find(r=>normalized(r.tag)===tag);
    if(!row||INVALID.has(row.status))throw Error("タグ名を確認してください。");
    // Only the explicit Add click stages this row; the archive/config remain untouched until Save.
    draft.merge([row],"手入力");
    return draft.add(tag,0);
}


export function createHistoryTagDraft(item, descriptions) {
    const original=new Set((Array.isArray(item.tags)?item.tags:String(item.tags||"").split(/\s+/)).map(normalized).filter(Boolean));
    const initialManual=new Set((item.manual_tags||[]).map(normalized));
    const initialExcluded=new Set((item.excluded_tags||[]).map(normalized));
    const manual=new Set(initialManual), excluded=new Set(initialExcluded), blacklistAdd=new Set(), blacklistRemove=new Set();
    const rows=new Map(), sources=new Map(), overrides=new Map();
    function addSource(tag, source) {
        if(!sources.has(tag))sources.set(tag,new Set());
        sources.get(tag).add(source);
    }
    function merge(incoming, source) {
        for(const row of incoming||[]){
            const tag=normalized(row.tag);
            if(!tag)continue;
            const previous=rows.get(tag);
            if(!previous)rows.set(tag,{...row,tag});
            else if(source!=="保存済み"){
                if(row.confidence!=null&&(previous.confidence==null||row.confidence>previous.confidence))
                    previous.confidence=row.confidence;
                // A fresh backend description can reflect a changed blacklist.
                previous.is_blacklisted=row.is_blacklisted??(row.status==="blacklisted");
                previous.is_user_blacklisted=row.is_user_blacklisted??previous.is_user_blacklisted;
                previous.is_mandatory_blacklisted=row.is_mandatory_blacklisted??previous.is_mandatory_blacklisted;
            }
            addSource(tag,source);
        }
    }
    merge(descriptions,"保存済み");
    const active=t=>!excluded.has(t)&&(original.has(t)||manual.has(t));
    const activeTags=()=>[...new Set([...original,...manual])].filter(active);
    const allRegistered=()=>[...new Set([...original,...manual,...excluded])];
    const canAdd=(tag, threshold=.35)=>{
        if(active(tag))return false;
        if(original.has(tag)||initialManual.has(tag)||excluded.has(tag))return true;
        const row=rows.get(tag);
        return !!row&&!INVALID.has(row.status)&&(row.confidence==null||
            row.confidence>=threshold&&row.confidence<=1);
    };
    const add=(tag,threshold=.35)=>{
        if(!canAdd(tag,threshold))return false;
        const keepManual=!original.has(tag)||initialManual.has(tag);
        if(keepManual&&!manual.has(tag)&&manual.size>=200)return false;
        excluded.delete(tag);
        if(keepManual)manual.add(tag);
        return true;
    };
    const remove=tag=>{
        if(!active(tag))return false;
        if(original.has(tag))excluded.add(tag);
        manual.delete(tag);
        addSource(tag,"復元");
        return true;
    };
    const canOverride=tag=>active(tag)&&rows.get(tag)?.top_group==="general"&&!INVALID.has(rows.get(tag)?.status);
    const autoOther=tag=>manual.has(tag)&&!initialManual.has(tag)&&!original.has(tag)&&
        rows.get(tag)?.top_group==="general"&&!rows.get(tag)?.auto_sub_category&&!rows.get(tag)?.current_override;
    const setOverride=(tag,value)=>{
        if(!canOverride(tag)||(value!==null&&!CATEGORIES.includes(value)))return false;
        const row=rows.get(tag), initial=row.current_override||null;
        // Matching the automatic classifier means no redundant JSON entry.
        const desired=value===row.auto_sub_category?null:value;
        if(desired===initial)overrides.delete(tag);
        else overrides.set(tag,desired);
        return true;
    };
    const getOverride=tag=>overrides.has(tag)?overrides.get(tag):
        rows.get(tag)?.current_override||(autoOther(tag)?"other":null);
    const categoryFor=tag=>{
        const row=rows.get(tag), top=row?.top_group||"general";
        return top==="general"?(getOverride(tag)||row?.auto_sub_category||"unclassified"):top;
    };
    const isAlreadyBlacklisted=tag=>!!(rows.get(tag)?.is_blacklisted??(rows.get(tag)?.status==="blacklisted"));
    const isUserBlacklisted=tag=>!!rows.get(tag)?.is_user_blacklisted;
    const isMandatoryBlacklisted=tag=>!!rows.get(tag)?.is_mandatory_blacklisted||
        (isAlreadyBlacklisted(tag)&&!isUserBlacklisted(tag));
    const isBlacklisted=tag=>isMandatoryBlacklisted(tag)||blacklistAdd.has(tag)||
        (isUserBlacklisted(tag)&&!blacklistRemove.has(tag));
    const canToggleBlacklist=tag=>blacklistAdd.has(tag)||blacklistRemove.has(tag)||
        isUserBlacklisted(tag)||(active(tag)&&!isMandatoryBlacklisted(tag)&&!INVALID.has(rows.get(tag)?.status));
    const toggleBlacklist=tag=>{
        if(blacklistAdd.delete(tag)||blacklistRemove.delete(tag))return true;
        if(isUserBlacklisted(tag)){blacklistRemove.add(tag);return true;}
        if(!canToggleBlacklist(tag))return false;
        blacklistAdd.add(tag);return true;
    };
    const pendingOverrides=()=>{
        const result=Object.fromEntries([...overrides].filter(([t])=>canOverride(t)));
        for(const t of activeTags())if(autoOther(t)&&!Object.hasOwn(result,t))result[t]="other";
        return result;
    };
    const payload=()=>({mode:"replace",expected_revision:item.manual_revision||0,
        manual_tags:[...manual].filter(t=>!excluded.has(t)),excluded_tags:[...excluded],
        overrides:pendingOverrides(),blacklist_add:[...blacklistAdd].filter(active),blacklist_remove:[...blacklistRemove],create_archive:item.archived===false});
    const dirty=()=>!sameSet(manual,initialManual)||!sameSet(excluded,initialExcluded)||Object.keys(pendingOverrides()).length>0||[...blacklistAdd].some(active)||blacklistRemove.size>0;
    return {item,original,manual,excluded,rows,sources,merge,active,activeTags,allRegistered,canAdd,add,remove,
        canOverride,setOverride,getOverride,categoryFor,isBlacklisted,isAlreadyBlacklisted,isUserBlacklisted,isMandatoryBlacklisted,canToggleBlacklist,blacklistAdd,blacklistRemove,toggleBlacklist,payload,dirty};
}

export function unusedReason(draft,tag,enabledCategories=new Set(DEFAULT_USAGE)){
    if(draft.excluded.has(tag))return "Excluded";
    if(draft.isBlacklisted(tag))return "Blacklist";
    const key=draft.categoryFor(tag);
    if(key==="unclassified"&&(!enabledCategories||!enabledCategories.has(key)))return "未分類";
    if(enabledCategories&&!enabledCategories.has(key))return "未使用";
    return "";
}

const PREFERENCES="anima.historyTagEditor.display.v4";
const readPreferences=()=>{
    try{
        const stored=JSON.parse(localStorage.getItem(PREFERENCES)||"{}");
        return {japanese:stored.japanese!==false,category:stored.category!==false,hideUnused:stored.hideUnused!==false};
    }catch{return {japanese:true,category:true,hideUnused:true};}
};
function installStyle(){
    if(document.getElementById("db-history-editor-style"))return;
    const style=document.createElement("style");style.id="db-history-editor-style";
    style.textContent=`
.db-he-panel{position:fixed!important;left:50%;top:50%;transform:translate(-50%,-50%);z-index:10030;
 width:calc(100vw - 24px);height:calc(100dvh - 24px);max-height:calc(100vh - 24px);
 display:flex;flex-direction:column;box-sizing:border-box;overflow:hidden;outline:none;text-shadow:none;
 color:var(--anima-ink-strong,#edf3fb);background:var(--anima-bg-deep,#141c2a);
 border:1px solid var(--anima-line,#455369);border-radius:12px;box-shadow:0 16px 64px #000b;
 font:14px/1.45 system-ui,sans-serif}
.db-he-panel *{box-sizing:border-box}
.db-he-header{flex:none;display:flex;align-items:center;gap:12px;padding:10px 16px;cursor:move;
 border-bottom:1px solid var(--anima-line,#455369);background:var(--anima-well,#1e293a)}
.db-he-headtext{flex:1;min-width:0}.db-he-title{font-size:19px;font-weight:700;line-height:1.25;margin:0 0 3px}
.db-he-subtitle,.db-he-note,.db-he-count{color:var(--anima-mute,#aab8cf);font-size:12px}
.db-he-options{display:flex;align-items:center;gap:16px;flex-wrap:wrap;flex:none;padding:8px 16px;border-bottom:1px solid var(--anima-line,#455369)}
.db-he-options label{display:flex;align-items:center;gap:5px;cursor:pointer;font-size:13px}
.db-he-options input{accent-color:var(--anima-accent-soft,#6bc9aa);margin:0}
.db-he-body{display:grid;grid-template-columns:minmax(0,var(--he-left,55fr)) 8px minmax(0,var(--he-right,45fr));min-height:0;flex:1;overflow:hidden}
.db-he-right{display:grid;grid-template-rows:minmax(0,var(--he-candidates,60fr)) 8px minmax(0,var(--he-preview,40fr));min-height:0;min-width:0;overflow:hidden}
.db-he-split{background:var(--anima-line,#455369);opacity:.6;cursor:col-resize;touch-action:none;outline:none}
.db-he-split.horizontal{cursor:row-resize}.db-he-split:hover,.db-he-split:focus-visible{background:#71b7f5;opacity:1}
.db-he-side{display:flex;flex-direction:column;min-width:0;min-height:0;padding:12px 15px;gap:8px;overflow:hidden}
.db-he-sectionhead{display:flex;align-items:center;justify-content:space-between;gap:7px;flex-wrap:wrap}
.db-he-sectionhead h3{margin:0;font:700 15px/1.4 system-ui,sans-serif}
.db-he-scroll{min-height:0;flex:1;overflow:auto;padding:3px 4px 8px 0;scrollbar-gutter:stable}
.db-he-identity-summary{font-size:12px;line-height:1.4;color:#a3acba;margin:0;padding:1px 0 4px;overflow-wrap:anywhere}
.db-he-identity-summary[hidden]{display:none}
.db-he-identity-tag{border:0;background:none;color:inherit;padding:0;font:inherit;cursor:pointer;display:inline;text-align:left}
.db-he-identity-tag:hover{text-decoration:underline;color:#edf3fb}
.db-he-group{margin:0 0 9px}.db-he-group-title{font-size:12px;color:var(--anima-mute,#aab8cf);margin:0 0 6px;font-weight:700}
.db-he-group.unused .db-he-group-title{color:#8e96a4}
.db-he-group.identity{display:flex;align-items:baseline;gap:8px;margin:0 0 4px}
.db-he-group.identity .db-he-group-title{flex:0 0 70px;margin:0}
.db-he-group.identity .db-he-chips{gap:3px}
.db-he-group.identity .db-he-chip button{padding:2px 4px;font-size:11px}
.db-he-group.identity .db-he-chip{border-color:transparent;background:transparent}
.db-he-chip .db-he-menu-trigger{padding:3px 5px;color:#aab8cf}

.db-he-general-title{font-size:13px;color:var(--anima-ink-strong,#edf3fb);border-top:1px solid var(--anima-line,#455369);padding-top:9px}
.db-he-chips{display:flex;flex-wrap:wrap;align-items:flex-start;gap:6px}
.db-he-chip{display:inline-flex;max-width:100%;align-items:center;gap:0;border:1px solid var(--anima-line,#455369);
 border-radius:6px;background:var(--anima-well,#1e293a);overflow:hidden;color:var(--anima-ink-strong,#e7eef9)}
.db-he-chip.manual{border-color:var(--anima-accent-soft,#6bc9aa);background:color-mix(in srgb,var(--anima-accent-soft,#6bc9aa) 10%,var(--anima-well,#1e293a))}
.db-he-chip.candidate{border-color:color-mix(in srgb,var(--anima-accent-sky,#71b7f5) 45%,var(--anima-line,#455369))}
.db-he-chip.restore{border-style:dashed}.db-he-chip.unused,.db-he-chip.blacklisted{color:#b8bec8;background:rgba(145,151,162,.08);border-color:#606875}
.db-he-chip button,.db-he-chip .db-he-taglabel{font:inherit;font-size:12px;line-height:1.45;color:inherit;text-align:left;
 border:0;background:transparent;min-width:0;padding:5px 7px;margin:0;overflow-wrap:anywhere}
.db-he-chip button{cursor:pointer}.db-he-chip button:hover:not(:disabled){background:rgba(120,155,195,.20)}
.db-he-chip button:focus-visible,.db-he-btn:focus-visible{outline:2px solid var(--anima-accent-sky,#71b7f5);outline-offset:-2px}
.db-he-chip button:disabled{opacity:.5;cursor:default}
.db-he-chip .db-he-remove{border-left:1px solid var(--anima-line,#455369);flex:none;padding:5px 7px;color:#f6a5a5;font-weight:bold}
.db-he-chip .db-he-remove:hover{background:#682d36}
.db-he-chip .db-he-plus{color:var(--anima-accent-soft,#79dbbb);font-weight:bold;margin-right:4px}
.db-he-blacklist{color:#ffc2a8;font-size:10px;font-weight:650;margin-left:5px;white-space:nowrap}
.db-he-detail{color:var(--anima-mute,#aab8cf);font-size:11px;margin-left:3px}
.db-he-inline{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.db-he-input,.db-he-paste{font:inherit;font-size:13px;min-width:0;background:var(--anima-well,#202b3b);
 color:var(--anima-ink-strong,#eee);border:1px solid var(--anima-line,#455369);border-radius:6px;padding:7px}
.db-he-input{flex:1}.db-he-paste{width:100%;min-height:46px;max-height:100px;resize:vertical}
.db-he-manual{display:flex;flex-direction:column;gap:5px}.db-he-manual[hidden],.db-he-inline[hidden]{display:none}
.db-he-btn{flex:none;font:600 12px/1.35 system-ui,sans-serif;padding:7px 11px;border-radius:6px;cursor:pointer;
 color:var(--anima-ink-strong,#e7eef9);background:var(--anima-well,#202b3b);border:1px solid var(--anima-line,#455369)}
.db-he-btn:hover:not(:disabled){border-color:var(--anima-accent-sky,#71b7f5);background:#344a64}
.db-he-btn:disabled{opacity:.45;cursor:default}.db-he-btn.primary{background:#3265a6;border-color:#6da5e9;color:#fff}
.db-he-preview{padding:9px 12px;display:flex;flex-direction:column;min-width:0;min-height:0;gap:6px;background:var(--anima-well,#1e293a)}
.db-he-image-viewport{flex:1;min-height:0;overflow:auto;background:#080e19;border-radius:6px;display:flex;align-items:safe center}
.db-he-image-viewport img{display:block;flex:none;max-width:none;max-height:none;margin:auto;object-fit:contain}
.db-he-preview-note{font-size:12px;color:var(--anima-mute,#aab8cf);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.db-he-footer{display:flex;align-items:center;flex:none;gap:9px;padding:10px 16px;border-top:1px solid var(--anima-line,#455369);background:var(--anima-well,#1e293a)}
.db-he-status{flex:1;min-width:0;font-size:12px;color:var(--anima-mute,#aab8cf);overflow-wrap:anywhere}.db-he-status.error{color:#f7a6a6}
.db-he-menu{position:fixed;z-index:10031;min-width:200px;max-width:calc(100vw - 24px);padding:8px;border-radius:9px;
 background:var(--anima-bg-deep,#141c2a);color:var(--anima-ink-strong,#e7eef9);border:1px solid var(--anima-line,#455369);box-shadow:0 8px 28px #0009;font:13px/1.4 system-ui,sans-serif}
.db-he-menu button{display:block;width:100%;text-align:left;margin:2px 0;padding:7px;border:0;border-radius:5px;background:transparent;color:inherit;cursor:pointer}
.db-he-menu button:hover,.db-he-menu button.selected{background:var(--anima-well,#263850)}
@media(max-width:760px){.db-he-panel{width:calc(100vw - 12px);height:calc(100dvh - 12px)}
 .db-he-body{grid-template-columns:1fr;overflow:auto}.db-he-right{grid-template-rows:auto minmax(250px,45vh);overflow:visible}
 .db-he-side{min-height:300px}.db-he-split{display:none}.db-he-scroll{max-height:42vh;flex:none}.db-he-header{padding:9px}}
`;
    document.head.append(style);
}
function el(tag,cls,text){
    const node=document.createElement(tag);if(cls)node.className=cls;if(text!=null)node.textContent=text;return node;
}
let activeEditor=null;

export function openHistoryTagEditor({post,imageSources,translationFor,request,lookup,enableSemantic,onSaved}){
    const pid=Number(post.id);
    if(activeEditor){
        if(activeEditor.pid===pid){activeEditor.focus();return null;}
        if(!activeEditor.close())return null;
    }
    installStyle();
    const panel=el("div","db-he-panel");panel.setAttribute("role","dialog");panel.setAttribute("aria-label","画像のタグ編集");panel.tabIndex=-1;
    let draft=null,busy=false,detached=false,menu=null,timer=null,lookupSeq=0,message="",error=false;
    const enabledCategories=new Set(DEFAULT_USAGE);let searchHits=new Set(),semanticEnabled=false,semanticWarmup=null,searchLoading=false;const translations=new Map(), prefs=readPreferences();
    const btn=(text,fn,primary=false)=>{
        const b=el("button","db-he-btn"+(primary?" primary":""),text);b.type="button";b.onclick=fn;return b;
    };
    const header=el("div","db-he-header"), headText=el("div","db-he-headtext");
    const title=el("h2","db-he-title","タグ編集  ·  "+(post.name||"#"+pid)),subTitle=el("div","db-he-subtitle","履歴を確認中…");
    headText.append(title,subTitle);
    const closeBtn=btn("×",()=>close());closeBtn.setAttribute("aria-label","閉じる");header.append(headText,closeBtn);
    const options=el("div","db-he-options");
    for(const [key,label] of [["japanese","和訳を表示"],["category","分類を表示"]]){
        const holder=el("label"),check=el("input");check.type="checkbox";check.checked=prefs[key];
        check.onchange=()=>{prefs[key]=check.checked;try{localStorage.setItem(PREFERENCES,JSON.stringify(prefs));}catch{}render();};
        holder.append(check,document.createTextNode(label));options.append(holder);
    }
    const unusedToggle=btn(prefs.hideUnused?"未使用を表示":"未使用を隠す",()=>{
        prefs.hideUnused=!prefs.hideUnused;
        unusedToggle.textContent=prefs.hideUnused?"未使用を表示":"未使用を隠す";
        unusedToggle.setAttribute("aria-pressed",String(!prefs.hideUnused));
        try{localStorage.setItem(PREFERENCES,JSON.stringify(prefs));}catch{}
        render();
    });
    unusedToggle.setAttribute("aria-pressed",String(!prefs.hideUnused));options.append(unusedToggle);
    const body=el("div","db-he-body"),left=el("section","db-he-side"),right=el("div","db-he-right");
    const leftHead=el("div","db-he-sectionhead"),leftCount=el("span","db-he-count");
    leftHead.append(el("h3",null,"登録タグ"),leftCount);
    const identity=el("div","db-he-identity-summary");
    const current=el("div","db-he-scroll");left.append(leftHead,identity,current);

    const candidatePane=el("section","db-he-side"),rightHead=el("div","db-he-sectionhead"),rightCount=el("span","db-he-count");
    const danbooru=btn("Danbooru 取得",()=>fetchCandidates("danbooru"));
    const wd14=btn("WD14 推論",()=>fetchCandidates("wd14"));
    rightHead.append(el("h3",null,"追加候補"),danbooru,wd14);
    const input=el("input","db-he-input");input.type="search";input.placeholder="タグ名・日本語で検索";
    input.setAttribute("aria-label","候補タグ検索");
    const manualToggle=btn("手入力・貼り付け",()=>{manualBox.hidden=!manualBox.hidden;manualToggle.setAttribute("aria-expanded",String(!manualBox.hidden));if(!manualBox.hidden)paste.focus();});
    manualToggle.setAttribute("aria-expanded","false");
    const inputRow=el("div","db-he-inline");inputRow.append(input,manualToggle);
    const manualBox=el("div","db-he-manual");manualBox.hidden=true;
    const paste=el("textarea","db-he-paste");paste.placeholder="タグを入力（複数はカンマ・改行で区切る）";
    const parse=btn("候補に追加",()=>fetchCandidates("paste"));
    manualBox.append(paste,parse);
    const threshold=el("input");threshold.type="range";threshold.min="0";threshold.max="1";threshold.step=".05";threshold.value=String(DEFAULT_WD14_THRESHOLD);
    threshold.setAttribute("aria-label","候補の最小信頼度");
    const thresholdLabel=el("span","db-he-note","信頼度 10%");
    const controls=el("div","db-he-inline");controls.append(thresholdLabel,threshold);controls.hidden=true;
    const candidates=el("div","db-he-scroll");
    candidatePane.append(rightHead,inputRow,manualBox,controls,rightCount,candidates);

    // Persistent image preview lives in the lower-right pane, independently
    // of candidate scrolling and filter/registration changes.
    const preview=el("section","db-he-preview"),previewHead=el("div","db-he-sectionhead");
    const previewText=el("div","db-he-preview-note","画像を読み込み中…");
    const viewport=el("div","db-he-image-viewport"),image=el("img");image.alt="編集中の画像";
    viewport.append(image);
    let urls=[],imageIndex=0,zoom=1;
    function fitImage(){
        if(!image.naturalWidth||!image.naturalHeight)return;
        const scale=Math.min(viewport.clientWidth/image.naturalWidth,viewport.clientHeight/image.naturalHeight,1)*zoom;
        image.style.width=Math.max(1,Math.round(image.naturalWidth*scale))+"px";
        image.style.height=Math.max(1,Math.round(image.naturalHeight*scale))+"px";
        previewText.textContent=(urls[imageIndex]?.label||"画像")+" · "+image.naturalWidth+" × "+image.naturalHeight+" · "+Math.round(zoom*100)+"%";
    }
    const zoomOut=btn("−",()=>{zoom=Math.max(1,zoom/1.3);fitImage();});
    const fit=btn("フィット",()=>{zoom=1;fitImage();viewport.scrollTo(0,0);});
    const zoomIn=btn("＋",()=>{zoom=Math.min(8,zoom*1.3);fitImage();});
    zoomOut.setAttribute("aria-label","縮小");zoomIn.setAttribute("aria-label","拡大");
    previewHead.append(previewText,el("div","db-he-inline"));
    previewHead.lastChild.append(zoomOut,fit,zoomIn);
    preview.append(previewHead,viewport);
    function showImage(){
        if(imageIndex>=urls.length){image.removeAttribute("src");previewText.textContent="画像を取得できません";return;}
        image.src=urls[imageIndex].url;
    }
    function loadImage(item){
        urls=(imageSources(item)||[]).filter(x=>x?.url);imageIndex=0;zoom=1;showImage();
    }
    image.onload=fitImage;
    image.onerror=()=>{imageIndex++;showImage();};
    const observer=new ResizeObserver(fitImage);observer.observe(viewport);

    function splitter(container,vertical,first,second,initial){
        const grip=el("div","db-he-split"+(vertical?" horizontal":""));
        grip.tabIndex=0;grip.setAttribute("role","separator");grip.setAttribute("aria-orientation",vertical?"horizontal":"vertical");
        grip.setAttribute("aria-label",vertical?"候補と画像の境界":"登録タグと候補の境界");
        let value=initial;
        const adjust=n=>{value=Math.max(25,Math.min(75,n));container.style.setProperty(first,value+"fr");container.style.setProperty(second,(100-value)+"fr");grip.setAttribute("aria-valuenow",String(Math.round(value)));};
        grip.setAttribute("aria-valuemin","25");grip.setAttribute("aria-valuemax","75");adjust(initial);
        grip.onpointerdown=e=>{
            if(e.button!==0)return;e.preventDefault();grip.setPointerCapture(e.pointerId);
            const move=ev=>{const r=container.getBoundingClientRect();adjust(100*(vertical?(ev.clientY-r.top)/r.height:(ev.clientX-r.left)/r.width));};
            const end=()=>{grip.removeEventListener("pointermove",move);grip.removeEventListener("pointerup",end);grip.removeEventListener("pointercancel",end);};
            grip.addEventListener("pointermove",move);grip.addEventListener("pointerup",end);grip.addEventListener("pointercancel",end);
        };
        grip.onkeydown=e=>{const delta=(vertical?["ArrowUp","ArrowDown"]:["ArrowLeft","ArrowRight"]).indexOf(e.key);
            if(delta>=0){e.preventDefault();adjust(value+(delta===0?-3:3));}};
        return grip;
    }
    right.append(candidatePane,splitter(right,true,"--he-candidates","--he-preview",60),preview);
    body.append(left,splitter(body,false,"--he-left","--he-right",55),right);
    const footer=el("div","db-he-footer"),status=el("div","db-he-status");status.setAttribute("role","status");
    const cancel=btn("キャンセル",()=>close()),save=btn("保存",()=>saveDraft(),true);
    footer.append(status,cancel,save);panel.append(header,options,body,footer);document.body.append(panel);panel.focus();
    loadImage(post);

    function destroy(){
        if(detached)return;detached=true;clearTimeout(timer);closeMenu();observer.disconnect();panel.remove();
        window.removeEventListener("resize",clampPanel);document.removeEventListener("pointerdown",outsideMenu,true);
        if(activeEditor===handle)activeEditor=null;
    }
    function close(force=false){
        if(busy&&!force)return false;
        if(!force&&draft?.dirty()&&!window.confirm("未保存のタグ変更を破棄しますか？"))return false;
        destroy();return true;
    }
    const handle={pid,close,focus:()=>panel.focus(),destroy};activeEditor=handle;
    panel.addEventListener("keydown",e=>{if(e.key==="Escape"){e.stopPropagation();if(menu)closeMenu();else close();}});
    let dragged=false;
    function clampPanel(){
        if(!dragged)return;
        const r=panel.getBoundingClientRect();panel.style.left=Math.max(0,Math.min(r.left,innerWidth-r.width))+"px";
        panel.style.top=Math.max(0,Math.min(r.top,innerHeight-r.height))+"px";
    }
    window.addEventListener("resize",clampPanel);
    header.onpointerdown=e=>{
        if(e.button!==0||e.target.closest("button"))return;
        const r=panel.getBoundingClientRect(),dx=e.clientX-r.left,dy=e.clientY-r.top;
        panel.style.transform="none";panel.style.left=r.left+"px";panel.style.top=r.top+"px";dragged=true;header.setPointerCapture(e.pointerId);
        const move=ev=>{panel.style.left=Math.max(0,Math.min(ev.clientX-dx,innerWidth-panel.offsetWidth))+"px";panel.style.top=Math.max(0,Math.min(ev.clientY-dy,innerHeight-panel.offsetHeight))+"px";};
        const end=()=>{header.removeEventListener("pointermove",move);header.removeEventListener("pointerup",end);header.removeEventListener("pointercancel",end);};
        header.addEventListener("pointermove",move);header.addEventListener("pointerup",end);header.addEventListener("pointercancel",end);
    };

    const thresholdValue=()=>Number(threshold.value);
    const thresholdFor=tag=>candidateThreshold(draft,tag,searchHits,thresholdValue());
    function setMessage(text="",isError=false){message=text;error=isError;renderStatus();}
    function renderStatus(){
        status.classList.toggle("error",error);status.textContent=message||(draft?.dirty()?"未保存の変更があります。":"変更はまだありません。");
        save.disabled=busy||!draft||(!draft.dirty()&&draft.item.archived!==false);
        parse.disabled=wd14.disabled=busy||!draft;danbooru.disabled=busy||!draft||draft.item.source==="upload";cancel.disabled=closeBtn.disabled=busy;
    }
    function translation(tag){return translations.get(tag)||translationFor(tag,"")||"";}
    function display(tag){const ja=prefs.japanese?translation(tag):"";return tag+(ja&&ja!==tag?" ("+ja+")":"");}
    function tagLabel(elm,tag,{candidate=false}={}){
        const row=draft.rows.get(tag);
        elm.append(document.createTextNode(display(tag)));
        if(prefs.category)elm.append(el("span","db-he-detail"," / "+draft.categoryFor(tag)));
        if(draft.isBlacklisted(tag))elm.append(el("span","db-he-blacklist",draft.isMandatoryBlacklisted(tag)?"Blacklist (強制)":"Blacklist"));
        if(draft.blacklistRemove.has(tag))elm.append(el("span","db-he-detail","解除予定"));
        if(candidate&&row?.confidence!=null)elm.append(el("span","db-he-detail",Math.round(row.confidence*100)+"%"));
    }
    function tooltip(tag,action){
        const row=draft.rows.get(tag),auto=row?.auto_sub_category||"unclassified",override=draft.getOverride(tag);
        return [tag,draft.categoryFor(tag),row?.top_group==="general"?(override?"指定: "+override+" / 自動: "+auto:"自動: "+auto):"",
            row?.is_danbooru?"Danbooru 辞書":"オリジナル",
            [...(draft.sources.get(tag)||[])].filter(s=>s!=="保存済み").join(" / "),
            unusedReason(draft,tag,enabledCategories),action].filter(Boolean).join("\n");
    }
    function chapter(root,key,tags,make,unused=false){
        if(!tags.length)return;
        const section=el("div","db-he-group"+(unused?" unused":"")+(["character","series","artist"].includes(key)?" identity":"")), chips=el("div","db-he-chips");
        section.append(el("h4","db-he-group-title",key+(unused?" [未使用]":"")),chips);
        for(const tag of tags)chips.append(make(tag));root.append(section);
    }
    function closeMenu(){if(menu){menu.remove();menu=null;}}
    function outsideMenu(e){if(menu&&!menu.contains(e.target))closeMenu();}
    document.addEventListener("pointerdown",outsideMenu,true);
    function overrideMenu(tag,anchor){
        closeMenu();if(!draft.active(tag)||busy)return;
        const row=draft.rows.get(tag);menu=el("div","db-he-menu");menu.setAttribute("role","menu");
        menu.append(el("div","db-he-note",tag+" · 全画像共通の設定"));
        const exclude=el("button","","この画像から除外");exclude.type="button";
        exclude.onclick=()=>{draft.remove(tag);closeMenu();setMessage("");render();};menu.append(exclude);
        const black=el("button","",draft.blacklistAdd.has(tag)?"Blacklist追加を取り消す":
            draft.blacklistRemove.has(tag)?"Blacklist解除を取り消す":draft.isUserBlacklisted(tag)?"Blacklistから解除（全画像）":
            draft.isMandatoryBlacklisted(tag)?"強制除外（変更不可）":"Blacklistに追加（全画像の出力から除外）");
        black.type="button";black.disabled=!draft.canToggleBlacklist(tag);
        black.onclick=()=>{draft.toggleBlacklist(tag);closeMenu();setMessage("");render();};
        menu.append(black);
        const auto=row.auto_sub_category||"unclassified";
        for(const [key,label] of (draft.canOverride(tag)?[[null,"指定解除（自動: "+auto+"）"],...CATEGORIES.map(k=>[k,k])]:[])){
            const b=el("button",draft.getOverride(tag)===key?"selected":"",label);b.type="button";b.setAttribute("role","menuitem");
            b.onclick=()=>{draft.setOverride(tag,key);closeMenu();setMessage("");render();};menu.append(b);
        }
        document.body.append(menu);const r=anchor.getBoundingClientRect(),m=menu.getBoundingClientRect();
        menu.style.left=Math.max(8,Math.min(r.left,innerWidth-m.width-8))+"px";menu.style.top=Math.max(8,Math.min(r.bottom+4,innerHeight-m.height-8))+"px";
        menu.querySelector("button")?.focus();
    }
    function registeredChip(tag){
        const reason=unusedReason(draft,tag,enabledCategories),isExcluded=draft.excluded.has(tag);
        const chip=el("span","db-he-chip"+(!draft.original.has(tag)?" manual":"")+(reason?" unused":""));
        const classifier=draft.canOverride(tag),main=el(draft.active(tag)?"button":"span","db-he-taglabel");
        tagLabel(main,tag);main.title=tooltip(tag,classifier?"分類変更":"");
        if(draft.active(tag)){main.type="button";main.onclick=()=>overrideMenu(tag,main);}
        if(isExcluded)main.append(el("span","db-he-detail","Excluded"));
        const remove=el("button","db-he-remove",isExcluded?"↶":"×");remove.type="button";
        remove.title=(isExcluded?"復元":draft.original.has(tag)?"原本タグを除外":"追加タグを削除")+" : "+tag;
        remove.setAttribute("aria-label",remove.title);remove.disabled=busy;
        remove.onclick=()=>{if(isExcluded)draft.add(tag);else draft.remove(tag);setMessage("");render();};
        chip.append(main,remove);return chip;
    }
    function candidateChip(tag){
        const row=draft.rows.get(tag),registered=draft.active(tag);
        const restore=!registered&&(draft.original.has(tag)||draft.excluded.has(tag)||draft.sources.get(tag)?.has("復元"));
        const chip=el("span","db-he-chip candidate"+(restore?" restore":"")+(draft.isBlacklisted(tag)?" blacklisted":"")+(registered?" unused":""));
        const b=el("button",null);b.type="button";b.append(el("span","db-he-plus",registered?"✓":restore?"↶":"+"));tagLabel(b,tag,{candidate:true});
        if(registered)b.append(el("span","db-he-detail","登録済み"));
        b.title=tooltip(tag,registered?"登録済み":restore?"クリックで復元":"クリックで追加");
        b.disabled=busy||registered||!draft.canAdd(tag,thresholdFor(tag));
        b.onclick=()=>{if(!draft.add(tag,thresholdFor(tag))){setMessage("追加タグは最大200件です。",true);return;}setMessage("");render();};
        chip.append(b);
        if(draft.isUserBlacklisted(tag)){
            const clear=el("button","db-he-remove",draft.blacklistRemove.has(tag)?"↶":"解除");
            clear.type="button";clear.title=draft.blacklistRemove.has(tag)?"Blacklist解除を取り消す":"Blacklistから解除（全画像）";
            clear.disabled=busy;clear.onclick=()=>{draft.toggleBlacklist(tag);render();};chip.append(clear);
        }
        return chip;
    }
    function render(){
        if(!draft||detached){renderStatus();return;}
        closeMenu();const y=current.scrollTop,y2=candidates.scrollTop;current.replaceChildren();candidates.replaceChildren();
        const all=draft.allRegistered().filter(t=>!IDENTITY_GROUPS.includes(draft.categoryFor(t)));
        identity.replaceChildren();
        const groups=identityGroups(draft);
        let previous=-1;
        groups.forEach((tags,index)=>{
            if(!tags.length)return;
            if(previous>=0)identity.append(document.createTextNode(index===2?" / ":" - "));
            previous=index;
            tags.forEach((tag,i)=>{
                if(i)identity.append(document.createTextNode(", "));
                const b=el("button","db-he-identity-tag",display(tag)+(draft.isBlacklisted(tag)?" [Blacklist]":""));
                b.type="button";b.title=tooltip(tag,"タグ操作");b.onclick=()=>overrideMenu(tag,b);
                identity.append(b);
            });
        });
        identity.hidden=!identity.childNodes.length;
        // Keep identity metadata compact and discoverable; ordinary unused
        // groups disappear by default, explicitly blocked/excluded stay dim.
        const hide=t=>!!unusedReason(draft,t,enabledCategories);
        const hidden=all.filter(hide);
        const visible=prefs.hideUnused?all.filter(t=>!hide(t)):all;
        leftCount.textContent=draft.activeTags().length+" 件 · 追加 "+draft.manual.size+" · 除外 "+draft.excluded.size+
            (prefs.hideUnused&&hidden.length?" · 非表示 "+hidden.length+" 件":"");
        for(const key of ["count","quality_meta"]){
            const tags=visible.filter(t=>draft.categoryFor(t)===key);
            chapter(current,key,tags,registeredChip,tags.every(t=>unusedReason(draft,t,enabledCategories)));
        }
        const general=visible.filter(t=>draft.rows.get(t)?.top_group==="general"||!draft.rows.get(t));
        for(const key of ["pose","expression","background","other","body_features","clothing","accessories","unclassified"]){
            const tags=general.filter(t=>draft.categoryFor(t)===key);
            chapter(current,key,tags,registeredChip,tags.every(t=>unusedReason(draft,t,enabledCategories)));
        }
        if(!visible.length)current.append(el("p","db-he-note","表示対象のタグはありません。"));
        const foldSearch=v=>String(v||"").normalize("NFKC").toLowerCase().replace(/_/g," ").replace(/[ァ-ヶ]/g,c=>String.fromCharCode(c.charCodeAt(0)-0x60));
        const q=foldSearch(input.value).trim();
        const terms=q.split(/\s+/).filter(Boolean);
        const pool=[...draft.rows.keys()].filter(t=>(!draft.active(t)||!!q||draft.isUserBlacklisted(t))&&
            ([...(draft.sources.get(t)||[])].some(s=>s!=="検索")||searchHits.has(t)));
        const valid=pool.filter(t=>!INVALID.has(draft.rows.get(t)?.status)||draft.original.has(t));
        const available=valid.filter(t=>draft.active(t)||draft.isUserBlacklisted(t)||draft.canAdd(t,thresholdFor(t)));
        const filtered=available.filter(t=>!q||searchHits.has(t)||terms.every(term=>foldSearch(t).includes(term)||foldSearch(translation(t)).includes(term)));
        if(q){
            const rank=new Map([...searchHits].map((t,i)=>[t,i]));
            filtered.sort((a,b)=>(rank.get(a)??Infinity)-(rank.get(b)??Infinity));
        }
        const literal=manualTagFromQuery(input.value);
        if(literal&&!draft.active(literal)&&!filtered.includes(literal)){
            const custom=btn("＋ 自作タグとして登録: "+literal,()=>withBusy(async()=>{
                if(!await registerManualTag(draft,literal,request)){
                    setMessage("登録できません（追加上限 200 件、または登録済み）。",true);return;
                }
                setMessage(literal+" を追加しました。保存で反映されます。");
            }));
            custom.disabled=busy;
            custom.title="辞書にないタグも登録できます。スペースはアンダースコアに変換されます。";
            custom.style.cssText="align-self:flex-start;text-align:left;white-space:normal;overflow-wrap:anywhere;margin-bottom:8px";
            candidates.append(custom);
        }
        if(filtered.length){
            const chips=el("div","db-he-chips");for(const tag of filtered)chips.append(candidateChip(tag));candidates.append(chips);
        }else candidates.append(el("p","db-he-note",q?(searchLoading?"候補検索中…":"一致する候補がありません。"):"検索、Danbooru取得、WD14推論、手入力でタグ候補を追加できます。"));
        const below=valid.length-available.length;
        rightCount.textContent=filtered.length+" 件"+(below?" · 低信頼度 "+below+" 件":"")+
            (pool.length-valid.length?" · 無効 "+(pool.length-valid.length)+" 件":"");
        controls.hidden=!valid.some(t=>draft.rows.get(t)?.confidence!=null);
        thresholdLabel.textContent="信頼度 "+Math.round(thresholdValue()*100)+"%";
        current.scrollTop=y;candidates.scrollTop=y2;renderStatus();
    }
    async function withBusy(fn){
        if(busy||detached)return;busy=true;render();
        try{await fn();}catch(e){if(!detached)setMessage(e.message||String(e),true);}
        finally{busy=false;if(!detached)render();}
    }
    async function fetchCandidates(source,manualText=null){
        if(!draft)return;
        const text=source==="paste"?String(manualText??paste.value):"";
        if(source==="paste"&&!text.trim())return;
        await withBusy(async()=>{
            setMessage(source==="wd14"?"WD14推論中（初回はモデル取得を含みます）…":"候補を取得中…");
            const data=source==="wd14"?await request("/wd14",{}):await request("/parse_tags",{source,text,single:manualText!==null,min_confidence:0,allow_unarchived:true});
            if(detached)return;
            draft.merge(data.tags,source==="danbooru"?"Danbooru":source==="wd14"?"WD14":"手入力");
            if(source==="paste"){paste.value="";manualBox.hidden=true;manualToggle.setAttribute("aria-expanded","false");}
            input.value="";searchHits.clear();searchLoading=false;++lookupSeq;clearTimeout(timer);
            setMessage(data.tags.length+" 件を候補に取得しました。クリックで登録できます。");
        });
    }
    input.addEventListener("keydown",e=>{if(e.key==="Enter"&&!e.isComposing){e.preventDefault();input.dispatchEvent(new Event("input"));}});
    function acceptSearch(data,seq){
        if(detached||seq!==lookupSeq||!draft)return false;
        for(const item of data.tags||[]){
            if(item.tag&&item.ja)translations.set(normalized(item.tag),item.ja);
        }
        draft.merge(data.rows||[],"検索");
        for(const r of data.rows||[])searchHits.add(normalized(r.tag));
        if(data.semantic_ready)semanticEnabled=true;
        return true;
    }
    function ensureSemantic(){
        if(semanticEnabled)return Promise.resolve(true);
        if(!semanticWarmup&&enableSemantic){
            semanticWarmup=Promise.resolve().then(enableSemantic).then(ready=>{
                semanticEnabled=semanticEnabled||!!ready;return semanticEnabled;
            }).catch(()=>false);
        }
        return semanticWarmup||Promise.resolve(false);
    }
    input.addEventListener("input",()=>{
        clearTimeout(timer);const seq=++lookupSeq,q=input.value.trim();searchHits=new Set();
        searchLoading=!!q;render();
        if(!q)return;
        timer=setTimeout(async()=>{
            try{
                // Lexical autocomplete always returns first, never waits
                // for the embedding model or requires a mode selection.
                const data=await lookup(q,false);
                if(!acceptSearch(data,seq))return;
                searchLoading=false;if(error&&message.startsWith("候補検索:"))setMessage("");render();
                if(q.length>=2&&await ensureSemantic()&&!detached&&seq===lookupSeq){
                    try{
                        const more=await lookup(q,true);
                        if(acceptSearch(more,seq))render();
                    }catch(e){/* Already displayed lexical candidates remain. */}
                }
            }catch(e){
                if(detached||seq!==lookupSeq)return;
                searchLoading=false;setMessage("候補検索: "+(e.message||String(e)),true);render();
            }
        },120);
    });
    threshold.oninput=render;
    async function saveDraft(){
        if(!draft||busy)return;const payload=draft.payload();
        await withBusy(async()=>{
            setMessage("NAS に保存中…");const data=await request("/tags",payload);
            if(detached)return;
            try{onSaved(data.item,payload.overrides,[...payload.blacklist_add,...payload.blacklist_remove]);}finally{destroy();}
        });
    }
    withBusy(async()=>{
        setMessage("タグを読み込み中…");
        const data=await request("/parse_tags",{include_existing:true,allow_unarchived:true});
        if(detached)return;
        draft=createHistoryTagDraft(data.item,data.tags);
        subTitle.textContent=data.item.archived?(data.item.use_count?"使用 "+data.item.use_count+" 回 · 履歴に保存済み":"未使用 · 履歴に保存済み"):
            "未使用 · 保存すると履歴を作成します";
        loadImage(data.item.archived?data.item:post);setMessage("");
        if(input.value.trim())input.dispatchEvent(new Event("input"));
    });
    return handle;
}
