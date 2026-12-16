import os,json,urllib.request,urllib.parse,datetime,re,pathlib,time
KEY=os.environ.get('ONBID_SERVICE_KEY')
if not KEY: raise SystemExit('Missing ONBID_SERVICE_KEY')
KST=datetime.timezone(datetime.timedelta(hours=9))
now=datetime.datetime.now(KST)
base='https://apis.data.go.kr/B010003/OnbidPbancListSrvc2/getPbancList2'
def req(params):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(base+'?'+urllib.parse.urlencode(dict(params,serviceKey=KEY)),timeout=35) as r:
                x=json.load(r)
            x=x.get('response',x)
            if str(x.get('header',{}).get('resultCode')) not in ('00','0','0000'): raise ValueError('API code '+re.sub(r'[^0-9A-Za-z_]','',str(x.get('header',{}).get('resultCode','unknown')))[:20])
            return x['body']
        except Exception as exc:
            if attempt==2:
                print('Request failed:',params.get('cltrTypeCd'),params.get('opbdDtStart'),params.get('opbdDtEnd'),params.get('pageNo'),type(exc).__name__,getattr(exc,'code',''),str(exc) if isinstance(exc,ValueError) else '')
                raise RuntimeError('Onbid request failed (credentials not logged)') from None
            time.sleep(2)
def norm(x):
    s=re.sub(r'[^0-9]','',str(x or ''))
    if len(s)<8:return ''
    return s[:4]+'-'+s[4:6]+'-'+s[6:8]+(' '+s[8:10]+':'+s[10:12] if len(s)>=12 else '')
def items(b):
    a=b.get('items',[])
    if isinstance(a,dict):a=a.get('item',[])
    if isinstance(a,dict):a=[a]
    return a or []
out={};counts={};coverage=[]
window_start=now.date()-datetime.timedelta(days=30)
window_end=now.date()+datetime.timedelta(days=365)
types=[('0001','부동산'),('0002','차량/중장비'),('0003','동산/비품/재고')]
def collect_window(code,asset,start,end):
    p=dict(pageNo=1,numOfRows=100,resultType='json',cltrTypeCd=code,prptDivCd='0013',opbdDtStart=start.strftime('%Y%m%d'),opbdDtEnd=end.strftime('%Y%m%d'))
    first=req(p);total=int(first['totalCount']);raw=[]
    for page in range(1,max(1,(total+99)//100)+1):
        b=first if page==1 else req(dict(p,pageNo=page))
        if int(b['totalCount'])!=total:raise RuntimeError('Changing Onbid count')
        raw.extend(items(b))
    if len(raw)!=total:raise RuntimeError('Incomplete Onbid pagination')
    if total>100:
        again=req(p)
        if int(again['totalCount'])!=total or [(str(x.get('onbidPbancNo')),str(x.get('pbctNo'))) for x in items(again)] != [(str(x.get('onbidPbancNo')),str(x.get('pbctNo'))) for x in items(first)]:raise RuntimeError('Changing Onbid list')
    verified={}
    for x in raw:
        no=str(x.get('onbidPbancNo') or '');bid=str(x.get('pbctNo') or '')
        if not re.fullmatch(r'\d{1,12}',no) or not re.fullmatch(r'\d{1,12}',bid):raise RuntimeError('Missing notice or bid ID')
        title=str(x.get('onbidPbancNm',''))
        court=re.search(r'[가-힣]{2,12}(?:회생법원|지방법원)(?: [가-힣]{2,8}지원)?',str(x.get('orgNm',''))+' '+title)
        a=asset
        for label,words in [('지식재산권',('특허','상표','지식재산')),('지분/주식',('주식','출자증권')),('채권',('채권',)),('회원권',('회원권',))]:
            if any(w in title for w in words):a=label;break
        row=dict(no=no,bid=bid,management=str(x.get('pbancMngNo') or ''),asset=a,court=court.group() if court else '관할 미확인',posted=norm(x.get('pbancYmd'))[:10],start=norm(x.get('cltrBidBgngDt')),end=norm(x.get('cltrBidEndDt')),opening=norm(x.get('cltrOpbdDt')),round=str(x.get('pbctsn') or x.get('pbctNsq') or ''))
        verified[no+':'+bid]=row
    return total,verified,len(raw)
# Verify the near-term period for all three types first. Further windows are only
# attempted while the service remains reachable; do not repeatedly hit a failing range.
windows=[];start=window_start
while start<=window_end:
    end=min(start+datetime.timedelta(days=29),window_end)
    windows.append((start,end))
    start=end+datetime.timedelta(days=1)
paused=set()
for idx,(start,end) in enumerate(windows):
    for code,asset in types:
        scope=dict(asset_code=code,opening_from=start.isoformat(),opening_to=end.isoformat())
        if code in paused:
            coverage.append(dict(scope,complete=False,error='Not checked after service connection failure'))
            continue
        try:
            total,verified,raw_count=collect_window(code,asset,start,end)
            out.update(verified);counts[code]=counts.get(code,0)+total
            coverage.append(dict(scope,reported_total=total,verified_rows=raw_count,unique_rounds=len(verified),duplicates=total-len(verified),pages=max(1,(total+99)//100),complete=True))
        except Exception as exc:
            coverage.append(dict(scope,complete=False,error=type(exc).__name__))
            print('Range not verified:',code,start.isoformat(),end.isoformat(),type(exc).__name__)
            if idx>=2:paused.add(code)
path=pathlib.Path('data/onbid.json');path.parent.mkdir(exist_ok=True)
old={};prior={}
if path.exists():
    prior=json.loads(path.read_text())
    old={x['no']+':'+x['bid']:x for x in prior['records']}
verified_scopes=[x for x in coverage if x['complete']]
if not verified_scopes:raise RuntimeError('No Onbid scope verified; preserving previous feed')
for k,row in out.items():
    previous=old.get(k,{})
    # A missing value in a later list response must not erase established details.
    merged={**previous,**{f:v for f,v in row.items() if v not in ('',None) or not previous.get(f)}}
    merged['updatedAt']=previous.get('updatedAt',now.isoformat()) if all(previous.get(f)==v for f,v in merged.items() if f!='updatedAt') else now.isoformat()
    old[k]=merged
path.write_text(json.dumps(dict(prior,schema=1,checked_at_kst=now.isoformat(),window_start=window_start.isoformat(),window_end=window_end.isoformat(),counts=counts,current_count=len(out),current_notice_count=len({r['no'] for r in out.values()}),scope='official API / bankruptcy assets / all three asset codes / required opening-date range; not all historical notices or award results',coverage_complete=all(x['complete'] for x in coverage),coverage=coverage,records=list(old.values())),ensure_ascii=False,indent=1))
print('Verified paginated notice rounds:',counts,'unique:',len(out),'preserved:',len(old))
