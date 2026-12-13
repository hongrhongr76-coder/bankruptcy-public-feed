import json, re, time, hashlib
from pathlib import Path
from playwright.sync_api import sync_playwright
from datetime import datetime, timezone, timedelta
KST=timezone(timedelta(hours=9))
root=Path('data/notice-pdfs');root.mkdir(parents=True,exist_ok=True)
report_path=Path('data/notice-pdf-status.json')
try: prior=json.loads(report_path.read_text()).get('records',{})
except Exception: prior={}
feed=json.loads(Path('data/onbid.json').read_text())
by={}
for r in feed.get('records',[]):
    no=str(r.get('no',''));bid=str(r.get('bid',''))
    if re.fullmatch(r'\d{1,9}',no) and re.fullmatch(r'\d{1,12}',bid):
        by.setdefault(no,(bid,str(r.get('start','')),str(r.get('end',''))))
today=datetime.now(KST).strftime('%Y-%m-%d')
def valid(p):
    return p.exists() and 10<p.stat().st_size<=24000000 and p.open('rb').read(5)==b'%PDF-'
candidates=[(no,bid,start,end) for no,(bid,start,end) in by.items() if end[:10]>=today and not valid(root/(str(1000000000+int(no))+'.pdf'))]
candidates.sort(key=lambda r:(r[0]!='918868',prior.get(r[0],{}).get('checked_at',''),r[3]))
with sync_playwright() as pw:
    browser=pw.chromium.launch(headless=True)
    started=time.monotonic()
    for no,bid,start,end in candidates[:48]:
        if time.monotonic()-started>30*60: break
        context=browser.new_context(accept_downloads=True,locale='ko-KR')
        status='failed'
        stop=False
        try:
            page=context.new_page()
            response=page.goto('https://www.onbid.co.kr/op/cltrpbancinf/pbanc/pbancdtlinf/PbancDtlInqController/mvmnPbancDtl.do?onbidPbancNo='+no+'&pbctNo='+bid+'&iPinFlag=&urlAdr=',wait_until='domcontentloaded',timeout=25000)
            if response and response.status in (401,403,429,503):
                stop=True
                raise ValueError('source access restricted: '+str(response.status))
            link=page.locator('a[href*="fn_chkPdfRead"]').filter(has_text=re.compile(r'공고.*\.pdf',re.I)).first
            if not link.count(): link=page.locator('a[href*="fn_chkPdfRead"]').filter(has_text=re.compile(r'\.pdf',re.I)).first
            if not link.count(): raise ValueError('public PDF link not found')
            with context.expect_page(timeout=15000) as popup:
                link.click(timeout=10000)
            viewer=popup.value
            menu=viewer.frame_locator('iframe').get_by_role('button',name='메뉴',exact=True)
            menu.click(timeout=20000)
            save=viewer.frame_locator('iframe').get_by_role('button',name='저장',exact=True)
            with viewer.expect_download(timeout=20000) as download:
                save.click(timeout=10000)
            tmp=root/(no+'.tmp');download.value.save_as(str(tmp))
            if not valid(tmp):
                tmp.unlink(missing_ok=True);raise ValueError('not a verified PDF')
            dest=root/(str(1000000000+int(no))+'.pdf')
            tmp.replace(dest)
            status='saved'
            prior[no]={'status':status,'checked_at':datetime.now(KST).isoformat(),'sha256':hashlib.sha256(dest.read_bytes()).hexdigest(),'bytes':dest.stat().st_size}
        except Exception as e:
            prior[no]={'status':status,'checked_at':datetime.now(KST).isoformat(),'reason':type(e).__name__+': '+str(e).splitlines()[0][:120]}
        finally:
            context.close()
        print(no,status,flush=True)
        if stop: break
        time.sleep(3)
    browser.close()
report_path.write_text(json.dumps({'schema':1,'checked_at':datetime.now(KST).isoformat(),'records':prior},ensure_ascii=False,indent=2)+'\n')
