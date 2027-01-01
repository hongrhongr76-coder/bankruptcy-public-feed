"""Conservative PDF enrichment. Only explicitly labelled asset addresses and unambiguous bid tables are published."""
import json,re,subprocess,tempfile,urllib.request,datetime,concurrent.futures,hashlib,sys
from pathlib import Path
BASE='https://pub-1d31fbeccd2a487890cf402c2a380ea2.r2.dev/pdfs/'
DATE=r'(20\d\d)\s*[.년]\s*(\d{1,2})\s*[.월]\s*(\d{1,2})\s*[.일]?'
AMOUNT=r'(\d{1,3}(?:,\d{3})+|0)'
PROVINCE=r'(?:서울(?:특별시|시)?|부산(?:광역시)?|대구(?:광역시)?|인천(?:광역시|시)?|광주(?:광역시)?|대전(?:광역시)?|울산(?:광역시)?|세종(?:특별자치시)?|경기(?:도)?|강원(?:특별자치도|도)?|충북|충남|전북|전남|경북|경남|충청북도|충청남도|전라북도|전라남도|전북특별자치도|경상북도|경상남도|제주(?:특별자치도|도)?)'
ADDR=re.compile(r'^\s*(?:부동산\s*)?소재지\s+('+PROVINCE+r'\s+[가-힣0-9\s]{2,42}?(?:[동리읍면로길가])\s*(?:산\s*)?\d+(?:-\d+)?)(?=\s|,|$)',re.M)
TABLE_PRICE=re.compile(r'^최저(?:가)?(?:입찰|매각|응찰)(?:금액|가격|가액|금|가)(?:\(원\)|\(만원\))?$')
TABLE_DATE=re.compile(r'^입찰(?:서)?(?:제출)?(?:마감)?(?:일시|일자|일|기한)$')
TABLE_DAY=re.compile(r'(20\d{2})\s*[.년/-]\s*(\d{1,2})\s*[.월/-]\s*(\d{1,2})\s*[.일]?')
def parse_exact_table(text):
 # Read labelled columns, not the nearest number. Never identify an opening
 # date or a deposit as the closing date or minimum price.
 lines=text.replace('，',',').splitlines()
 # Individually sold/multi-price offerings are unsafe to collapse to one series.
 blocked=re.search(r'개별\s*입찰|개별\s*매각|물건별|추가\s*현금|반환채무',text)
 asset_section=re.split(r'\n\s*2\s*[.]',text,maxsplit=1)[0]
 single_unit=len(set(re.findall(r'제?\s*\d+\s*층\s*제?\s*\d+\s*호',asset_section)))==1
 if blocked and not single_unit:return []
 if re.search(r'물건별|추가\s*현금',text):return []
 candidates=[]
 for i,line in enumerate(lines):
  cols=re.split(r'[ \t]{2,}',line.strip())
  heads=[re.sub(r'\s+','',x) for x in cols]
  if not heads or heads[0] not in ('회차','차수','횟수'):continue
  if any(re.search(r'물건|자산|품목|소재지|지번|번호',x) for x in heads[1:]):continue
  pi=[j for j,x in enumerate(heads) if TABLE_PRICE.fullmatch(x)]
  di=[j for j,x in enumerate(heads) if TABLE_DATE.fullmatch(x)]
  if len(pi)!=1 or len(di)!=1:continue
  p,d=pi[0],di[0]
  unit=10000 if '(만원)' in heads[p] else 1
  rows=[];invalid=False
  for row in lines[i+1:i+50]:
   if not row.strip():continue
   fields=re.split(r'[ \t]{2,}',row.strip())
   numbered=bool(re.fullmatch(r'(?:제\s*)?\d{1,2}\s*(?:회차|차|회)?',fields[0]))
   if not numbered:
    if rows:break
    continue
   if len(fields)<=max(p,d):invalid=True;break
   n=int(re.search(r'\d+',fields[0])[0])
   dates=list(TABLE_DAY.finditer(fields[d]))
   if len(dates)!=1 or re.search(r'~|～|부터',fields[d]):invalid=True;break
   try:day=datetime.date(*map(int,dates[0].groups())).isoformat()
   except ValueError:invalid=True;break
   # Allow an explicit per-cell 만원 suffix, but never double-multiply.
   mp=re.fullmatch(r'(?:금\s*)?(\d{1,3}(?:,\d{3})+|\d+)\s*(만\s*원|원)?',fields[p])
   if not mp:invalid=True;break
   if unit==10000 and mp[2]=='원':invalid=True;break
   price=int(mp[1].replace(',',''))*(10000 if mp[2] and re.sub(r'\s+','',mp[2])=='만원' else unit)
   if not 0<price<=10**14:invalid=True;break
   rows.append([day,price,n])
  if not invalid and len(rows)>=2 and [x[2] for x in rows]==list(range(1,len(rows)+1)) and all(a[0]<=b[0] and a[1]>=b[1] for a,b in zip(rows,rows[1:])):candidates.append(rows)
 if candidates and all(x==candidates[0] for x in candidates):return candidates[0]
 return []
def parse(text):
 text=text.replace('，',',')
 # Only accept an unambiguous single asset address in the asset section, before bidding instructions.
 section=re.split(r'\n\s*2\s*[.]\s*(?:입찰|매각|최저)',text,maxsplit=1)[0]
 addresses=set(ADDR.findall(section))
 result={}
 if len(addresses)==1: result['address']=addresses.pop().strip()
 exact=parse_exact_table(text)
 if exact:
  result['rounds']=exact
  return result
 # Do not infer price for multiple properties or cash-only/assumption conditions.
 if re.search(r'개별\s*입찰|개별\s*매각|물건별|추가\s*현금|보증금\s*반환채무|단위\s*[:：]?\s*만원|최저입찰가\s*\(만원\)',text): return result
 rows=[]
 for i,line in enumerate(text.splitlines()):
  if not re.search(r'최저\s*(?:입찰|매각)\s*(?:금액|가격|가)',line):continue
  if not re.search(r'회\s*차|회\s*수|입찰\s*(?:일시|마감|기한)',line):continue
  for row in text.splitlines()[i+1:i+35]:
   m=re.match(r'^\s*(\d{1,2})\s*(?:회차|차|회)?\s+'+DATE+r'\s*(?:\([^)]*\))?\s*(?:\d{1,2}:\d{2}|\d{1,2}시)?\s*(?:금\s*)?'+AMOUNT+r'(?:원)?(?:\s|$)',row)
   if not m:continue
   n,y,mo,d,price=m.groups()
   try: day=datetime.date(int(y),int(mo),int(d)).isoformat()
   except ValueError:continue
   rows.append([day,int(price.replace(',','')),int(n)])
  if rows:break
 if len(re.findall(r'^\s*1\s*(?:회차|차|회)?\s+20\d\d\s*[.년]',text,re.M))>1:return result
 if len(rows)>=2 and [r[2] for r in rows]==list(range(1,len(rows)+1)) and all(a[0]<=b[0] and a[1]>=b[1] for a,b in zip(rows,rows[1:])):result['rounds']=rows
 return result
def extract_schedule(text):
 lines=text.splitlines(); candidates=[]
 for i,line in enumerate(lines):
  header=re.search(r'입찰\s*(?:마감\s*일시|마감일|일시|기한|일자)',line)
  if not header:continue
  after=re.search(r'개찰\s*(?:일시|일자|일)|최저\s*입찰|입찰보증금',line[header.end():])
  boundary=header.end()+after.start() if after else len(line)+80
  if not re.search(r'회\s*차|차\s*수|최저\s*입찰',' '.join(lines[max(0,i-2):i+3])):continue
  rows=[]
  for row in lines[i+1:i+30]:
   m=re.match(r'^\s*(?:제\s*)?(\d{1,2})\s*(?:회차|차|회)?\s+',row)
   if not m:continue
   dm=re.search(DATE,row)
   if not dm or row[m.end():dm.start()].strip() or dm.start()<max(0,header.start()-8) or dm.start()>=boundary:continue
   # A range cannot be reduced to its first date.
   if re.search(r'~|～|부터',row):continue
   try:day=datetime.date(*map(int,dm.groups())).isoformat()
   except ValueError:continue
   rows.append([day,None,int(m[1])])
  if rows and [r[2] for r in rows]==list(range(1,len(rows)+1)) and all(a[0]<=b[0] for a,b in zip(rows,rows[1:])):candidates.append(rows)
 if candidates and all(x==candidates[0] for x in candidates):return candidates[0]
 return []
def extract_item(text):
 section=re.split(r'\n\s*2\s*[.]\s*(?:입찰|매각|최저)',text,maxsplit=1)[0]
 for line in section.splitlines():
  m=re.search(r'(?:차\s*명|차량명|품목명|물품명|물건명|품명|특허명|발명의 명칭|상표명|회원권명|종목명|주식명|채권 종류)\s*[:：]\s*([가-힣A-Za-z0-9·() /-]{2,60})\s*$',line)
  if not m:m=re.search(r'차\s*명\s{2,}([가-힣A-Za-z0-9·() /-]{2,60})\s*$',line)
  if m and not re.search(r'주소|전화|성명|등록번호|차대번호|채무자|관재인',m[1]):return m[1].strip()
 lines=section.splitlines()
 for i,line in enumerate(lines):
  if re.search(r'(?:순번|연번|번호)\s+(?:품명|품목명|품목|물품명|항\s*목|명칭|차명|차종|특허명|상표명|종목명|회원권명)',line):
   names=[]
   for row in lines[i+1:i+35]:
    m=re.match(r'^\s*(\d{1,3})\s+([가-힣A-Za-z0-9·() /-]{2,60}?)\s{2,}',row)
    if m and int(m[1])==len(names)+1:names.append(m[2].strip())
   if names:return names[0]+(' 외' if len(names)>1 else '')
 return ''

MAX_PDF_BYTES=12_000_000
def read_public_pdf(i):
 # Reuse previously recovered public notice files; do not bypass source access controls.
 cached=Path('data/notice-pdfs')/(str(i)+'.pdf')
 if str(i).isdecimal() and cached.is_file():
  try:
   with cached.open('rb') as f: raw=f.read(MAX_PDF_BYTES+1)
   if raw.startswith(b'%PDF-') and len(raw)<=MAX_PDF_BYTES:return raw,'archived_public_pdf'
  except OSError:pass
 with urllib.request.urlopen(BASE+str(i)+'.pdf',timeout=15) as f: raw=f.read(MAX_PDF_BYTES+1)
 return raw,'public_pdf_storage'
def one(r):
 i=r['id'];pdf_source=None
 try:
  raw,pdf_source=read_public_pdf(i)
  if not raw.startswith(b'%PDF-') or len(raw)>MAX_PDF_BYTES:return i,{},'pdf_unavailable',pdf_source
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp)/'a.pdf';p.write_bytes(raw)
   text=subprocess.run(['pdftotext','-layout',str(p),'-'],capture_output=True,timeout=20,check=True).stdout.decode('utf-8','replace')
   if len(text.strip())<80:
    subprocess.run(['pdftoppm','-f','1','-l','2','-r','220','-png',str(p),str(Path(tmp)/'page')],capture_output=True,timeout=30,check=True)
    text='\n'.join(subprocess.run(['tesseract',str(x),'stdout','-l','kor+eng'],capture_output=True,timeout=45,check=True).stdout.decode('utf-8','replace') for x in sorted(Path(tmp).glob('page-*.png')))
    # Two independent OCR layouts must agree; price also needs independent list-price agreement.
    second='\n'.join(subprocess.run(['tesseract',str(x),'stdout','-l','kor+eng','--psm','6'],capture_output=True,timeout=45,check=True).stdout.decode('utf-8','replace') for x in sorted(Path(tmp).glob('page-*.png')))
    a,b=parse(text),parse(second)
    a['schedule'],b['schedule']=extract_schedule(text),extract_schedule(second)
    if '부동산' not in r['tags']:a['itemName'],b['itemName']=extract_item(text),extract_item(second)
    result={k:v for k,v in a.items() if v and b.get(k)==v}
    if 'rounds' in result and r.get('listedPrice')!=result['rounds'][0][1]:result.pop('rounds')
    # OCR address requires human review, since matching OCR layouts can share the same error.
    result.pop('address',None)
    return i,result,('ocr_price_crosschecked' if result else 'ocr_review_required'),pdf_source
   result=parse(text)
   schedule=extract_schedule(text)
   if schedule:result['schedule']=schedule
   if '부동산' not in r['tags']:
    result.pop('address',None)
    item=extract_item(text)
    if item:result['itemName']=item
   # Mirror list price is a necessary independent check before auto publishing rounds.
   if 'rounds' in result and r.get('listedPrice')!=result['rounds'][0][1]:result.pop('rounds')
   return i,result,('partial_or_verified' if result else 'manual_review_required'),pdf_source
 except Exception:return i,{},'pdf_unavailable',pdf_source
def main():
 path=Path('data/details.json'); prior=json.loads(path.read_text()) if path.exists() else {'records':{},'attempts':{}}
 feed=json.loads(Path('data/feed.json').read_text())
 records=prior.get('records',{});attempts=prior.get('attempts',{})
 eligible=[r for r in feed['records'] if not ('취소 표기' in r['title'] or '정정 표기' in r['title'])]
 eligible.sort(key=lambda r:(attempts.get(str(r['id']),{}).get('at',''),-r['id']))
 selected=[r for r in eligible if not (records.get(str(r['id']),{}).get('address' if '부동산' in r['tags'] else 'itemName') and records.get(str(r['id']),{}).get('rounds'))][:70]
 stamp=datetime.datetime.now(datetime.timezone.utc).isoformat()
 with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
  for i,result,status,pdf_source in ex.map(one,selected):
   key=str(i);attempts[key]={'at':stamp,'status':status,'pdf_source':pdf_source}
   if result:
    previous=records.get(key,{})
    # An archived copy may precede an amendment; never overwrite an existing detail using it.
    if pdf_source=='archived_public_pdf':result={k:v for k,v in result.items() if not previous.get(k)}
    if any(previous.get(k)!=v for k,v in result.items()):records[key]={**previous,**result,'source':status,'checked_at':stamp}
 path.write_text(json.dumps({'schema':1,'checked_at':stamp,'records':records,'attempts':attempts},ensure_ascii=False,separators=(',',':'))+'\n')
 print('attempted',len(selected),'records',len(records))
def recheck_archived_prices(target_path):
 # One bounded pass over the user-visible missing-price notices; no new
 # network downloads and no overwrites of known rounds.
 path=Path('data/details.json')
 prior=json.loads(path.read_text())
 feed=json.loads(Path('data/feed.json').read_text())
 targets=set(map(str,json.loads(Path(target_path).read_text())['ids']))
 indexed={str(r['id']):r for r in feed['records']}
 records=prior['records'];attempts=prior['attempts'];stamp=datetime.datetime.now(datetime.timezone.utc).isoformat()
 today=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(hours=9)).date().isoformat()
 outcomes={};updated=[]
 def verify(key):
  r=indexed.get(key)
  if not r:return key,None,'not_in_feed'
  if any(x in r['title'] for x in ('취소 표기','취하 표기','정정 표기')):return key,None,'cancel_or_amendment'
  if records.get(key,{}).get('rounds'):return key,None,'existing_rounds_preserved'
  if not isinstance(r.get('listedPrice'),int) or r['listedPrice']<=0:return key,None,'no_independent_list_price'
  p=Path('data/notice-pdfs')/(key+'.pdf')
  if not key.isdecimal() or not p.is_file() or p.stat().st_size>MAX_PDF_BYTES:return key,None,'archive_unavailable'
  try:
   raw=p.read_bytes()
   if not raw.startswith(b'%PDF-'):return key,None,'invalid_pdf'
   s=subprocess.run(['pdftotext','-layout',str(p),'-'],capture_output=True,timeout=20,check=True).stdout.decode('utf-8','replace')
   rows=parse_exact_table(s)
   if not rows:return key,None,'table_not_unambiguous'
   if rows[0][1]!=r['listedPrice']:return key,None,'list_price_mismatch'
   if rows[-1][0]<today:return key,None,'all_rounds_past'
   old=records.get(key,{})
   if old.get('schedule') and [(x[0],x[2]) for x in old['schedule']]!=[(x[0],x[2]) for x in rows]:return key,None,'schedule_conflict'
   return key,{'rounds':rows,'schedule':old.get('schedule') or [[a,None,n] for a,_,n in rows],'source':'partial_or_verified','checked_at':stamp,'price_verification':{'method':'labelled_pdf_table_and_list_price','pdf_sha256':hashlib.sha256(raw).hexdigest(),'source_path':str(p),'checked_at':stamp}},'verified'
  except Exception:return key,None,'extract_error'
 with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
  for key,result,status in ex.map(verify,sorted(targets)):
   outcomes[key]=status
   if result:
    records[key]={**records.get(key,{}),**result}
    attempts[key]={**attempts.get(key,{}),'at':stamp,'status':'partial_or_verified','pdf_source':'archived_public_pdf'}
    updated.append(key)
 if updated:
  prior['checked_at']=stamp
  path.write_text(json.dumps(prior,ensure_ascii=False,separators=(',',':'))+'\n')
 report={'schema':1,'checked_at':stamp,'target_count':len(targets),'updated':updated,'outcomes':outcomes}
 Path('data/price-recheck-report-2027-01-01.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
 print(json.dumps({'target_count':len(targets),'updated':len(updated),'status_counts':{x:list(outcomes.values()).count(x) for x in set(outcomes.values())}},ensure_ascii=False))
if __name__=='__main__':
 if len(sys.argv)==3 and sys.argv[1]=='--price-recheck':recheck_archived_prices(sys.argv[2])
 else:main()


