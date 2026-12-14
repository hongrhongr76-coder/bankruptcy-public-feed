"""Daily photo-candidate detection. Never publishes unreviewed images or OCR text."""
import datetime, json, concurrent.futures, urllib.request, hashlib
from pathlib import Path
import fitz
import numpy as np
BASE='https://pub-1d31fbeccd2a487890cf402c2a380ea2.r2.dev/pdfs/'
LIMIT=40
MAX_BYTES=25_000_000
MAX_PAGES=180
def analyze(raw):
    doc=fitz.open(stream=raw,filetype='pdf')
    if doc.page_count>MAX_PAGES: return {'status':'long_pdf_review_required','pages':doc.page_count}
    candidates=[]
    for i,p in enumerate(doc):
        pix=p.get_pixmap(matrix=fitz.Matrix(.35,.35),alpha=False)
        a=np.frombuffer(pix.samples,dtype=np.uint8).reshape(pix.height,pix.width,pix.n)[:,:,:3].astype(np.int16)
        sat=a.max(2)-a.min(2); dark=a.min(2)<220
        color=float(((sat>24)&dark).mean())
        # Photograph-like texture; grayscale photographs can be candidates too.
        lum=a.mean(2); h,w=lum.shape
        tiles=[]
        for y in range(0,h-12,12):
            for x in range(0,w-12,12):
                t=lum[y:y+12,x:x+12]
                if 25<t.mean()<225 and t.std()>16 and (t<235).mean()>.65:tiles.append((x,y))
        texture=len(tiles)/max(1,(h//12)*(w//12))
        embedded=False
        for im in p.get_images(full=True):
            if min(im[2],im[3])>=100 and im[2]*im[3]>=35000:
                for r in p.get_image_rects(im[0]):
                    ratio=r.get_area()/p.rect.get_area()
                    if .015<ratio<.68:embedded=True;break
                if embedded:break
        if color>=.012 or texture>=.09 or embedded:
            candidates.append({'page':i+1,'color_score':round(color,3),'texture_score':round(texture,3),'embedded_candidate':embedded})
    return {'status':'review_required' if candidates else 'no_candidate_detected','pages':doc.page_count,'candidates':candidates}
def one(r):
    id=str(r['id'])
    try:
        # Use the already recovered public archive when available; never publish its images automatically.
        cached=Path('data/notice-pdfs')/(id+'.pdf')
        raw=None
        if id.isdecimal() and cached.is_file():
            with cached.open('rb') as f: candidate=f.read(MAX_BYTES+1)
            if candidate.startswith(b'%PDF-') and len(candidate)<=MAX_BYTES:
                raw=candidate
        source='archived_public_pdf'
        if raw is None:
            req=urllib.request.Request(BASE+id+'.pdf',headers={'User-Agent':'BankruptcyPhotoCandidateScanner/1.0'})
            with urllib.request.urlopen(req,timeout=20) as resp:raw=resp.read(MAX_BYTES+1)
            source='public_pdf_storage'
        if not raw.startswith(b'%PDF-') or len(raw)>MAX_BYTES:return id,{'status':'pdf_unavailable_or_large'}
        return id,{**analyze(raw),'pdf_sha256':hashlib.sha256(raw).hexdigest(),'pdf_source':source}
    except Exception:return id,{'status':'scan_failed'}
def main():
    feed=json.loads(Path('data/feed.json').read_text())
    path=Path('data/photo_candidates.json')
    old=json.loads(path.read_text()) if path.exists() else {'records':{}}
    records=old.get('records',{})
    now=datetime.datetime.now(datetime.timezone.utc).isoformat()
    elig=[r for r in feed['records'] if any(t in r['tags'] for t in ('부동산','동산','차량')) and '취소 표기' not in r['title']]
    # Never starve old records: prioritize new/never scanned first, then oldest attempt.
    elig.sort(key=lambda r:(records.get(str(r['id']),{}).get('checked_at',''),-r['id']))
    selected=elig[:LIMIT]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for id,result in ex.map(one,selected):
            records[id]={**result,'checked_at':now}
    path.write_text(json.dumps({'schema':1,'checked_at':now,'records':records},ensure_ascii=False,separators=(',',':'))+'\n')
    print('Scanned',len(selected),'of',len(elig),'eligible notices; candidate locations only, no unreviewed photos published.')
if __name__=='__main__':main()
