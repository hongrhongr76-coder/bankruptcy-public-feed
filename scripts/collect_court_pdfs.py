"""Collect independently verifiable public court PDF copies; never crawl list pages."""
import json, re, time, hashlib, urllib.request, urllib.parse, urllib.error
from pathlib import Path
from datetime import datetime, timezone, timedelta
from html import unescape

KST = timezone(timedelta(hours=9))
ROOT = Path('data/notice-pdfs')
REPORT = Path('data/court-pdf-recovery-status.json')
MIRROR = 'https://pub-1d31fbeccd2a487890cf402c2a380ea2.r2.dev/pdfs/'
COURT = 'https://www.scourt.go.kr/portal/notice/realestate/RealNoticeView.work?seq_id='
ATTACH = 'https://file.scourt.go.kr/AttachDownload'
LIMIT = 24_000_000
BUDGET = 160 * 1024 * 1024


def read_json(p):
    return json.loads(Path(p).read_text()) if Path(p).exists() else {}


def notice_id(x):
    return str(x) if re.fullmatch(r'[1-9]\d{3,7}', str(x)) else None


def valid_pdf(raw):
    return 10 < len(raw) <= LIMIT and raw.startswith(b'%PDF-')


def existing_pdf(path):
    if not path.exists() or not 10 < path.stat().st_size <= LIMIT:
        return False
    with path.open('rb') as f:
        return f.read(5) == b'%PDF-'


def fetch(url, data=None, limit=LIMIT):
    req = urllib.request.Request(url, data=data, headers={'User-Agent': 'BankruptcyNoticeArchive/1.0', 'Referer': 'https://www.scourt.go.kr/'})
    with urllib.request.urlopen(req, timeout=12) as r:
        final = urllib.parse.urlparse(r.geturl())
        if final.scheme != 'https' or final.hostname != urllib.parse.urlparse(url).hostname:
            raise ValueError('unexpected_redirect')
        if int(r.headers.get('Content-Length') or 0) > limit:
            raise ValueError('file_too_large')
        raw = r.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('file_too_large')
    return raw


def attachments(html):
    found = []
    for file, name in re.findall(r'''download\(\s*['\"]([0-9]+_[0-9]+\.[a-zA-Z0-9]+)['\"]\s*,\s*['\"]([^'\"]{1,1600})['\"]\s*\)''', html):
        if file not in [x[0] for x in found]:
            found.append((file, unescape(name)))
    return found


def official_pdf(id):
    raw = fetch(COURT + id, limit=2_000_000)
    try:
        html = raw.decode('utf-8')
    except UnicodeDecodeError:
        html = raw.decode('cp949', errors='replace')
    files = attachments(html)
    pdfs = [(f, n) for f, n in files if f.lower().endswith('.pdf')]
    # Prefer a named sale notice over unrelated attachments, never substitute
    # another notice ID or fabricate a preview.
    pdfs.sort(key=lambda x: not bool(re.search(r'공고|매각', urllib.parse.unquote(urllib.parse.unquote(x[1])))))
    if not pdfs:
        return None, 'non_pdf_attachment' if files else 'attachment_unconfirmed'
    for file, name in pdfs[:3]:
        body = urllib.parse.urlencode({'file': file, 'path': '011', 'downFile': name}).encode()
        raw = fetch(ATTACH, body)
        if valid_pdf(raw):
            return raw, 'official_attachment'
    return None, 'invalid_pdf_attachment'


def candidates(feed, old):
    active = {notice_id(x) for x in feed.get('report', {}).get('court', {}).get('last_success', {}).get('ids', [])}
    active.update(notice_id(x) for x in feed.get('report', {}).get('court', {}).get('current_ids', []))
    active.discard(None)
    posted = {notice_id(x.get('id')): x.get('posted', '') for x in feed.get('records', [])}
    posted.pop(None, None)
    ids = set(posted) | active | {notice_id(x) for x in old}
    ids.discard(None)
    return ids, active, posted


def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    feed = read_json('data/feed.json')
    prior = read_json(REPORT).get('records', {})
    ids, active, posted = candidates(feed, prior)
    if not ids:
        raise ValueError('No stored public notice IDs; refusing empty collection')
    now = datetime.now(KST)
    records = dict(prior)
    todo = []
    for id in ids:
        path = ROOT / (id + '.pdf')
        if existing_pdf(path):
            previous = prior.get(id)
            records[id] = {**(previous if isinstance(previous, dict) else {}), 'status': 'already_saved', 'bytes': path.stat().st_size}
        else:
            previous = prior.get(id)
            if isinstance(previous, dict):
                try:
                    if now - datetime.fromisoformat(previous['checked_at']) < timedelta(hours=2):
                        continue
                except (KeyError, ValueError, TypeError):
                    pass
            todo.append(id)
    def order(id):
        p = prior.get(id)
        attempted = isinstance(p, dict) and bool(p.get('checked_at'))
        # Active new notices first, then unattempted archived, then oldest retry.
        return (id not in active, attempted, p.get('checked_at', '') if attempted else '', -int(id))
    todo.sort(key=order)
    used = 0
    started = time.monotonic()
    official_blocked = False
    official_errors = 0
    for id in todo[:100]:
        if used >= BUDGET or time.monotonic() - started > 40 * 60:
            break
        raw, reason, source = None, 'mirror_unavailable', None
        try:
            body = fetch(MIRROR + id + '.pdf')
            if valid_pdf(body):
                raw, source = body, 'public_pdf_mirror'
            else:
                reason = 'invalid_mirror_pdf'
        except urllib.error.HTTPError as e:
            reason = 'mirror_http_' + str(e.code)
        except Exception as e:
            reason = 'mirror_' + type(e).__name__
        # Read individual public attachments only, never the nationwide list.
        # Stop on source access restrictions instead of retrying/bypassing them.
        if raw is None and id in active and not official_blocked:
            try:
                raw, reason = official_pdf(id)
                official_errors = 0
                if raw is not None:
                    source = 'official_attachment'
            except urllib.error.HTTPError as e:
                reason = 'official_http_' + str(e.code)
                official_errors += 1
                if e.code in (401, 403, 429, 503):
                    official_blocked = True
            except Exception as e:
                reason = 'official_' + type(e).__name__
                official_errors += 1
            if official_errors >= 3:
                official_blocked = True
        elif raw is None and id in active and official_blocked:
            reason += '; official_source_deferred'
        entry = {'status': 'failed', 'checked_at': datetime.now(KST).isoformat(), 'reason': reason}
        if raw is not None and valid_pdf(raw):
            if used + len(raw) > BUDGET:
                break
            dest = ROOT / (id + '.pdf')
            tmp = dest.with_suffix('.tmp')
            tmp.write_bytes(raw)
            tmp.replace(dest)
            used += len(raw)
            entry = {'status': 'restored', 'checked_at': datetime.now(KST).isoformat(), 'source': source, 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
        records[id] = entry
        print(id, entry['status'], entry.get('reason', entry.get('source', '')), flush=True)
        time.sleep(0.7)
    for id in ids:
        records.setdefault(id, {'status': 'pending'})
    counts = {}
    for id in ids:
        p = records[id]
        status = p.get('status', 'pending') if isinstance(p, dict) else p
        if status not in ('already_saved', 'restored') and not isinstance(p, dict):
            status = 'pending'
        counts[status] = counts.get(status, 0) + 1
    report = {'checked_at_kst': datetime.now(KST).isoformat(), 'scope': 'Stored court notice IDs; PDF copies only; no nationwide recheck', 'total': len(ids), 'active_notices': len(active), 'active_pdf_saved': sum(existing_pdf(ROOT / (id + '.pdf')) for id in active), 'counts': counts, 'records': records}
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(counts, flush=True)


if __name__ == '__main__':
    main()
