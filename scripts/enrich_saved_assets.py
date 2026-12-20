"""Recover asset labels from archived public PDFs only. Never fetch court lists or replace known metadata."""
import concurrent.futures, datetime, json, re, subprocess, tempfile, hashlib
from pathlib import Path

ROOT=Path('data/notice-pdfs')
REPORT=Path('data/asset-details.json')
KST=datetime.timezone(datetime.timedelta(hours=9))
PROVINCE=r'(?:서울(?:특별시|시)?|부산(?:광역시)?|대구(?:광역시)?|인천(?:광역시|시)?|광주(?:광역시)?|대전(?:광역시)?|울산(?:광역시)?|세종(?:특별자치시)?|경기(?:도)?|강원(?:특별자치도|도)?|충북|충남|전북|전남|경북|경남|충청북도|충청남도|전라북도|전라남도|전북특별자치도|경상북도|경상남도|제주(?:특별자치도|도)?)'
# A full province and place name plus a real street or parcel number are required.
ADDRESS=re.compile(r'(?<![가-힣])('+PROVINCE+r'\s+(?:[가-힣0-9.·-]+\s+){0,6}?[가-힣0-9.·-]+[동리읍면로길가]\s*(?:산\s*)?\d{1,5}(?:-\d{1,5})?(?:\s+제?\s*\d{1,5}(?:동|층|호)) {0,0})(?!\d)'.replace(' {0,0}','{0,3}'))
HEAD=re.compile(r'^\s*(?:제\s*)?1\s*[.)．]\s*(?:매각|공매|환가|처분)\s*대상[^\n]{0,100}',re.M)
STOP=re.compile(r'^\s*(?:제\s*)?2\s*[.)．]\s*[^\n]+|^\s*(?:[가-하]\.\s*)?(?:입찰장소|입찰\s*방법|파산관재인\s*사무실|매각\s*방법|공매\s*일시)\s*[:：]?',re.M)

def clean(s): return re.sub(r'\s+',' ',s).strip(' \t:：,;')

def section(text):
    t=text.replace('\u3000',' ').replace('\r','').replace('\f','\n')
    m=HEAD.search(t)
    if m:
        start=m.start(); s=t[start:]; stop=STOP.search(s,m.end()-start)
        return s[:stop.start()] if stop else '\n'.join(s.splitlines()[:80])
    # Alternative headings must explicitly identify the sale asset, not the debtor or office.
    m=re.search(r'^\s*(?:매각\s*대상(?:\s*자산|\s*부동산|\s*물건)?|부동산(?:의)?\s*표시|토지(?:의)?\s*표시|건물(?:의)?\s*표시)\s*[:：]?[^\n]*',t,re.M)
    if not m:return ''
    s=t[m.start():]; stop=STOP.search(s,m.end()-m.start())
    return s[:stop.start()] if stop else '\n'.join(s.splitlines()[:60])

def addr_list(s):
    hits=[]; alternatives=[]
    for line in s.splitlines():
        if re.search(r'입찰장소|관재인|법무법인|변호사|채무자\s*주소|본점\s*주소|연락처|사무실|우편접수',line):continue
        # Alternate road address is not another lot.
        road_alt=bool(re.search(r'도로명\s*주소',line))
        for m in ADDRESS.finditer(line):
            val=clean(m[1]);val=re.sub(r'산\s+(?=\d)','산',val)
            if len(val)>130:continue
            bucket=alternatives if road_alt else hits
            if val not in bucket:bucket.append(val)
    # Reject excessive or ambiguous result sets, preserve multiple explicitly listed properties.
    vals=hits or alternatives
    return vals if 0<len(vals)<=80 else []

def safe_item(s):
    s=clean(s)
    if len(s)<2 or len(s)>70 or re.search(r'등록번호|차대번호|전화번호|주민등록|법인등록|관재인|채무자\s*소유|연락처|^\d+[,.]?\d*$',s):return ''
    return s if re.search(r'[가-힣A-Za-z]',s) else ''

def table_items(s,asset):
    lines=s.splitlines()
    for i,line in enumerate(lines):
        if re.search(r'(?:순\s*번|연\s*번|번\s*호)\s+(?:품\s*명|품목(?:명)?|물품명|내용|항\s*목|명\s*칭|차\s*명|차\s*종|도메인|특허명|상표명|종목명|회원권명)\b',line):
            names=[]
            for row in lines[i+1:i+70]:
                m=re.match(r'^\s*(\d{1,3})\s{2,}(.+?)(?:\s{2,}|$)',row)
                if not m or int(m[1])!=len(names)+1:continue
                n=safe_item(m[2]);
                if not n:break
                names.append(n)
            if names:return names[0]+(' 외' if len(names)>1 else '')
        if '차량' in asset and re.search(r'^\s*차\s*(?:명|종)\s{2,}.*(?:자동차등록번호|등록번호|연\s*식)',line):
            names=[]
            for row in lines[i+1:i+15]:
                cols=re.split(r'\s{2,}',row.strip());
                if len(cols)>=3 and re.search(r'\d{2,3}[가-힣]\s*\d{4}',cols[1]):
                    n=safe_item(cols[0]);
                    if n:names.append(n)
            if names:return names[0]+(' 외' if len(names)>1 else '')
    return ''

def item_name(s,asset):
    tbl=table_items(s,asset)
    if tbl:return tbl
    for line in s.splitlines():
        m=re.search(r'^\s*(?:차\s*명|차량명|품목명|물품명|물건명|품명|특허명|발명의 명칭|상표명|회원권명|종목명|주식명|채권 종류)\s*(?::|：|\s{2,})\s*(.{2,70}?)\s*$',line)
        if m:
            n=safe_item(m[1]);
            if n:return n
    t=clean(s)
    # Explicit attachment title or sale item, not a guessed product based on context.
    m=re.search(r'(?:첨부문서|첨부자료|별첨)\s*(?:제\s*\d+\s*)?([가-힣A-Za-z0-9 /·()]{2,50}?)\s*목록\s*(?:자산|물품|일체)',t)
    if m:
        n=safe_item(m[1]);
        if n:return n
    if '지분/주식' in asset:
        m=re.search(r'(주식회사\s+[가-힣A-Za-z0-9·() -]{1,26}?)\s*의\s*(비상장\s*)?(보통주식|우선주식|주식)\s*([\d,]+주)',t.replace('주 식','주식'))
        if m:return clean(m[1]+' '+(m[2] or '')+m[3]+' '+m[4])
    if '채권' in asset:
        m=re.search(r'(개인회생채권|물품대금채권|대여금채권|매출채권|임대차보증금\s*반환채권|구상금채권|손해배상채권|공사대금채권)',t)
        if m:return m[1]
    m=re.search(r'^(?:제\s*)?1\s*[.)．]\s*(?:매각|공매|환가|처분)\s*대상(?:\s*자산|\s*물건)?\s*[:：–-]\s*([^\n]{2,70})',s,re.M)
    if m:
        v=safe_item(re.sub(r'\(사진\s*별첨\)','',m[1]));
        if v and v not in ('제품','차량','동산','자산','기타','별첨','물품'):return v
    return ''

def parse(text,asset):
    s=section(text)
    if not s:return {}
    if '부동산' in asset:
        a=addr_list(s)
        return {'addresses':a} if a else {}
    n=item_name(s,asset)
    return {'itemName':n} if n else {}

def run(cmd,timeout):
    return subprocess.run(cmd,capture_output=True,timeout=timeout,check=True).stdout.decode('utf-8','replace')

def one(r):
    id=str(r['id']); p=ROOT/(id+'.pdf');stamp=datetime.datetime.now(KST).isoformat()
    try:
        raw=p.read_bytes()
        if not raw.startswith(b'%PDF-') or len(raw)>24_000_000:return id,{},'invalid_pdf',None
        digest=hashlib.sha256(raw).hexdigest()
        text=run(['pdftotext','-f','1','-l','6','-layout',str(p),'-'],25)
        result=parse(text,r['tags'])
        if result:return id,{**result,'source':'pdf_text','checked_at':stamp,'pdf_sha256':digest},'extracted',digest
        if sum(c.isalnum() for c in text)<80:
            with tempfile.TemporaryDirectory() as tmp:
                run(['pdftoppm','-f','1','-l','2','-r','220','-png',str(p),str(Path(tmp)/'page')],40)
                pages=sorted(Path(tmp).glob('page-*.png'))
                outputs=[]
                for mode in ['3','6']:
                    outputs.append('\n'.join(run(['tesseract',str(x),'stdout','-l','kor+eng','--psm',mode],60) for x in pages))
                a,b=[parse(t,r['tags']) for t in outputs]
                # Exact agreement is necessary; label OCR results as requiring original verification.
                same={k:v for k,v in a.items() if v and b.get(k)==v}
                if same:return id,{**same,'source':'ocr_agreement','checked_at':stamp,'pdf_sha256':digest},'ocr_extracted_review',digest
                return id,{},'ocr_review_required',digest
        return id,{},'asset_section_review_required',digest
    except Exception as e:
        return id,{},'extract_'+type(e).__name__,None

def main():
    feed=json.loads(Path('data/feed.json').read_text());old=json.loads(REPORT.read_text()) if REPORT.exists() else {}
    records=old.get('records',{}); attempts=old.get('attempts',{})
    eligible=[r for r in feed['records'] if (ROOT/(str(r['id'])+'.pdf')).is_file() and '취소 표기' not in r['title'] and '정정 표기' not in r['title']]
    for r in feed.get('report',{}).get('court',{}).get('records',[]):
        id=r['id']
        if id not in {x['id'] for x in eligible} and (ROOT/(str(id)+'.pdf')).is_file() and '취소' not in r.get('title','') and not any(x['id']==id for x in feed['records']):eligible.append({'id':id,'tags':r['asset'],'title':r['title']})
    eligible.sort(key=lambda r:(bool(attempts.get(str(r['id']))), attempts.get(str(r['id']),{}).get('at',''),-r['id']))
    selected=[r for r in eligible if str(r['id']) not in records][:100]
    stamp=datetime.datetime.now(KST).isoformat(); n=0
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for id,result,status,digest in ex.map(one,selected):
            attempts[id]={'at':stamp,'status':status,'pdf_sha256':digest}
            if result:records.setdefault(id,result);n+=1
            print(id,status,flush=True)
    REPORT.write_text(json.dumps({'schema':1,'checked_at':datetime.datetime.now(KST).isoformat(),'records':records,'attempts':attempts},ensure_ascii=False,separators=(',',':'))+'\n')
    print('attempted',len(selected),'new asset fields',n,'total',len(records),flush=True)
if __name__=='__main__':main()
