// Pure view rules shared by the history and Danbooru modes.
const RATINGS=["general","sensitive","questionable","explicit"];
const LETTERS={g:"general",s:"sensitive",q:"questionable",e:"explicit"};
const normalizeRating=v=>LETTERS[String(v).toLowerCase()]||String(v).toLowerCase();
export function ratingMode(all, ratings=[]){
    if(all||!ratings.length)return "all";
    const values=new Set(ratings.map(normalizeRating).filter(v=>RATINGS.includes(v)));
    if(!values.size)return "all";
    if(values.has("explicit"))return values.size===1?"explicit":"all";
    return "non_explicit";
}
export function ratingsFor(mode){
    return mode==="explicit"?["explicit"]:mode==="non_explicit"?RATINGS.slice(0,3):[];
}
export function matchesRating(post,mode){
    return mode==="all"||ratingsFor(mode).includes(normalizeRating(post.rating||""));
}
const fold=v=>String(v??"").normalize("NFKC").toLowerCase().replace(/_/g," ")
    .replace(/[ァ-ヶ]/g,c=>String.fromCharCode(c.charCodeAt(0)-0x60));
const time=v=>{const n=Date.parse(v||"");return Number.isFinite(n)?n:0;};
export function historyRows(rows,mode,query,rating="all",translate=()=> ""){
    const terms=fold(query).trim().split(/\s+/).filter(Boolean);
    const count=p=>Number(p.use_count)||0;
    const latest=(a,b)=>time(b.last_used)-time(a.last_used)||time(b.uploaded_at)-time(a.uploaded_at);
    const edited=(a,b)=>time(b.manual_updated_at||b.uploaded_at)-time(a.manual_updated_at||a.uploaded_at);
    return rows.filter(p=>{
        if(!matchesRating(p,rating))return false;
        if(!terms.length)return true;
        const excluded=new Set((p.excluded_tags||[]).map(fold));
        const tags=Array.isArray(p.classified?.all)?p.classified.all:
            [...String(p.tags||"").split(/\s+/),...(p.manual_tags||[])].filter(t=>!excluded.has(fold(t)));
        const haystack=fold([p.id,p.name,...tags,...tags.map(translate)].join(" "));
        return terms.every(t=>haystack.includes(t));
    }).sort((a,b)=>(mode==="count"?count(b)-count(a)||latest(a,b):mode==="edited"?edited(a,b)||latest(a,b):latest(a,b)||count(b)-count(a))||Number(b.id)-Number(a.id));
}
