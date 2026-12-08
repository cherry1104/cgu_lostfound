"""Student/public app: python app.py -> http://127.0.0.1:5000"""
import json
import os
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from flask import abort, flash, redirect, render_template, request, session, url_for
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from PIL import Image, UnidentifiedImageError
from sqlalchemy import or_, select

from common import create_app
from i18n import LANGS, current_lang, privacy_items, translate as t
from matcher import MATCH_THRESHOLD, find_matches
from models import (ACTIVE_CLAIM_STATUSES, CATEGORIES, EMAIL_VERIFY, PUBLIC_STATUSES, RETENTION_DAYS,
                    SIGNATURE, VERIFY_HOURS, Claim, FoundItem, LostReport, MatchRecord, activate_claim,
                    allowed_domains, close_lost_report, db, dispatch_notifications, email_allowed, item_block,
                    match_mail_body, new_token, notify, now, promote_next, setting)
from photo_storage import delete_photo, photo_response, upload_photo_bytes

app = create_app('public_templates', 'cgu_public_session')
# 前台表單會寄信，限制單一 IP 的送出頻率，避免被拿來濫發信件
limiter = Limiter(get_remote_address, app=app, default_limits=[], storage_uri='memory://')
app.jinja_env.globals.update(_=t)

MAX_PHOTOS = 3
ALLOWED_SUFFIXES = {'.jpg', '.jpeg', '.png', '.webp'}


# ---------------------------------------------------------------------------
# 共用工具
# ---------------------------------------------------------------------------
def mask_email(email):
    if '@' not in (email or ''):
        return email or ''
    user, host = email.split('@', 1)
    return f'{user[:2]}***@{host}'


def _process_photo(file):
    if Path(file.filename).suffix.lower() not in ALLOWED_SUFFIXES:
        raise ValueError(t('照片僅接受 JPG、PNG 或 WEBP'))
    try:
        image = Image.open(file.stream)
        image.verify()
        file.stream.seek(0)
        with Image.open(file.stream) as image:
            image.thumbnail((1600, 1600))
            buffer = BytesIO()
            image.convert('RGB').save(buffer, 'JPEG', quality=85)
        return buffer.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ValueError(t('照片檔案無效')) from None


def upload_photos(files, required=True, limit=MAX_PHOTOS):
    """處理多張照片（相簿多選＋直接拍照），回傳已上傳的檔名清單。"""
    files = [f for f in files if f and f.filename]
    if not files:
        if required:
            raise ValueError(t('請上傳至少一張照片'))
        return []
    if len(files) > limit:
        raise ValueError(t('最多只能上傳 3 張照片'))
    payloads = [_process_photo(f) for f in files]      # 先全部檢查，再上傳
    names = []
    try:
        for data in payloads:
            name = f'{uuid4().hex}.jpg'
            upload_photo_bytes(name, data)
            names.append(name)
    except Exception:
        cleanup_photos(names)
        raise ValueError(t('照片上傳失敗，請稍後重試或檢查雲端設定')) from None
    return names


def cleanup_photos(names):
    for name in names or []:
        if not name:
            continue
        try:
            delete_photo(name)
        except Exception:
            app.logger.warning('清理未完成登記的雲端照片失敗')


DATE_FORMATS = ('%Y-%m-%d', '%Y/%m/%d', '%Y.%m.%d', '%Y%m%d', '%m/%d/%Y')


def parse_date(value):
    """接受 2026-12-05、2026/12/05、2026.12.05、20261205 等寫法；空白回傳 None。"""
    value = (value or '').strip()
    if not value:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise ValueError(value)


def require_consent():
    if request.form.get('consent') != 'yes':
        raise ValueError(t('請勾選同意個人資料蒐集說明'))


def check_email(email):
    if not email_allowed(email):
        domains = allowed_domains()
        if domains and '@' in email:
            raise ValueError(t('請使用學校信箱：{domains}', domains='、'.join(domains)))
        raise ValueError(t('請輸入正確的 Email，系統會用它寄送比對通知'))


def state_label(c):
    return t('候補第 {n} 順位', n=c.queue_position) if c.status == '候補中' else t(c.status)


def lock_item(item_id):
    """鎖定物品列（PostgreSQL 有效），避免同時送出時狀態錯亂。"""
    return db.session.execute(
        select(FoundItem).where(FoundItem.id == item_id).with_for_update()
    ).scalar_one_or_none()


def search_items():
    """公告清單＋多條件搜尋（關鍵字、類別、地點、日期區間）。"""
    query = FoundItem.query.filter(FoundItem.status.in_(PUBLIC_STATUSES))
    keyword = request.args.get('q', '').strip()
    category = request.args.get('category', '')
    location = request.args.get('location', '').strip()
    if keyword:
        query = query.filter(FoundItem.name.contains(keyword))
    if category in CATEGORIES:
        query = query.filter_by(category=category)
    if location:
        query = query.filter(FoundItem.location.contains(location))
    start = end = None
    for key in ('start', 'end'):
        try:
            value = parse_date(request.args.get(key))
        except ValueError:
            flash(t('日期「{value}」看不懂，請用日曆選擇或寫成 2026-12-05；此日期條件已略過。',
                    value=request.args.get(key)), 'warning')
            continue
        if key == 'start':
            start = value
        else:
            end = value
    if start and end and end < start:
        start, end = end, start
    if start:
        query = query.filter(FoundItem.found_at >= datetime.combine(start, datetime.min.time()))
    if end:
        query = query.filter(FoundItem.found_at < datetime.combine(end + timedelta(days=1), datetime.min.time()))
    return query.order_by(FoundItem.found_at.desc(), FoundItem.id.desc()).all()


def render_public(active='list', **ctx):
    ctx.setdefault('items', search_items())
    ctx.setdefault('form', {})
    return render_template(
        'public.html', active=active, categories=CATEGORIES, threshold=MATCH_THRESHOLD,
        today=date.today().isoformat(), lang=current_lang(), langs=LANGS, privacy=privacy_items(),
        retention_days=RETENTION_DAYS, email_verify=EMAIL_VERIFY, domains=allowed_domains(),
        pickup_hours=setting('PICKUP_HOURS', '週一至週五 09:00–17:00'), **ctx)


@app.route('/lang/<code>')
def set_lang(code):
    if code in LANGS:
        session['lang'] = code
    target = request.referrer or url_for('home')
    return redirect(target if target.startswith(request.host_url) else url_for('home'))


# ---------------------------------------------------------------------------
# 公告與搜尋
# ---------------------------------------------------------------------------
@app.route('/')
def home():
    return render_public('list')


# ---------------------------------------------------------------------------
# 登記拾獲物品
# ---------------------------------------------------------------------------
@app.route('/register', methods=['GET', 'POST'])
@limiter.limit('20 per hour', methods=['POST'])
def register():
    if request.method == 'GET':
        return render_public('register')
    names = []
    try:
        require_consent()
        category = request.form.get('category', '')
        if category not in CATEGORIES:
            raise ValueError(t('請選擇有效類別'))
        try:
            found_at = datetime.fromisoformat(request.form.get('found_at', ''))
        except ValueError:
            raise ValueError(t('日期格式錯誤')) from None
        values = {k: request.form.get(k, '').strip() for k in ('name', 'location', 'finder')}
        if not all(values.values()):
            raise ValueError(t('請填寫所有必填欄位'))
        optional = {k: request.form.get(k, '').strip()[:limit] or None
                    for k, limit in (('color', 40), ('brand', 80), ('holder_name', 40))}
        files = request.files.getlist('photos') + request.files.getlist('camera')
        names = upload_photos(files, required=True)
        item = FoundItem(category=category, found_at=found_at, image=names[0],
                         extra_images=json.dumps(names[1:]) if len(names) > 1 else None,
                         description=request.form.get('description', '').strip(), **values, **optional)
        db.session.add(item)
        db.session.commit()
        flash(t('登記成功！紀錄編號 {code}，目前待管理員審核。', code=item.code), 'success')
        return redirect(url_for('home'))
    except (ValueError, OverflowError) as exc:
        db.session.rollback()
        cleanup_photos(names)
        flash(str(exc), 'danger')
        return render_public('register', form=request.form)
    except Exception:
        db.session.rollback()
        cleanup_photos(names)
        raise


# ---------------------------------------------------------------------------
# 失主主動協尋登記 → Email 驗證 → 比對已公告物品
# ---------------------------------------------------------------------------
def report_confirm_body(report, results):
    if results:
        return match_mail_body(report, results).replace(
            '有新的拾獲物品可能吻合', '已建立，系統比對到以下目前已公告、可能吻合的物品', 1)
    return (f'{report.owner} 您好：\n\n'
            f'您的協尋單 {report.code}（{report.core_name}）已建立，狀態：協尋中。\n'
            f'目前沒有吻合度達 {MATCH_THRESHOLD}% 的已公告物品；之後只要有新物品經管理員核可公告且吻合，'
            f'系統會自動寄信通知您。\n\n協尋結果頁：{report.result_url}\n'
            '（找到東西後，可在這個頁面按「取消協尋」，之後就不會再收到通知。）\n' + SIGNATURE)


def activate_report(report):
    """協尋單生效：比對已公告物品、記錄結果、寄確認信。回傳吻合清單。"""
    items = FoundItem.query.filter(FoundItem.status.in_(PUBLIC_STATUSES)).all()
    results = find_matches(report, items)   # 先比對（可能下載照片）再寫入
    report.status = '協尋中'
    report.verified_at = report.last_active_at = now()
    seen = {m.item_id for m in report.matches} if report.id else set()
    for item, res in results:
        if item.id not in seen:
            db.session.add(MatchRecord(report_id=report.id, item_id=item.id, score=res.score,
                                       detail=res.summary()))
    notify(report.email, report_confirm_body(report, results),
           subject=f'【CGU LostFound+】協尋單 {report.code} 已建立'
                   + (f'，找到 {len(results)} 件可能吻合物品' if results else ''))
    notify('管理員', f'新的協尋單 {report.code}：{report.core_name}（比對到 {len(results)} 件）')
    return results


@app.route('/lost', methods=['GET', 'POST'])
@limiter.limit('10 per hour', methods=['POST'])
def lost():
    if request.method == 'GET':
        return render_public('lost')
    names = []
    try:
        require_consent()
        f = request.form
        owner, email, core_name = (f.get(k, '').strip() for k in ('owner', 'email', 'core_name'))
        email = email.lower()
        category = f.get('category', '')
        if not owner or not core_name:
            raise ValueError(t('請填寫姓名與物品核心名稱'))
        check_email(email)
        if category not in CATEGORIES:
            raise ValueError(t('請選擇有效類別'))
        try:
            lost_start, lost_end = parse_date(f.get('lost_start')), parse_date(f.get('lost_end'))
        except ValueError:
            raise ValueError(t('日期格式錯誤')) from None
        if lost_start and lost_end and lost_end < lost_start:
            lost_start, lost_end = lost_end, lost_start
        names = upload_photos(request.files.getlist('photo') + request.files.getlist('camera'),
                              required=False, limit=1)
        report = LostReport(
            token=new_token(), owner=owner[:100], email=email, category=category, core_name=core_name[:80],
            color=f.get('color', '').strip()[:40] or None, brand=f.get('brand', '').strip()[:80] or None,
            holder_name=f.get('holder_name', '').strip()[:40] or None,
            features=f.get('features', '').strip() or None, location=f.get('location', '').strip()[:120] or None,
            lost_start=lost_start, lost_end=lost_end, image=names[0] if names else None,
            status='待驗證' if EMAIL_VERIFY else '協尋中',
        )
        db.session.add(report)
        db.session.flush()
        if EMAIL_VERIFY:
            notify(report.email,
                   f'{report.owner} 您好：\n\n請點下面的連結，確認這是您的 Email 並完成協尋登記（{VERIFY_HOURS} 小時內有效）：\n'
                   f'{report.result_url}\n\n確認後系統會開始幫您比對已公告的拾獲物品。\n'
                   '若您沒有登記過協尋單，請忽略這封信。\n' + SIGNATURE,
                   subject=f'【CGU LostFound+】請確認您的協尋單 {report.code}')
            db.session.commit()
            dispatch_notifications()
            flash(t('已寄出確認信到 {email}，請在 {hours} 小時內點信中的連結完成登記，系統才會開始比對。',
                    email=mask_email(email), hours=VERIFY_HOURS), 'info')
            return redirect(url_for('home'))
        results = activate_report(report)
        db.session.commit()
        dispatch_notifications()
        flash(t('協尋單 {code} 已建立！系統找到 {n} 件可能吻合的物品。', code=report.code, n=len(results)) if results
              else t('協尋單 {code} 已建立！目前沒有吻合物品，有新公告吻合時會寄信通知你。', code=report.code), 'success')
        return redirect(url_for('lost_result', token=report.token))
    except (ValueError, OverflowError) as exc:
        db.session.rollback()
        cleanup_photos(names)
        flash(str(exc), 'danger')
        return render_public('lost', form=request.form)
    except Exception:
        db.session.rollback()
        cleanup_photos(names)
        raise


def find_report(token):
    report = LostReport.query.filter_by(token=token).first()
    if report is None:
        flash(t('找不到這張協尋單（連結可能已失效或資料已清除）。'), 'info')
    return report


@app.route('/lost/result/<token>')
def lost_result(token):
    report = find_report(token)
    if report is None:
        return redirect(url_for('home'))
    records = [m for m in report.matches if m.item.status in PUBLIC_STATUSES]
    return render_public('result', report=report, records=records)


@app.route('/lost/result/<token>/verify', methods=['POST'])
@limiter.limit('20 per hour')
def lost_verify(token):
    report = find_report(token)
    if report is None:
        return redirect(url_for('home'))
    if report.status == '待驗證':
        if now() - report.created_at > timedelta(hours=VERIFY_HOURS):
            flash(t('這張協尋單的確認連結已超過 {hours} 小時，請重新登記。', hours=VERIFY_HOURS), 'warning')
            return redirect(url_for('lost'))
        results = activate_report(report)
        db.session.commit()
        dispatch_notifications()
        flash(t('協尋單 {code} 已建立！系統找到 {n} 件可能吻合的物品。', code=report.code, n=len(results)) if results
              else t('協尋單 {code} 已建立！目前沒有吻合物品，有新公告吻合時會寄信通知你。', code=report.code), 'success')
    return redirect(url_for('lost_result', token=token))


@app.route('/lost/result/<token>/keep', methods=['POST'])
def lost_keep(token):
    report = find_report(token)
    if report is None:
        return redirect(url_for('home'))
    if report.status == '協尋中':
        report.last_active_at, report.reminded_at = now(), None
        db.session.commit()
        flash(t('已確認，會繼續幫你協尋。'), 'success')
    return redirect(url_for('lost_result', token=token))


@app.route('/lost/result/<token>/cancel', methods=['POST'])
@limiter.limit('10 per hour')
def lost_cancel(token):
    """失主自行取消協尋：持有結果頁網址（含隨機代碼）即視為本人。"""
    report = find_report(token)
    if report is None:
        return redirect(url_for('home'))
    if report.status not in ('協尋中', '待驗證'):
        flash(t('這張協尋單目前狀態為「{status}」，不需要再取消。', status=t(report.status)), 'info')
        return redirect(url_for('lost_result', token=token))
    was_active = report.status == '協尋中'
    close_lost_report(report, '已取消')
    if was_active:
        notify(report.email,
               f'{report.owner} 您好：\n\n您的協尋單 {report.code}（{report.core_name}）已取消，'
               '系統之後不會再寄送比對通知給您。\n若是誤按取消，請聯絡生輔組協助重新開啟。\n' + SIGNATURE,
               subject=f'【CGU LostFound+】協尋單 {report.code} 已取消')
        notify('管理員', f'失主已自行取消協尋單 {report.code}（{report.core_name}）')
    db.session.commit()
    dispatch_notifications()
    flash(t('已取消協尋，之後不會再寄送比對通知。恭喜你找回東西！'), 'success')
    return redirect(url_for('lost_result', token=token))


# ---------------------------------------------------------------------------
# 照片、物品詳細資料與認領／候補
# ---------------------------------------------------------------------------
@app.route('/uploads/<filename>')
def uploaded(filename):
    item = FoundItem.query.filter(or_(FoundItem.image == filename,
                                      FoundItem.extra_images.contains(f'"{filename}"'))).first()
    if item is None or item.status not in PUBLIC_STATUSES or filename not in item.images:
        abort(404)
    return photo_response(filename, blurred=True, mosaic=item.sensitive)


@app.route('/item/<int:item_id>')
def detail(item_id):
    item = db.session.get(FoundItem, item_id)
    if item is None or item.status not in PUBLIC_STATUSES:
        # 信件裡的連結可能指向已被認領、已下架或資料已清除的物品：顯示說明而不是 404
        flash(t('這件物品目前不在公告中（可能已被認領、正在等待領取或已下架）。'), 'info')
        return redirect(url_for('home'))
    pending = Claim.query.filter_by(item_id=item.id, status='審核中').first()
    waiting = Claim.query.filter_by(item_id=item.id, status='候補中').count()
    return render_public('detail', item=item, pending=pending, waiting=waiting)


@app.route('/item/<int:item_id>/claim', methods=['POST'])
@limiter.limit('10 per hour')
def claim(item_id):
    item = lock_item(item_id)
    if item is None or item.status not in PUBLIC_STATUSES:
        db.session.rollback()
        flash(t('此物品目前無法申請認領。'), 'warning')
        return redirect(url_for('home'))
    try:
        require_consent()
        data = {k: request.form.get(k, '').strip() for k in ('claimant', 'email', 'feature1', 'feature2', 'note')}
        data['email'] = data['email'].lower()
        if not all(data[k] for k in ('claimant', 'feature1', 'feature2')) or data['feature1'] == data['feature2']:
            raise ValueError(t('請提供姓名、正確的 Email 及兩項不同的物品特徵'))
        check_email(data['email'])
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), 'danger')
        return redirect(url_for('detail', item_id=item_id))

    duplicate = Claim.query.filter(Claim.item_id == item.id, Claim.email == data['email'],
                                   Claim.status.in_(ACTIVE_CLAIM_STATUSES)).first()
    if duplicate and not (duplicate.status == '待驗證' and now() - duplicate.created_at > timedelta(hours=VERIFY_HOURS)):
        db.session.rollback()
        flash(t('你已經對此物品提出申請（{code}，{status}），請勿重複送出。',
                code=duplicate.code, status=t(duplicate.status)), 'warning')
        return redirect(url_for('detail', item_id=item_id))

    c = Claim(item_id=item.id, token=new_token(), status='待驗證', **data)
    db.session.add(c)
    db.session.flush()
    if EMAIL_VERIFY:
        notify(c.email,
               f'{c.claimant} 您好：\n\n請點下面的連結，確認這是您的 Email 並送出認領申請 {c.code}（{VERIFY_HOURS} 小時內有效）：\n'
               f'{c.status_url}\n\n{item_block(item, with_link=False)}\n'
               '若您沒有申請認領，請忽略這封信，申請不會成立。\n' + SIGNATURE,
               subject=f'【CGU LostFound+】請確認您的認領申請 {c.code}')
        db.session.commit()
        dispatch_notifications()
        flash(t('已寄出確認信到 {email}，請在 {hours} 小時內點信中的連結，認領申請才會成立。',
                email=mask_email(c.email), hours=VERIFY_HOURS), 'info')
        return redirect(url_for('detail', item_id=item_id))
    activate_claim(c, item)
    db.session.commit()
    dispatch_notifications()
    flash(t('認領申請 {code} 已成立，狀態：{state}。', code=c.code, state=state_label(c)), 'success')
    return redirect(url_for('claim_status', token=c.token))


def find_claim(token):
    c = Claim.query.filter_by(token=token).first() if token else None
    if c is None:
        flash(t('找不到這筆申請（連結可能已失效或資料已清除）。'), 'info')
    return c


@app.route('/claim/<token>')
def claim_status(token):
    c = find_claim(token)
    if c is None:
        return redirect(url_for('home'))
    return render_public('claim', claim=c)


@app.route('/claim/<token>/verify', methods=['POST'])
@limiter.limit('20 per hour')
def claim_verify(token):
    c = find_claim(token)
    if c is None:
        return redirect(url_for('home'))
    if c.status != '待驗證':
        return redirect(url_for('claim_status', token=token))
    if now() - c.created_at > timedelta(hours=VERIFY_HOURS):
        flash(t('這筆申請的確認連結已超過 {hours} 小時，請重新申請。', hours=VERIFY_HOURS), 'warning')
        return redirect(url_for('detail', item_id=c.item_id))
    item = lock_item(c.item_id)
    db.session.refresh(c)
    if item is None or item.status not in PUBLIC_STATUSES:
        c.status, c.decision_note = '已取消', '確認時物品已不在公告中'
        db.session.commit()
        flash(t('此物品目前無法申請認領。'), 'warning')
        return redirect(url_for('claim_status', token=token))
    other = Claim.query.filter(Claim.item_id == item.id, Claim.email == c.email, Claim.id != c.id,
                               Claim.status.in_(('審核中', '候補中', '已核准'))).first()
    if other:
        c.status, c.decision_note = '已取消', f'重複申請（已有 {other.code}）'
        db.session.commit()
        flash(t('你已經對此物品提出申請（{code}，{status}），請勿重複送出。',
                code=other.code, status=t(other.status)), 'warning')
        return redirect(url_for('claim_status', token=other.token or token))
    activate_claim(c, item)
    db.session.commit()
    dispatch_notifications()
    flash(t('認領申請 {code} 已成立，狀態：{state}。', code=c.code, state=state_label(c)), 'success')
    return redirect(url_for('claim_status', token=token))


@app.route('/claim/<token>/withdraw', methods=['POST'])
@limiter.limit('20 per hour')
def claim_withdraw(token):
    c = find_claim(token)
    if c is None:
        return redirect(url_for('home'))
    item = lock_item(c.item_id)
    db.session.refresh(c)
    if c.status not in ('待驗證', '審核中', '候補中', '已核准'):
        db.session.rollback()
        flash(t('這筆申請目前狀態為「{status}」，無法撤回。', status=t(c.status)), 'info')
        return redirect(url_for('claim_status', token=token))
    old = c.status
    c.status, c.decision_note, c.reviewed_at = '已撤回', '申請人自行撤回', now()
    nxt = None
    if (old == '審核中' and item.status == '認領審核中') or (old == '已核准' and item.status == '待取回'):
        nxt = promote_next(item)
    if old != '待驗證':
        notify(c.email, f'{c.claimant} 您好：\n\n您的認領申請 {c.code} 已撤回。\n'
                        f'{item_block(item, with_link=False)}\n' + SIGNATURE,
               subject=f'【CGU LostFound+】認領申請 {c.code} 已撤回')
        notify('管理員', f'申請人撤回 {c.code}（{old}）' + (f'，{nxt.code} 已遞補' if nxt else ''))
    db.session.commit()
    dispatch_notifications()
    flash(t('已撤回認領申請 {code}。', code=c.code), 'success')
    return redirect(url_for('claim_status', token=token))


if __name__ == '__main__':
    app.run(host=os.getenv('HOST', '127.0.0.1'), port=int(os.getenv('PUBLIC_PORT', '5000')), debug=False)
