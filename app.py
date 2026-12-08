"""Student/public app: python app.py -> http://127.0.0.1:5000"""
import os
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from flask import abort, flash, redirect, render_template, request, url_for
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from PIL import Image, UnidentifiedImageError
from sqlalchemy import select

from common import create_app
from mailer import is_valid_email
from matcher import MATCH_THRESHOLD, find_matches
from models import (CATEGORIES, PUBLIC_STATUSES, ACTIVE_CLAIM_STATUSES, Claim, FoundItem, LostReport,
                    MatchRecord, db, dispatch_notifications, item_block, match_mail_body, notify, public_url)
from photo_storage import delete_photo, photo_response, upload_photo_bytes

app = create_app('public_templates', 'cgu_public_session')
# 前台表單會寄信，限制單一 IP 的送出頻率，避免被拿來濫發信件
limiter = Limiter(get_remote_address, app=app, default_limits=[], storage_uri='memory://')


def upload_photo(file, required=True):
    if not file or not file.filename:
        if required:
            raise ValueError("請上傳一張照片")
        return None

    if Path(file.filename).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise ValueError("照片僅接受 JPG、PNG 或 WEBP")

    try:
        image = Image.open(file.stream)
        image.verify()
        file.stream.seek(0)

        with Image.open(file.stream) as image:
            image.thumbnail((1600, 1600))
            buffer = BytesIO()
            image.convert("RGB").save(buffer, "JPEG", quality=85)

        data = buffer.getvalue()

    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ValueError("照片檔案無效") from None

    filename = f"{uuid4().hex}.jpg"

    try:
        upload_photo_bytes(filename, data)
    except Exception:
        raise ValueError("照片上傳失敗，請稍後重試或檢查雲端設定") from None

    return filename


def cleanup_photo(filename):
    if not filename:
        return
    try:
        delete_photo(filename)
    except Exception:
        app.logger.warning("清理未完成登記的雲端照片失敗")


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
            flash(f'日期「{request.args.get(key)}」看不懂，請用日曆選擇或寫成 2026-12-05；此日期條件已略過。', 'warning')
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
    return render_template('public.html', active=active, categories=CATEGORIES,
                           threshold=MATCH_THRESHOLD, today=date.today().isoformat(), **ctx)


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
    if request.method == 'POST':
        try:
            category = request.form.get('category', '')
            if category not in CATEGORIES:
                raise ValueError('請選擇有效類別')
            found_at = datetime.fromisoformat(request.form.get('found_at', ''))
            values = {k: request.form.get(k, '').strip() for k in ('name', 'location', 'finder')}
            if not all(values.values()):
                raise ValueError('請填寫所有必填欄位')
            values['description'] = request.form.get('description', '').strip()  # 選填
            optional = {k: request.form.get(k, '').strip()[:limit] or None
                        for k, limit in (('color', 40), ('brand', 80))}
            filename = upload_photo(request.files.get('photo'))
            try:
                item = FoundItem(category=category, found_at=found_at, image=filename, **values, **optional)
                db.session.add(item)
                db.session.commit()
            except Exception:
                db.session.rollback()
                cleanup_photo(filename)
                raise
            flash(f'登記成功！紀錄編號 {item.code}，目前待管理員審核。', 'success')
            return redirect(url_for('home'))
        except (ValueError, OverflowError) as exc:
            flash(str(exc), 'danger')
        return render_public('register', form=request.form)
    return render_public('register')


# ---------------------------------------------------------------------------
# 失主主動協尋登記 → 立即比對已公告物品
# ---------------------------------------------------------------------------
def report_confirm_body(report, results):
    if results:
        return match_mail_body(report, results).replace(
            '有新的拾獲物品可能吻合', '已建立，系統比對到以下目前已公告、可能吻合的物品', 1)
    return (f'{report.owner} 您好：\n\n'
            f'您的協尋單 {report.code}（{report.core_name}）已建立，狀態：協尋中。\n'
            f'目前沒有吻合度達 {MATCH_THRESHOLD}% 的已公告物品；之後只要有新物品經管理員核可公告且吻合，'
            f'系統會自動寄信通知您。\n\n協尋結果頁：{public_url(url_for("lost_result", token=report.token))}\n'
            '（找到東西後，可在這個頁面按「取消協尋」，之後就不會再收到通知。）\n\n'
            '— CGU LostFound+ 長庚大學失物招領系統（系統自動寄送，請勿直接回信）')


@app.route('/lost', methods=['GET', 'POST'])
@limiter.limit('10 per hour', methods=['POST'])
def lost():
    if request.method == 'GET':
        return render_public('lost')
    filename = None
    try:
        f = request.form
        owner, email, core_name = (f.get(k, '').strip() for k in ('owner', 'email', 'core_name'))
        category = f.get('category', '')
        if not owner or not core_name:
            raise ValueError('請填寫姓名與物品核心名稱')
        if not is_valid_email(email):
            raise ValueError('請輸入正確的 Email，系統會用它寄送比對通知')
        if category not in CATEGORIES:
            raise ValueError('請選擇有效類別')
        try:
            lost_start, lost_end = parse_date(f.get('lost_start')), parse_date(f.get('lost_end'))
        except ValueError:
            raise ValueError('日期格式錯誤') from None
        if lost_start and lost_end and lost_end < lost_start:
            lost_start, lost_end = lost_end, lost_start
        filename = upload_photo(request.files.get('photo'), required=False)
        report = LostReport(
            token=uuid4().hex, owner=owner[:100], email=email.lower(), category=category, core_name=core_name[:80],
            color=f.get('color', '').strip()[:40] or None, brand=f.get('brand', '').strip()[:80] or None,
            features=f.get('features', '').strip() or None, location=f.get('location', '').strip()[:120] or None,
            lost_start=lost_start, lost_end=lost_end, image=filename,
        )
        # 先比對（可能需要下載照片），再寫入資料庫，避免長時間鎖住資料表
        items = FoundItem.query.filter(FoundItem.status.in_(PUBLIC_STATUSES)).all()
        results = find_matches(report, items)
        try:
            db.session.add(report)
            db.session.flush()
            for item, res in results:
                db.session.add(MatchRecord(report_id=report.id, item_id=item.id, score=res.score,
                                           detail=res.summary()))
            notify(report.email, report_confirm_body(report, results),
                   subject=f'【CGU LostFound+】協尋單 {report.code} 已建立'
                           + (f'，找到 {len(results)} 件可能吻合物品' if results else ''))
            notify('管理員', f'新的協尋單 {report.code}：{report.core_name}（比對到 {len(results)} 件）')
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
        dispatch_notifications()
        flash(f'協尋單 {report.code} 已建立！' + (f'系統找到 {len(results)} 件可能吻合的物品。' if results
                                              else '目前沒有吻合物品，有新公告吻合時會寄信通知你。'), 'success')
        return redirect(url_for('lost_result', token=report.token))
    except (ValueError, OverflowError) as exc:
        cleanup_photo(filename)
        flash(str(exc), 'danger')
        return render_public('lost', form=request.form)
    except Exception:
        cleanup_photo(filename)
        raise


@app.route('/lost/result/<token>')
def lost_result(token):
    report = LostReport.query.filter_by(token=token).first()
    if report is None:
        flash('找不到這張協尋單（連結可能已失效或資料已清除）。', 'info')
        return redirect(url_for('home'))
    records = [m for m in report.matches if m.item.status in PUBLIC_STATUSES]
    return render_public('result', report=report, records=records)


@app.route('/lost/result/<token>/cancel', methods=['POST'])
@limiter.limit('10 per hour')
def lost_cancel(token):
    """失主自行取消協尋：持有結果頁網址（含隨機代碼）即視為本人。"""
    report = LostReport.query.filter_by(token=token).first()
    if report is None:
        flash('找不到這張協尋單（連結可能已失效或資料已清除）。', 'info')
        return redirect(url_for('home'))
    if report.status != '協尋中':
        flash(f'這張協尋單目前狀態為「{report.status}」，不需要再取消。', 'info')
        return redirect(url_for('lost_result', token=token))
    report.status = '已取消'
    notify(report.email,
           f'{report.owner} 您好：\n\n您的協尋單 {report.code}（{report.core_name}）已取消，'
           '系統之後不會再寄送比對通知給您。\n若是誤按取消，請聯絡生輔組協助重新開啟。\n\n'
           '— CGU LostFound+ 長庚大學失物招領系統（系統自動寄送，請勿直接回信）',
           subject=f'【CGU LostFound+】協尋單 {report.code} 已取消')
    notify('管理員', f'失主已自行取消協尋單 {report.code}（{report.core_name}）')
    db.session.commit()
    dispatch_notifications()
    flash('已取消協尋，之後不會再寄送比對通知。恭喜你找回東西！', 'success')
    return redirect(url_for('lost_result', token=token))


# ---------------------------------------------------------------------------
# 照片、物品詳細資料與認領／候補
# ---------------------------------------------------------------------------
@app.route('/uploads/<filename>')
def uploaded(filename):
    item = FoundItem.query.filter_by(image=filename).first_or_404()
    if item.status not in PUBLIC_STATUSES:
        abort(404)
    return photo_response(filename, blurred=True)


@app.route('/item/<int:item_id>')
def detail(item_id):
    item = db.session.get(FoundItem, item_id)
    if item is None or item.status not in PUBLIC_STATUSES:
        # 信件裡的連結可能指向已被認領、已下架或資料已清除的物品：顯示說明而不是 404
        flash('這件物品目前不在公告中（可能已被認領、正在等待領取或已下架）。', 'info')
        return redirect(url_for('home'))
    pending = Claim.query.filter_by(item_id=item.id, status='審核中').first()
    waiting = Claim.query.filter_by(item_id=item.id, status='候補中').count()
    return render_public('detail', item=item, pending=pending, waiting=waiting)


@app.route('/item/<int:item_id>/claim', methods=['POST'])
@limiter.limit('10 per hour')
def claim(item_id):
    # 鎖定物品列（PostgreSQL 有效），避免兩人同時送出都變成「審核中」
    item = db.session.execute(
        select(FoundItem).where(FoundItem.id == item_id).with_for_update()
    ).scalar_one_or_none()
    if item is None:
        abort(404)
    if item.status not in PUBLIC_STATUSES:
        flash('此物品目前無法申請認領。', 'warning')
        return redirect(url_for('home'))

    data = {k: request.form.get(k, '').strip() for k in ('claimant', 'email', 'feature1', 'feature2', 'note')}
    data['email'] = data['email'].lower()
    if (not all(data[k] for k in ('claimant', 'feature1', 'feature2'))
            or data['feature1'] == data['feature2'] or not is_valid_email(data['email'])):
        db.session.rollback()
        flash('請提供姓名、正確的 Email 及兩項不同的物品特徵', 'danger')
        return redirect(url_for('detail', item_id=item_id))

    duplicate = Claim.query.filter(Claim.item_id == item.id, Claim.email == data['email'],
                                   Claim.status.in_(ACTIVE_CLAIM_STATUSES)).first()
    if duplicate:
        db.session.rollback()
        flash(f'你已經對此物品提出申請（{duplicate.code}，{duplicate.status}），請勿重複送出。', 'warning')
        return redirect(url_for('detail', item_id=item_id))

    has_pending = Claim.query.filter_by(item_id=item.id, status='審核中').first() is not None
    c = Claim(item_id=item.id, status='候補中' if has_pending else '審核中', **data)
    db.session.add(c)
    db.session.flush()

    if has_pending:
        position = c.queue_position
        state_text = f'候補第 {position} 順位'
        flash(f'認領申請 {c.code} 已送出！目前已有人審核中，你為「候補第 {position} 順位」，'
              '若前一位申請被駁回，系統會自動遞補並寄信通知你。', 'info')
    else:
        item.status = '認領審核中'
        state_text = '審核中'
        flash(f'認領申請 {c.code} 已送出，狀態：審核中。', 'success')

    notify('管理員', f'物品 {item.code} 有新的認領申請 {c.code}（{state_text}）')
    notify(c.email,
           f'{c.claimant} 您好：\n\n您的認領申請 {c.code} 已收到，目前狀態：{state_text}。\n\n'
           f'{item_block(item)}\n'
           + ('目前此物品已有其他申請人在審核中。若該申請被駁回，系統會依順位自動遞補，並寄信通知您。\n'
              if has_pending else '管理員會核對您提供的兩項特徵，審核結果將以 Email 通知。\n')
           + '\n— CGU LostFound+ 長庚大學失物招領系統（系統自動寄送，請勿直接回信）',
           subject=f'【CGU LostFound+】認領申請 {c.code} 已收到（{state_text}）')
    db.session.commit()
    dispatch_notifications()
    return redirect(url_for('detail', item_id=item_id))


if __name__ == '__main__':
    app.run(host=os.getenv('HOST', '127.0.0.1'), port=int(os.getenv('PUBLIC_PORT', '5000')), debug=False)
