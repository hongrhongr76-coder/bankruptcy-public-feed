import json,os,pathlib,urllib.request,urllib.parse,urllib.error,re,datetime,time
p=pathlib.Path('data/onbid.json');data=json.loads(p.read_text())
key=os.environ['ONBID_SERVICE_KEY'];base='https://apis.data.go.kr/B010003/OnbidPbancCltrDtlSrvc2/getPbancCltrInf2'
class DetailRequestError(RuntimeError):
    def __init__(self,reason,stop=False):
        super().__init__(reason)
        self.reason=reason
        self.stop=stop

def get(m,page):
    params=dict(serviceKey=key,pbancMngNo=m,pageNo=page,numOfRows=100,resultType='json')
    try:
        with urllib.request.urlopen(base+'?'+urllib.parse.urlencode(params),timeout=20) as r:x=json.load(r)
        x=x.get('response',x)
        if str(x.get('header',{}).get('resultCode')) not in ('00','0','0000'):raise ValueError()
        b=x['body'];a=b.get('items',[])
        if isinstance(a,dict):a=a.get('item',[])
        if isinstance(a,dict):a=[a]
        return int(b['totalCount']),a or []
    except urllib.error.HTTPError as exc:
        raise DetailRequestError('HTTP '+str(exc.code),exc.code in (401,403,429,503)) from None
    except Exception as exc:
        # Only error class, never request URL, service key, response body or headers.
        raise DetailRequestError(type(exc).__name__) from None
def clean(x,n=300):return re.sub(r'[\x00-\x1f\x7f]',' ',str(x or '')).strip()[:n]
def amount(x):
    s=str(x or '').replace(',','').strip()
    if re.fullmatch(r'\d+(?:\.0+)?',s):return int(float(s))
    return None
def preserve_public_lots(previous, incoming):
    # A verified public management number is the stable identity for an individual
    # item and its memo. The detail API may return a different internal numeric ID,
    # a generic notice title, or a code instead of its readable status.
    protected=any(x.get('id_source')=='official_public_management_number' for x in previous)
    if not protected:
        return incoming, False
    merged=[]
    used=set()
    unresolved=False
    for old in previous:
        identities={str(old.get(k) or '') for k in ('id','management','api_id')} - {''}
        matches=[(i,x) for i,x in enumerate(incoming) if i not in used and str(x.get('id') or '') in identities]
        if len(matches)!=1:
            merged.append(old)
            unresolved=True
            continue
        i,new=matches[0];used.add(i)
        if old.get('id_source')!='official_public_management_number':
            merged.append({**old,**{k:v for k,v in new.items() if v not in ('',None)}})
            continue
        # Only a confirmed ID match may refresh numeric price/result fields.
        # Preserve explicit public identity/vehicle name and location semantics.
        item=dict(old)
        for k in ('price','appraisal'):
            if new.get(k) is not None:item[k]=new[k]
        if new.get('name'):item['api_name']=new['name']
        if new.get('address'):item['api_address']=new['address']
        status=new.get('status') or ''
        if re.fullmatch(r'\d+',status):
            item['api_status_code']=status
        elif status:
            item['status']=status
        merged.append(item)
    # An unmatched response may be the same item under a different ID.
    # Do not silently replace a verified lot or create an ambiguous duplicate.
    return merged, unresolved or len(used)!=len(incoming)

rows=data['records'];groups={}
for r in rows:
    m=r.get('management','')
    if re.fullmatch(r'[0-9-]{6,40}',m):groups.setdefault(m,[]).append(r)
ok=fail=identity_pending=attempted=matched_rounds=unmatched_groups=consecutive_failures=0
stop_reason=None
failure_counts={}
CONSECUTIVE_LIMIT=5
now=datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).isoformat()
for m,rs in sorted(groups.items(),key=lambda kv: max(r.get('end','') for r in kv[1]),reverse=True)[:350]:
    attempted+=1
    try:
        total,raw=get(m,1)
        if total>3000:raise ValueError()
        for page in range(2,(total+99)//100+1):
            t,a=get(m,page)
            if t!=total:raise ValueError()
            raw+=a
        if len(raw)!=total:raise ValueError()
        group_matched=0
        for r in rs:
            matched=[x for x in raw if str(x.get('pbctNo',''))==r['bid'] and str(x.get('onbidPbancNo',''))==r['no']]
            if not matched:continue
            group_matched+=1
            lots=[]
            for x in matched:
                lots.append(dict(id=clean(x.get('onbidCltrno') or x.get('cltrMngNo'),60),name=clean(x.get('onbidCltrNm')),address=clean(x.get('cltrAdr')),category=clean(x.get('cltrUsgSclsCtgrNm') or x.get('cltrUsgMclsCtgrNm'),80),price=amount(x.get('lowstBidPrcIndctCont')),appraisal=amount(x.get('apslEvlAmt')),status=clean(x.get('pbctStatNm'),40)))
            lots,pending=preserve_public_lots(r.get('lots') or [],lots)
            if pending:identity_pending+=1
            if lots!=r.get('lots'):r['updatedAt']=now
            r['lots']=lots
        consecutive_failures=0
        matched_rounds+=group_matched
        if group_matched:ok+=1
        else:unmatched_groups+=1
    except Exception as exc:
        fail+=1
        consecutive_failures+=1
        reason=exc.reason if isinstance(exc,DetailRequestError) else type(exc).__name__
        failure_counts[reason]=failure_counts.get(reason,0)+1
        if isinstance(exc,DetailRequestError) and exc.stop:
            stop_reason='service access or availability response: '+reason
        elif consecutive_failures>=CONSECUTIVE_LIMIT:
            stop_reason='consecutive detail failures: '+str(CONSECUTIVE_LIMIT)
        if stop_reason:
            print('Detail collection paused:',stop_reason,'attempted:',attempted)
            break
    time.sleep(.12)
data['detail_status']=dict(checked_at_kst=now,verified=ok,failed=fail,eligible=len(groups),public_identity_pending_rounds=identity_pending,attempted=attempted,not_attempted=len(groups)-attempted,matched_rounds=matched_rounds,unmatched_response_groups=unmatched_groups,stop_reason=stop_reason,failure_counts=failure_counts)
p.write_text(json.dumps(data,ensure_ascii=False,indent=1))
print('Detail notices verified:',ok,'failed:',fail,'eligible:',len(groups),'attempted:',attempted,'not attempted:',len(groups)-attempted,'unmatched groups:',unmatched_groups,'matched rounds:',matched_rounds,'failure counts:',failure_counts,'public identity reconciliation pending rounds:',identity_pending,'rounds with lots:',sum(bool(r.get('lots')) for r in rows))
