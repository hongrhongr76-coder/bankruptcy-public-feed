"""Recover asset labels from archived public PDFs only. Never fetch court lists or replace known metadata."""
import concurrent.futures, datetime, json, re, subprocess, tempfile, hashlib, os
os.environ.setdefault("OMP_THREAD_LIMIT","1")
PARSER_VERSION=2
from pathlib import Path

ROOT=Path('data/notice-pdfs')
REPORT=Path('data/asset-details.json')
KST=datetime.timezone(datetime.timedelta(hours=9))
PROVINCE=r'(?:전남광주통합특별시|서울(?:특별시|시)?|부산(?:광역시)?|대구(?:광역시)?|인천(?:광역시|시)?|광주(?:광역시)?|대전(?:광역시)?|울산(?:광역시)?|세종(?:특별자치시)?|경기(?:도)?|강원(?:특별자치도|도)?|충북|충남|전북|전남|경북|경남|충청북도|충청남도|전라북도|전라남도|전북특별자치도|경상북도|경상남도|제주(?:특별자치도|도)?)'
# A full province and place name plus a real street or parcel number are required.
ADDRESS=re.compile(r'(?<![가-힣])('+PROVINCE+r'\s+(?:[가-힣0-9.·-]+\s+){0,6}?[가-힣0-9.·-]+[동리읍면로길가]\s*(?:산\s*)?\d{1,5}(?:-\d{1,5})?(?:\s+제?\s*\d{1,5}(?:동|층|호)) {0,0})(?![\d,])'.replace(' {0,0}','{0,3}'))
HEAD=re.compile(r'^\s*(?:제\s*)?[1-3]\s*[.)．]\s*(?:본건\s*)?(?:(?:매각|공매|환가|처분)\s*(?:대상|부동산)|대상\s*자산)[^\n]{0,100}',re.M)
STOP=re.compile(r'^\s*(?:제\s*)?[2-9]\s*[.)．]\s*(?:입찰|매각\s*(?:방법|조건|가격|대금)|공매\s*(?:방법|조건|가격)|공고|개요|최저|계약|유의|환가|대금|일정)[^\n]+|^\s*(?:[가-하]\.\s*)?(?:입찰장소|입찰\s*방법|파산관재인\s*사무실|매각\s*방법|공매\s*일시)\s*[:：]?',re.M)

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
    lines=s.splitlines()
    expanded=list(lines)
    for i,line in enumerate(lines[:-1]):
        for m in re.finditer(PROVINCE+r' [가-힣]+(?: [가-힣]+){0,6}',line):
            fragment=m[0]
            if len(fragment)<7 or re.search(r'소재|채무자|소유|관재인',fragment):continue
            # Only join fragments from the same aligned table column. Never join money columns.
            pos=m.start()
            for nxt in lines[i+1:i+4]:
                if not nxt.strip():continue
                col=next((v for v in re.finditer(r'\S(?:[^\n]*?\S)?(?=\s{2,}|$)',nxt) if abs(v.start()-pos)<=2),None)
                if not col:continue
                coltext=col[0]
                if re.match(r'\d{1,3},\d',coltext):break
                c=re.match(r'((?:[가-힣]{1,15}\s+){0,5}(?:산\s*)?\d{1,5}(?:-\d{1,5})?)(?![\d,])(?:\s|\(|$)',coltext)
                if not c:break
                if re.match(r'[면읍리동]\s',c[1]) and not re.search(r'[시군구동리읍면로길가]$|산$',fragment):
                    expanded.append(fragment+c[1])
                elif re.search(r'[시군구동리읍면로길가]$|산$',fragment):
                    expanded.append(fragment+' '+c[1])
                break
    for line in expanded:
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
    # A table's column headings are not an asset name. Reject only multi-label combinations.
    headers=(r'연\s*식',r'모델\s*연도',r'차량\s*번호',r'차\s*종',r'주행\s*거리',r'사이즈\s*\([^)]*\)',r'수량\s*\([^)]*\)',r'자수',r'비고')
    if sum(bool(re.search(h,s)) for h in headers)>=2:return ''
    if len(s)<2 or len(s)>70 or re.search(r'등록번호|차대번호|전화번호|주민등록|법인등록|관재인|채무자\s*소유|연락처|^\d+[,.]?\d*$',s):return ''
    return s if re.search(r'[가-힣A-Za-z]',s) else ''

def table_items(s,asset):
    lines=s.splitlines()
    for i,line in enumerate(lines):
        if re.search(r'(?:순\s*번|연\s*번|번\s*호|자산\s*번호)\s+(?:품\s*명|품\s*목(?:명)?|물품명|내\s*역|자산명|내용|항\s*목|명\s*칭|차\s*명|차\s*종|도메인|특허명|상표명|종목명|회원권명)\b',line):
            names=[]
            for row in lines[i+1:i+70]:
                m=re.match(r'^\s*(\d{1,3})\s{2,}(.+?)(?:\s{2,}|$)',row)
                if not m or int(m[1])!=len(names)+1:continue
                n=safe_item(m[2]);
                if not n:break
                names.append(n)
            if names:return names[0]+(' 외' if len(names)>1 else '')
        if '차량' in asset and re.search(r'^\s*차\s*(?:량\s*)?(?:명|종)\s{2,}.*(?:자동차등록번호|등록번호|연\s*식)',line):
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
        for line in s.splitlines():
            m=re.match(r'^\s*주식\s{2,}((?:㈜|주식회사)\s*[가-힣A-Za-z0-9·]+)\s{2,}([\d,]+\s*주)\b',line)
            if m:return clean(m[1]+' 주식 '+m[2])
        m=re.search(r'([가-힣]+공제조합\s+조합원\s*지분(?:\([^)]{2,35}\))?)',t)
        if m:return safe_item(m[1])
        m=re.search(r'(주식회사\s+[가-힣A-Za-z0-9·() -]{1,26}?)\s*의\s*(비상장\s*)?(보통주식|우선주식|주식)\s*([\d,]+주)',t.replace('주 식','주식'))
        if m:return clean(m[1]+' '+(m[2] or '')+m[3]+' '+m[4])
    if '지식재산권' in asset:
        m=re.search(r'(특허권\s*\d+건(?:\s*및\s*디자인권\s*\d+건)?)',t)
        if m:return clean(m[1])
        for line in s.splitlines():
            m=re.match(r'^\s*특허\s{2,}(.+?)\s{2,}(?:제)?\d{2}-\d{6,}',line)
            if m:return safe_item(m[1]+' 특허권'+(' 외' if len(re.findall(r'^\s*특허\s{2,}',s,re.M))>1 else ''))
    if '채권' in asset:
        for line in s.splitlines():
            m=re.match(r'^\s*(공사미수금|단기대여금|판결금|매출채권|대여금채권)\s{2,}',line)
            if m:return m[1]
            m=re.search(r'\s{2,}(사채)\s{2,}[\d,]+\s*원',line)
            if m:return m[1]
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
        # Some PDFs mix a machine-readable cover with image-only asset tables.
        if 'Not Supported Object' in text:return id,{},'source_object_missing',digest
        if sum(c.isalnum() for c in text)<80 or (not result and sum(c.isalnum() for c in text)<1800):
            with tempfile.TemporaryDirectory() as tmp:
                run(['pdftoppm','-f','1','-l','2','-r','180','-png',str(p),str(Path(tmp)/'page')],60)
                pages=sorted(Path(tmp).glob('page-*.png'))
                outputs=[]
                # First-page results avoid unnecessary OCR of procedural pages.
                a=b={}
                for x in pages:
                    outputs.append([run(['tesseract',str(x),'stdout','-l','kor+eng','--psm',mode],90) for mode in ['3','6']])
                    a,b=[parse('\n'.join(p[i] for p in outputs),r['tags']) for i in range(2)]
                    if a and a==b:break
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
    # Retry new-parser failures, newest first; subsequent runs rotate older uncompleted records.
    eligible.sort(key=lambda r:(attempts.get(str(r['id']),{}).get('parser_version',0)==PARSER_VERSION, attempts.get(str(r['id']),{}).get('at','') if attempts.get(str(r['id']),{}).get('parser_version',0)==PARSER_VERSION else '',-int(r['id'])))
    def needs_retry(r):
        key=str(r['id'])
        if key in records:return False
        old_attempt=attempts.get(key,{})
        if old_attempt.get('status') in ('source_object_missing','source_attachment_missing'):
            # Revisit once a replacement source PDF is archived; don't repeatedly OCR an unchanged broken original.
            try:return hashlib.sha256((ROOT/(key+'.pdf')).read_bytes()).hexdigest()!=old_attempt.get('pdf_sha256')
            except OSError:return False
        return True
    selected=[r for r in eligible if needs_retry(r)][:12]
    stamp=datetime.datetime.now(KST).isoformat(); n=0
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        for id,result,status,digest in ex.map(one,selected):
            attempts[id]={'at':stamp,'status':status,'pdf_sha256':digest,'parser_version':PARSER_VERSION}
            if result:records.setdefault(id,result);n+=1
            print(id,status,flush=True)
    REPORT.write_text(json.dumps({'schema':1,'checked_at':datetime.datetime.now(KST).isoformat(),'records':records,'attempts':attempts},ensure_ascii=False,separators=(',',':'))+'\n')
    print('attempted',len(selected),'new asset fields',n,'total',len(records),flush=True)
if __name__=='__main__':main()
