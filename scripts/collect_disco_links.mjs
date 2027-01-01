// Resolve public property addresses using Disco's address search, not guessed codes.
// Preserve all lot numbers, including mountain and sub-lot prefixes.
const discoProvinceAliases={
 서울:'서울특별시',서울시:'서울특별시',부산:'부산광역시',부산시:'부산광역시',대구:'대구광역시',인천:'인천광역시',인천시:'인천광역시',광주:'광주광역시',대전:'대전광역시',울산:'울산광역시',세종:'세종특별자치시',경기:'경기도',강원:'강원특별자치도',강원도:'강원특별자치도',충북:'충청북도',충남:'충청남도',전북:'전북특별자치도',전라북도:'전북특별자치도',전남:'전라남도',경북:'경상북도',경남:'경상남도',제주:'제주특별자치도',제주도:'제주특별자치도'
};
export function discoCanonicalAddress(raw){
 if(typeof raw!=='string')return '';
 const s=raw.normalize('NFC').trim().replace(/\s+/g,' ').replace(/^([^ ]+)(?= )/,m=>discoProvinceAliases[m]||m).replace(/산\s+(?=\d)/g,'산').replace(/([로길])(?=\d+(?:-\d+)?$)/,'$1 ');
 return s;
}
export function discoAddressKind(raw){
 const s=discoCanonicalAddress(raw);
 if(s.length<10||s.length>140||!/^[가-힣0-9 .·-]+$/.test(s)||/미확인|확인 필요|미수집/.test(s)||!/^(?:서울특별시|부산광역시|대구광역시|인천광역시|광주광역시|대전광역시|울산광역시|세종특별자치시|경기도|강원특별자치도|충청북도|충청남도|전북특별자치도|전라남도|경상북도|경상남도|제주특별자치도|전남광주통합특별시)\s+/.test(s))return '';
 if(/(?:로|길)\s+\d+(?:-\d+)?$/.test(s))return 'road';
 return /(?:동\d*가|[동리읍면가])\s+(?:산)?\d+(?:-\d+)?$/.test(s)?'lot':'';
}
const discoCodeValid=u=>typeof u==='string'&&/^[A-Za-z0-9]{4,32}$/.test(u);
const discoOrigin='https://www.disco.re';
const discoHeaders={Accept:'application/json','User-Agent':'BankruptcyAuctionFinder/1.0 (public parcel links)','Referer':discoOrigin+'/','X-Requested-With':'XMLHttpRequest'};
class DiscoLookupError extends Error {constructor(reason,status=0){super(reason);this.reason=reason;this.httpStatus=status;}}
async function discoRead(url,fetcher,html=false){
 const res=await fetcher(url,{headers:html?{Accept:'text/html','User-Agent':discoHeaders['User-Agent']}:discoHeaders,signal:AbortSignal.timeout(8000),redirect:'manual'});
 if(!res.ok)throw new DiscoLookupError(res.status>=300&&res.status<400?'detail_redirect':'upstream_http',res.status);
 const max=html?2500000:300000;
 if(Number(res.headers.get('content-length'))>max)throw new DiscoLookupError('response_size');
 const raw=await res.text();if(raw.length>max)throw new DiscoLookupError('response_size');
 if(html)return raw;
 try{return JSON.parse(raw)}catch{throw new DiscoLookupError('invalid_json')}
}
function discoDecodeTitle(s){
 return s.replace(/&#(x[0-9a-f]+|\d+);/gi,(_,n)=>{try{return String.fromCodePoint(n[0].toLowerCase()==='x'?parseInt(n.slice(1),16):Number(n))}catch{return ''}}).replace(/&(?:quot|apos|amp|#39|nbsp);/g,m=>({'&quot;':'"','&apos;':"'",'&amp;':'&','&#39;':"'",'&nbsp;':' '})[m]);
}
export function discoPnuMatches(pnu,address){
 if(typeof pnu!=='string'||!/^\d{19}$/.test(pnu))return false;
 const m=discoCanonicalAddress(address).match(/ (산)?(\d+)(?:-(\d+))?$/);
 return !!m&&pnu[10]===(m[1]?'2':'1')&&Number(pnu.slice(11,15))===Number(m[2])&&Number(pnu.slice(15,19))===Number(m[3]||0);
}
export function discoTitleMatches(html,address,pnu){
 const canonical=discoCanonicalAddress(address);
 const title=discoDecodeTitle(html.match(/<title\b[^>]*>([^<]*)<\/title>/i)?.[1]||'').trim();
 const m=title.match(/^['"‘“](.+?)['"’”]\s+실거래가(?:\s|$)/);
 if(!m)return false;
 const shown=discoCanonicalAddress(m[1]);
 if(shown===canonical)return true;
 // Disco's rural titles can omit province/city. Require the exact suffix
 // and number plus a valid PNU matching the requested lot, never a loose search.
 return shown.split(' ').length>=3&&canonical.endsWith(' '+shown)&&discoPnuMatches(pnu,canonical);
}
// Normalize a search suggestion only when its address ends in an exact number.
// A trailing building label separated by a comma is not part of the address.
function suggestionAddress(raw,kind){
 if(typeof raw!=='string')return '';
 const address=discoCanonicalAddress(raw.split(',')[0]);
 return discoAddressKind(address)===kind?address:'';
}
async function discoSuggestions(query,fetcher){
 const result=await discoRead('https://search.disco.re/typeahead/?phrase='+encodeURIComponent(query),fetcher);
 return (Array.isArray(result?.suggestions)?result.suggestions:[]).map(x=>({road:suggestionAddress(x?.road,'road'),lot:suggestionAddress(x?.jibun,'lot')})).filter(x=>x.road);
}
// The alternate road lookup is safe only if the search results map it to
// exactly one lot, and that lot equals the requested address.
function uniqueRoadForLot(rows,lot){
 const roads=[...new Set(rows.filter(x=>x.lot===lot).map(x=>x.road))];
 return roads.length===1&&rows.every(x=>x.road!==roads[0]||x.lot===lot)?roads[0]:'';
}
async function discoCheckLot(lot,road,fetcher){
 const params=new URLSearchParams({lat:'',lng:'',address:road?'':lot.replace(/산(?=\d)/g,'산 '),road_address:road||'',to_main_address:'0'});
 const result=await discoRead(discoOrigin+'/home/check_uuid/?'+params,fetcher);
 if(!discoCodeValid(result?.u)||discoCanonicalAddress(result?.address)!==lot||(result?.pnu!==undefined&&!discoPnuMatches(result.pnu,lot)))return {status:'address_not_matched'};
 const page=await discoRead(discoOrigin+'/d/'+result.u,fetcher,true);
 if(!discoTitleMatches(page,lot,result.pnu)&&!(road&&discoTitleMatches(page,road))){
  // Diagnostic for this exact public parcel only; no unverified code is published.
  if(lot==='서울특별시 강서구 화곡동 58-2'){
   const title=discoDecodeTitle(page.match(/<title\b[^>]*>([^<]*)<\/title>/i)?.[1]||'').trim();
   console.log(JSON.stringify({disco_diagnostic:lot,code:result.u,title,road,exact_address_in_html:page.includes(lot)}));
  }
  return {status:'detail_not_matched'};
 }
 return {status:'verified',code:result.u};
}
function lookupFailure(e){return {status:e.reason||'upstream_unavailable',http_status:e.httpStatus||null};}
const canTryAlternate=r=>['address_not_matched','detail_not_matched','detail_redirect'].includes(r.status);
// Exact lot first; then use the independently cross-matched road address.
// Never relax address identity in either branch.
export async function resolveDiscoAddress(raw,fetcher=fetch){
 const requested=discoCanonicalAddress(raw),kind=discoAddressKind(requested);
 if(!kind)return {status:'invalid_address'};
 let lot=requested,road='';
 const verified=r=>({status:'verified',requested,address:lot,code:r.code,kind,checked_at:new Date().toISOString()});
 try{
  if(kind==='road'){
   const rows=await discoSuggestions(requested,fetcher);
   const matches=[...new Set(rows.filter(x=>x.road===requested).map(x=>x.lot))];
   if(matches.length!==1||!matches[0])return {status:matches.length>1?'ambiguous_road':'road_not_matched'};
   lot=matches[0];road=requested;
  }
  let first;
  try{first=await discoCheckLot(lot,'',fetcher)}catch(e){first=lookupFailure(e)}
  if(first.status==='verified')return verified(first);
  if(!canTryAlternate(first))return first;
  try{
   if(!road){
    road=uniqueRoadForLot(await discoSuggestions(lot,fetcher),lot);
    if(!road)return first;
    // Independently query the road too: a search for the lot alone may
    // omit other parcels associated with a shared building address.
    const matches=[...new Set((await discoSuggestions(road,fetcher)).filter(x=>x.road===road).map(x=>x.lot))];
    if(matches.length!==1||matches[0]!==lot)return first;
   }
   const alternate=await discoCheckLot(lot,road,fetcher);
   return alternate.status==='verified'?verified(alternate):alternate;
  }catch(e){
   const alternate=lookupFailure(e);
   return alternate.http_status&&[403,429,503].includes(alternate.http_status)?alternate:first;
  }
 }catch(e){return lookupFailure(e)}
}

// One bounded pass after the existing daily feed; no hourly rechecks.
import fs from 'node:fs';
import { setTimeout as delay } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';
function readJson(path,fallback){try{return JSON.parse(fs.readFileSync(path,'utf8'))}catch{return fallback}}
function propertyPlace(raw){
 if(typeof raw!=='string')return '';
 const clean=raw.trim().replace(/^\s*(?:\d+\)|물건\s*\d+:|\[물건\s*\d+\]|[①-⑳])\s*/,'').replace(/\s+/g,' ');
 const parcel=clean.match(/^.{1,100}?(?:동\d?가|[동리읍면로길가])\s*(?:산\s*)?\d+(?:-\d+)?(?=$|[\s,·(외번및/]|호림)/u);
 const address=discoCanonicalAddress(parcel?parcel[0]:clean);
 return discoAddressKind(address)?address:'';
}
async function main(){
 const path='data/disco-links.json',prior=readJson(path,{schema:1,records:{},attempts:{}});
 if(prior.schema!==1||!prior.records||!prior.attempts)throw Error('Invalid previous Disco cache; stop without overwrite');
 const seed=readJson('data/disco-address-seed.json',{addresses:[],existing:[]});
 const already=new Set(seed.existing.map(discoCanonicalAddress));
 const candidates=new Set();
 const add=raw=>{const normalized=propertyPlace(raw);if(normalized&&!already.has(normalized))candidates.add(normalized)};
 // Known public notice address that was missing from the previous seed; resolve, never assume its code.
 add('서울특별시 강서구 화곡동 58-2');
 for(const raw of seed.addresses)add(raw);
 const feed=readJson('data/feed.json',{}),court=feed.report?.court,mirror=feed.report?.pasanja;
 const active=new Set([...(court?.current_ids||[]),...(mirror?.current_ids||[])].map(String));
 const real=new Set([...(court?.records||[]).filter(x=>x.asset==='부동산').map(x=>String(x.id)),...(feed.records||[]).filter(x=>String(x.tags).includes('부동산')).map(x=>String(x.id))]);
 for(const file of ['data/details.json','data/asset-details.json']){
  const records=readJson(file,{}).records||{};
  for(const [id,r] of Object.entries(records)){
   if(!active.has(id)||!real.has(id))continue;
   for(const a of [r.address,...(Array.isArray(r.addresses)?r.addresses:[])])if(typeof a==='string')for(const p of a.split(/\s+\/\s+|;\s*/))add(p);
  }
 }
 const today=new Date(Date.now()+9*3600000).toISOString().slice(0,10);
 for(const row of readJson('data/onbid.json',{}).records||[]){
  if(row.asset!=='부동산'||row.cancelled||!row.end||row.end.slice(0,10)<today)continue;
  for(const lot of row.lots||[])add(lot.address);
 }
 const resolverVersion=x=>x==='서울특별시 강서구 화곡동 58-2'?4:3;
 const selected=[...candidates].filter(x=>!prior.records[x]&&(prior.attempts[x]?.resolver_version!==resolverVersion(x)||!prior.attempts[x]?.checked_at||Date.now()-Date.parse(prior.attempts[x].checked_at)>7*86400000));
 selected.sort((a,b)=>Number(b==='서울특별시 강서구 화곡동 58-2')-Number(a==='서울특별시 강서구 화곡동 58-2'));
 // New addresses first, capped to keep the request volume bounded.
 const limit=300;
 let attempts=0,verified=0,failures=0,consecutive=0;const counts={};
 for(const requested of selected.slice(0,limit)){
  const r=await resolveDiscoAddress(requested);attempts++;
  if(r.status==='verified'){prior.records[requested]=r;delete prior.attempts[requested];verified++;consecutive=0;}
  else{prior.attempts[requested]={resolver_version:resolverVersion(requested),status:r.status,http_status:r.http_status||null,checked_at:new Date().toISOString()};failures++;consecutive=['upstream_http','upstream_unavailable','invalid_json'].includes(r.status)?consecutive+1:0;}
  counts[r.status]=(counts[r.status]||0)+1;
  // Stop on service denial/rate limit rather than retrying or evading restrictions.
  if([403,429,503].includes(r.http_status)||consecutive>=3)break;
  await delay(750);
 }
 prior.checked_at=new Date().toISOString();prior.report={candidates:candidates.size,attempted:attempts,new_verified:verified,failed:failures,remaining:[...candidates].filter(x=>!prior.records[x]).length,status_counts:counts,complete:[...candidates].every(x=>prior.records[x])};
 fs.writeFileSync(path,JSON.stringify(prior,null,2)+'\n');
 console.log(JSON.stringify(prior.report));
}
if(process.argv[1]&&import.meta.url===pathToFileURL(process.argv[1]).href)await main();
