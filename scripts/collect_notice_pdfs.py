import json, re, time, hashlib, io
from PIL import Image, ImageStat
from pypdf import PdfReader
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
        by.setdefault(no,[]).append((bid,str(r.get('start','')),str(r.get('end',''))))
today=datetime.now(KST).strftime('%Y-%m-%d')
def valid(p):
    return p.exists() and 10<p.stat().st_size<=24000000 and p.open('rb').read(5)==b'%PDF-'
def choose_round(rounds, previous, today):
    # Only use rounds explicitly listed by the public feed for this notice.
    # Prefer ongoing, then future, then newest historical.
    active=sorted((r for r in rounds if r[1][:10]<=today<=r[2][:10]),key=lambda r:r[2])
    future=sorted((r for r in rounds if r[1][:10]>today),key=lambda r:r[1])
    historical=sorted((r for r in rounds if r[2][:10]<today and r[1][:10]<=today),key=lambda r:r[2],reverse=True)
    ordered=list(dict((r[0],r) for r in active+future+historical).values()) or rounds
    # A missing link is not evidence of no PDF. Try another explicitly listed
    # public round on the next scheduled pass, not an access-restricted page.
    if previous.get('reason') in ('ValueError: public PDF link not found', 'ValueError: public previewable notice link not found') and len(ordered)>1:
        last=next((i for i,r in enumerate(ordered) if r[0]==previous.get('bid')),0)
        return ordered[(last+1)%len(ordered)]
    return ordered[0]

def rendered_hwp_pdf(viewer, tmp):
    # Render only pages actually displayed by the public official viewer.
    # For HWP/HWPX, the viewer's Save may return an error rather than a PDF.
    toolbar=viewer.frame_locator('#pdfFrame')
    inner=toolbar.frame_locator('#viewerFrame')
    total=toolbar.locator('#tbTotalPages')
    total.wait_for(state='visible',timeout=25000)
    deadline=time.monotonic()+25
    while time.monotonic()<deadline:
        value=total.input_value().strip()
        if value.isdigit() and int(value)>0: break
        time.sleep(.5)
    if not value.isdigit() or not 1<=int(value)<=80:
        raise ValueError('official viewer page count missing or exceeds safe limit')
    count=int(value)
    zoom=toolbar.get_by_role('combobox',name='자동',exact=True)
    if zoom.count():
        zoom.click(timeout=10000)
        toolbar.get_by_role('listbox').get_by_role('option',name='화면맞추기',exact=True).click(timeout=10000)
    elif toolbar.get_by_role('combobox',name='화면맞추기',exact=True).count()==0:
        raise ValueError('official viewer fit-page control unavailable')
    current=toolbar.locator('#tbCurrentPage')
    imgs=[]
    hashes=set()
    for n in range(1,count+1):
        if current.input_value()!=str(n):
            current.fill(str(n))
            current.press('Enter')
        canvas=inner.locator('#page'+str(n))
        canvas.wait_for(state='visible',timeout=15000)
        # Wait for a complete rendered canvas and its position in the visible iframe.
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            ready=canvas.evaluate("""e => {const r=e.getBoundingClientRect();return e.width>200 && e.height>200 && r.top>=-1 && r.bottom<=innerHeight+1}""")
            if ready and current.input_value()==str(n):
                content=canvas.screenshot(timeout=10000)
                img=Image.open(io.BytesIO(content)).convert('RGB')
                signature=hashlib.sha256(img.tobytes()).hexdigest()
                # Do not publish blank or repeated render placeholders.
                if max(ImageStat.Stat(img).stddev)>3 and signature not in hashes:
                    hashes.add(signature);imgs.append(img);break
            time.sleep(.5)
        else: raise ValueError('official viewer incomplete or blank page '+str(n))
    imgs[0].save(tmp,format='PDF',save_all=True,append_images=imgs[1:],resolution=110,quality=94,
                 title='Official Onbid HWP/HWPX viewer rendered preview',
                 subject='Image-based preview, not original attachment')
    if len(PdfReader(str(tmp)).pages)!=count:
        raise ValueError('rendered preview page count mismatch')
    return count

candidates=[]
for no,rounds in by.items():
    if valid(root/(str(1000000000+int(no))+'.pdf')): continue
    bid,start,end=choose_round(rounds,prior.get(no,{}),today)
    candidates.append((no,bid,start,end))
# Give all unattempted notices a first pass before retrying failures; within each group prefer current/future rounds.
candidates.sort(key=lambda r:(bool(prior.get(r[0])),r[3][:10]<today,prior.get(r[0],{}).get('checked_at',''),r[3]))
with sync_playwright() as pw:
    browser=pw.chromium.launch(headless=True)
    started=time.monotonic()
    for no,bid,start,end in candidates[:80]:
        if time.monotonic()-started>45*60: break
        context=browser.new_context(accept_downloads=True,locale='ko-KR',viewport={'width':1400,'height':1100})
        status='failed'
        stop=False
        try:
            page=context.new_page()
            response=page.goto('https://www.onbid.co.kr/op/cltrpbancinf/pbanc/pbancdtlinf/PbancDtlInqController/mvmnPbancDtl.do?onbidPbancNo='+no+'&pbctNo='+bid+'&iPinFlag=&urlAdr=',wait_until='domcontentloaded',timeout=25000)
            if response and response.status in (401,403,429,503):
                stop=True
                raise ValueError('source access restricted: '+str(response.status))
            if response and not 200<=response.status<300:
                raise ValueError('source HTTP status: '+str(response.status))
            attachments=page.locator('a[href*="fn_chkPdfRead"]').filter(has_text=re.compile(r'\.(?:pdf|hwpx?)\b',re.I))
            try: attachments.first.wait_for(state='attached',timeout=6000)
            except Exception: pass
            # Prefer the actual notice rather than an unrelated PDF appendix.
            choices=[
                attachments.filter(has_text=re.compile(r'공고.*\.pdf\b',re.I)),
                attachments.filter(has_text=re.compile(r'공고.*\.hwpx?\b',re.I)),
                attachments.filter(has_text=re.compile(r'\.pdf\b',re.I)),
                attachments.filter(has_text=re.compile(r'\.hwpx?\b',re.I)),
            ]
            link=next(( group.first for group in choices if group.count()),None)
            if link is None: raise ValueError('public previewable notice link not found')
            name=link.inner_text().strip()
            attachment_format=re.search(r'\.(pdf|hwpx?)\b',name,re.I).group(1).lower()
            with context.expect_page(timeout=15000) as popup:
                link.click(timeout=10000)
            viewer=popup.value
            tmp=root/(no+'.tmp')
            tmp.unlink(missing_ok=True)
            extra={'attachment_format':attachment_format}
            if attachment_format=='pdf':
                menu=viewer.frame_locator('iframe').get_by_role('button',name='메뉴',exact=True)
                menu.click(timeout=20000)
                save=viewer.frame_locator('iframe').get_by_role('button',name='저장',exact=True)
                with viewer.expect_download(timeout=20000) as download:
                    save.click(timeout=10000)
                download.value.save_as(str(tmp))
                extra['method']='official_pdf_download'
            else:
                extra['pages']=rendered_hwp_pdf(viewer,tmp)
                extra['method']='official_viewer_rendered_copy'
            if not valid(tmp):
                tmp.unlink(missing_ok=True);raise ValueError('not a verified PDF')
            dest=root/(str(1000000000+int(no))+'.pdf')
            tmp.replace(dest)
            status='saved'
            prior[no]={'status':status,'bid':bid,'checked_at':datetime.now(KST).isoformat(),'sha256':hashlib.sha256(dest.read_bytes()).hexdigest(),'bytes':dest.stat().st_size,**extra}
        except Exception as e:
            prior[no]={'status':status,'bid':bid,'checked_at':datetime.now(KST).isoformat(),'reason':type(e).__name__+': '+str(e).splitlines()[0][:120]}
        finally:
            (root/(no+'.tmp')).unlink(missing_ok=True)
            context.close()
        print(no,status,flush=True)
        if stop: break
        time.sleep(3)
    browser.close()
report_path.write_text(json.dumps({'schema':1,'checked_at':datetime.now(KST).isoformat(),'total_notices':len(by),'saved_notices':sum(valid(root/(str(1000000000+int(no))+'.pdf')) for no in by),'active_notices':sum(any(r[2][:10]>=today for r in rounds) for rounds in by.values()),'records':prior},ensure_ascii=False,indent=2)+'\n')
