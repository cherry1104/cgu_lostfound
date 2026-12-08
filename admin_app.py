"""Separate admin app: python admin_app.py -> http://127.0.0.1:5001"""
import hmac
import os
from collections import Counter
from datetime import datetime, timedelta

from flask import abort, flash, redirect, render_template, request, session, url_for
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from sqlalchemy import or_, select

from common import create_app
from jobs import DEFAULT_TASKS, EXTEND_DAYS, OVERDUE_DAYS, TASKS, run_daily
from mailer import smtp_configured
from matcher import MATCH_THRESHOLD, find_matches, match
from models import (CATEGORIES, EMAIL_VERIFY, LOST_CLOSE_DAYS, LOST_REMIND_DAYS, PICKUP_DAYS, RETENTION_DAYS,
                    VERIFY_HOURS, PUBLIC_STATUSES, SIGNATURE, Claim, FoundItem, LostReport,
                    MatchRecord, Notification, claim_link_block, close_lost_report, db, dispatch_notifications,
                    item_block, match_mail_body, notify, now, pickup_block, promote_next, setting)
from photo_storage import delete_photo, photo_response

app = create_app('admin_templates', 'cgu_admin_session')
limiter = Limiter(get_remote_address, app=app, default_limits=[], storage_uri='memory://')

DISPOSAL_METHODS = ['捐贈', '轉交警方', '轉交原單位', '銷毀', '其他']


def require_admin():
    if session.get('admin') is not True:
        abort(403)


def lock_item(item_id):
    """鎖定物品列，避免前台同時送出認領時狀態錯亂（PostgreSQL 有效）。"""
    item = db.session.execute(
        select(FoundItem).where(FoundItem.id == item_id).with_for_update()
    ).scalar_one_or_none()
    if item is None:
        abort(404)
    return item


def back(tab):
    return redirect(url_for('admin', tab=tab))


def remove_photos(names):
    for name in names:
        if name:
            try:
                delete_photo(name)
            except Exception:
                app.logger.warning('刪除雲端照片失敗：%s', name)


# ---------------------------------------------------------------------------
# 登入／登出／控制台
# ---------------------------------------------------------------------------
@app.route('/')
def root():
    return redirect(url_for('admin') if session.get('admin') else url_for('admin_login'))


@app.route('/login', methods=['GET', 'POST'])
@limiter.limit('5 per minute', methods=['POST'])
def admin_login():
    if request.method == 'POST':
        configured = os.getenv('ADMIN_PASSWORD', '')
        supplied = request.form.get('password', '')
        if configured and hmac.compare_digest(supplied, configured):
            session.clear()
            session['admin'] = True
            session.permanent = False
            return redirect(url_for('admin'))
        flash('密碼錯誤或尚未設定管理員密碼', 'danger')
    return render_template('admin.html', logged_in=False)


@app.route('/logout', methods=['POST'])
def admin_logout():
    session.clear()
    return redirect(url_for('admin_login'))


def build_stats(items, claims, reports):
    """統計儀表板用的數字。"""
    status_count = Counter(i.status for i in items)
    published = [i for i in items if i.published_at]
    returned = [i for i in items if i.status == '已認領']
    durations = [(c.collected_at - c.item.published_at).total_seconds() / 86400
                 for c in claims if c.status == '已領取' and c.collected_at and c.item.published_at]
    active_reports = [r for r in reports if r.status != '待驗證']
    months = []
    first = now().replace(day=1)
    for k in range(5, -1, -1):
        y, m = first.year, first.month - k
        while m <= 0:
            y, m = y - 1, m + 12
        months.append(f'{y}-{m:02d}')
    monthly = Counter(i.created_at.strftime('%Y-%m') for i in items if i.created_at)
    lost_monthly = Counter(r.created_at.strftime('%Y-%m') for r in active_reports if r.created_at)
    return {
        'total': len(items),
        'published': len(published),
        'returned': len(returned),
        'return_rate': round(len(returned) / len(published) * 100) if published else 0,
        'avg_days': round(sum(durations) / len(durations), 1) if durations else None,
        'status': status_count.most_common(),
        'categories': Counter(i.category for i in items).most_common(),
        'locations': Counter(i.location for i in items).most_common(5),
        'claims': Counter(c.status for c in claims).most_common(),
        'reports': len(active_reports),
        'reports_matched': sum(1 for r in active_reports if r.matches),
        'report_status': Counter(r.status for r in active_reports).most_common(),
        'months': [(mo, monthly.get(mo, 0), lost_monthly.get(mo, 0)) for mo in months],
    }


@app.route('/admin')
def admin():
    if session.get('admin') is not True:
        return redirect(url_for('admin_login'))
    claims = Claim.query.order_by(Claim.id.desc()).all()
    # 一次算出每筆候補的順位，避免逐筆查詢
    positions, counter = {}, {}
    for c in sorted(claims, key=lambda c: c.id):
        if c.status == '候補中':
            counter[c.item_id] = counter.get(c.item_id, 0) + 1
            positions[c.id] = counter[c.item_id]
    items = FoundItem.query.order_by(FoundItem.id.desc()).all()
    reports = LostReport.query.order_by(LostReport.id.desc()).all()
    return render_template(
        'admin.html', logged_in=True,
        tab=request.args.get('tab', 'items'),
        items=items, claims=claims, positions=positions, reports=reports,
        notifications=Notification.query.order_by(Notification.id.desc()).limit(200).all(),
        stats=build_stats(items, claims, reports),
        smtp_ready=smtp_configured(), threshold=MATCH_THRESHOLD, categories=CATEGORIES,
        overdue_days=OVERDUE_DAYS, extend_days=EXTEND_DAYS, pickup_days=PICKUP_DAYS,
        default_storage=setting('DEFAULT_STORAGE', '生輔組'), disposal_methods=DISPOSAL_METHODS,
        tasks=TASKS, default_tasks=DEFAULT_TASKS[:-1], cron_ready=bool(os.environ.get('CRON_SECRET', '').strip()),
        rules={'公告逾期天數': OVERDUE_DAYS, '延長天數': EXTEND_DAYS, '核准後領取期限（天）': PICKUP_DAYS,
               '協尋多久後詢問是否還在找（天）': LOST_REMIND_DAYS, '詢問後無回應自動結案（天）': LOST_CLOSE_DAYS,
               'Email 驗證連結有效（小時）': VERIFY_HOURS, '案件結束後保留個資（天）': RETENTION_DAYS,
               'Email 驗證': '開啟' if EMAIL_VERIFY else '關閉'},
    )


@app.route("/uploads/<filename>")
def uploaded(filename):
    require_admin()
    item = FoundItem.query.filter(or_(FoundItem.image == filename,
                                      FoundItem.extra_images.contains(f'"{filename}"'))).first()
    if not ((item and filename in item.images) or LostReport.query.filter_by(image=filename).first()):
        abort(404)
    return photo_response(filename)


# ---------------------------------------------------------------------------
# 智慧比對：核可公告時掃描所有「協尋中」的協尋單
# ---------------------------------------------------------------------------
def scan_reports_for_item(item):
    notified = {m.report_id for m in MatchRecord.query.filter_by(item_id=item.id)}
    count = 0
    for report in LostReport.query.filter_by(status='協尋中').all():
        if report.id in notified:
            continue
        res = match(report, item)
        if not res.matched:
            continue
        db.session.add(MatchRecord(report_id=report.id, item_id=item.id, score=res.score, detail=res.summary()))
        notify(report.email, match_mail_body(report, [(item, res)]),
               subject=f'【CGU LostFound+】您協尋的「{report.core_name}」可能已被拾獲（吻合度 {res.score}%）')
        count += 1
    return count


def rescan_report(report):
    seen = {m.item_id for m in report.matches}
    candidates = [i for i in FoundItem.query.filter(FoundItem.status.in_(PUBLIC_STATUSES)).all()
                  if i.id not in seen]
    results = find_matches(report, candidates)  # 一次送出全部候選，節省 AI 額度
    for item, res in results:
        db.session.add(MatchRecord(report_id=report.id, item_id=item.id, score=res.score,
                                   detail=res.summary()))
    if results:
        notify(report.email, match_mail_body(report, results),
               subject=f'【CGU LostFound+】您協尋的「{report.core_name}」有 {len(results)} 件新的可能吻合物品')
    return len(results)


# ---------------------------------------------------------------------------
# 拾獲登記審核、編輯、刪除、處置
# ---------------------------------------------------------------------------
@app.route('/admin/item/<int:item_id>/<action>', methods=['POST'])
def review_item(item_id, action):
    require_admin()
    item = db.get_or_404(FoundItem, item_id)
    f = request.form
    if action == 'publish' and item.status == '待審核':
        item.status = '已公告'
        item.published_at = now()
        item.storage = f.get('storage', '').strip()[:120] or setting('DEFAULT_STORAGE', '生輔組')
        db.session.commit()  # 先確定公告，再做比對（比對可能需下載照片）
        count = scan_reports_for_item(item)
        db.session.commit()
        sent, failed = dispatch_notifications()
        flash(f'{item.code} 已公告。智慧比對：{count} 張協尋單達 {MATCH_THRESHOLD}% 門檻'
              + (f'，已寄出 {sent} 封、失敗 {failed} 封。' if count else '。'), 'success')
        return back('items')
    elif action == 'reject' and item.status == '待審核':
        item.status, item.closed_at = '已退件', now()
        item.review_note = f.get('reason', '').strip() or '資料不完整'
        notify(item.finder, f'物品 {item.code} 登記被退回：{item.review_note}')
    elif action == 'extend' and item.status == '逾期' and not item.extended:
        item.extended = True
        item.status = '已公告'
    elif action == 'dispose' and item.status in ('逾期', '已公告'):
        method = f.get('method', '')
        if method not in DISPOSAL_METHODS:
            abort(400)
        item.status, item.disposal, item.closed_at = '已處置', method, now()
        item.disposal_note = f.get('note', '').strip() or None
        notify('管理員', f'物品 {item.code} 已處置：{method}' + (f'（{item.disposal_note}）' if item.disposal_note else ''))
        flash(f'{item.code} 已標記為「已處置：{method}」，前台不再顯示。', 'success')
    elif action == 'edit':
        try:
            category = f.get('category', '')
            if category not in CATEGORIES:
                raise ValueError('分類無效')
            name, location = f.get('name', '').strip(), f.get('location', '').strip()
            if not name or not location:
                raise ValueError('物品名稱與拾獲地點不可空白')
            found_at = datetime.fromisoformat(f.get('found_at', ''))
        except ValueError as exc:
            flash(f'{item.code} 未儲存：{exc}', 'danger')
            return back('items')
        item.name, item.category, item.location, item.found_at = name[:120], category, location[:120], found_at
        for key, limit in (('color', 40), ('brand', 80), ('holder_name', 40), ('storage', 120)):
            setattr(item, key, f.get(key, '').strip()[:limit] or None)
        item.description = f.get('description', '').strip()
        flash(f'{item.code} 已更新。', 'success')
    elif action == 'delete':
        active = [c for c in item.claims if c.status in ('審核中', '候補中', '已核准')]
        for c in active:
            notify(c.email, f'{c.claimant} 您好：\n\n您申請認領的物品 {item.code} 已由管理員移除，'
                            f'您的申請 {c.code} 一併取消。如有疑問請洽生輔組。\n' + SIGNATURE,
                   subject=f'【CGU LostFound+】認領申請 {c.code} 已取消')
        photos = item.images
        code = item.code
        MatchRecord.query.filter_by(item_id=item.id).delete(synchronize_session=False)
        for c in list(item.claims):
            db.session.delete(c)
        db.session.flush()
        db.session.delete(item)
        db.session.commit()
        remove_photos(photos)
        dispatch_notifications()
        flash(f'{code} 已刪除（含照片、認領申請與比對紀錄）。', 'success')
        return back('items')
    else:
        abort(400)
    db.session.commit()
    dispatch_notifications()
    return back('items')


# ---------------------------------------------------------------------------
# 認領與候補管理
# ---------------------------------------------------------------------------
@app.route('/admin/claim/<int:claim_id>/<action>', methods=['POST'])
def review_claim(claim_id, action):
    require_admin()
    c = db.get_or_404(Claim, claim_id)
    item = lock_item(c.item_id)
    db.session.refresh(c)
    message = None

    if c.status == '審核中' and item.status == '認領審核中' and action in ('approve', 'reject'):
        if action == 'approve':
            if request.form.get('matched', type=int, default=0) < 2:
                db.session.rollback()
                flash('核准至少需要兩項特徵吻合', 'danger')
                return back('claims')
            c.status, item.status = '已核准', '待取回'
            c.decision_note = '至少兩項特徵吻合'
            c.approved_at = now()
            c.pickup_deadline = c.approved_at + timedelta(days=PICKUP_DAYS)
            body = (f'{c.claimant} 您好：\n\n恭喜！您的認領申請 {c.code} 已核准。\n\n'
                    f'{item_block(item, with_link=False)}\n{pickup_block(c)}\n'
                    + claim_link_block(c) + SIGNATURE)
            subject = f'【CGU LostFound+】認領申請 {c.code} 已核准，請於 {PICKUP_DAYS} 天內領取'
        else:
            reason = request.form.get('reason', '').strip()
            if not reason:
                abort(400)
            c.status, c.decision_note = '已駁回', reason
            nxt = promote_next(item)
            body = (f'{c.claimant} 您好：\n\n您的認領申請 {c.code} 未通過審核。\n駁回原因：{reason}\n\n'
                    f'{item_block(item, with_link=False)}\n如有疑問請洽生輔組。\n' + SIGNATURE)
            subject = f'【CGU LostFound+】認領申請 {c.code} 審核結果：已駁回'
            message = (f'{c.code} 已駁回；候補 {nxt.code} 已自動遞補為審核中並寄信通知。' if nxt
                       else f'{c.code} 已駁回；無候補者，物品改回「已公告」。')
        c.reviewed_at = now()
        notify(c.email, body, subject=subject)

    elif action == 'reject' and c.status == '候補中':
        reason = request.form.get('reason', '').strip()
        if not reason:
            abort(400)
        c.status, c.decision_note, c.reviewed_at = '已駁回', reason, now()
        notify(c.email, f'{c.claimant} 您好：\n\n您對物品 {item.code} 的候補申請 {c.code} 已被移除。\n'
                        f'原因：{reason}\n' + SIGNATURE,
               subject=f'【CGU LostFound+】候補申請 {c.code} 已移除')
        message = f'{c.code} 已移出候補名單。'

    elif action == 'revoke' and c.status == '已核准' and item.status == '待取回':
        reason = request.form.get('reason', '').strip() or '逾期未到場領取'
        c.status, c.decision_note, c.reviewed_at = '已取消', reason, now()
        nxt = promote_next(item)
        notify(c.email, f'{c.claimant} 您好：\n\n您的認領申請 {c.code} 已被取消。原因：{reason}\n' + SIGNATURE,
               subject=f'【CGU LostFound+】認領申請 {c.code} 已取消')
        message = (f'{c.code} 已取消；候補 {nxt.code} 已遞補為審核中。' if nxt
                   else f'{c.code} 已取消；物品改回「已公告」。')

    elif action == 'collect' and c.status == '已核准' and item.status == '待取回':
        c.status, item.status = '已領取', '已認領'
        c.collected_at = item.closed_at = now()
        # 物品已被領走：結束其餘候補並通知
        for w in Claim.query.filter_by(item_id=item.id, status='候補中').all():
            w.status, w.decision_note, w.reviewed_at = '已結案', '物品已由其他申請人領回', now()
            notify(w.email, f'{w.claimant} 您好：\n\n物品 {item.code}（{item.public_name}）已由其他申請人核對領回，'
                            f'您的候補申請 {w.code} 已結案。若仍在尋找遺失物，歡迎至前台登記協尋單。\n' + SIGNATURE,
                   subject=f'【CGU LostFound+】候補申請 {w.code} 已結案')
    else:
        abort(400)

    db.session.commit()
    sent, failed = dispatch_notifications()
    if message:
        flash(message, 'success')
    if failed:
        flash(f'有 {failed} 封通知信寄送失敗，請至「通知紀錄」查看原因。', 'warning')
    return back('claims')


# ---------------------------------------------------------------------------
# 協尋單管理
# ---------------------------------------------------------------------------
@app.route('/admin/report/<int:report_id>/<action>', methods=['POST'])
def manage_report(report_id, action):
    require_admin()
    report = db.get_or_404(LostReport, report_id)
    if action == 'rescan' and report.status == '協尋中':
        count = rescan_report(report)
        db.session.commit()
        dispatch_notifications()
        flash(f'{report.code} 重新比對完成：新增 {count} 件吻合物品' + ('，已寄信通知失主。' if count else '。'), 'success')
    elif action == 'close' and report.status == '協尋中':
        close_lost_report(report, '已結案')
        db.session.commit()
    elif action == 'reopen' and report.status in ('已結案', '已取消'):
        report.status, report.closed_at = '協尋中', None
        report.last_active_at, report.reminded_at = now(), None
        db.session.commit()
    elif action == 'delete':
        code, photo = report.code, report.image
        MatchRecord.query.filter_by(report_id=report.id).delete(synchronize_session=False)
        db.session.delete(report)
        db.session.commit()
        remove_photos([photo])
        flash(f'{code} 已刪除。', 'success')
    else:
        abort(400)
    return back('reports')


# ---------------------------------------------------------------------------
# 每日排程：手動（測試時鐘）與 cron-job.org 自動呼叫
# ---------------------------------------------------------------------------
@app.route('/admin/daily', methods=['POST'])
def manual_daily():
    require_admin()
    try:
        today = datetime.fromisoformat(request.form['test_date']) if request.form.get('test_date') else now()
    except ValueError:
        abort(400)
    tasks = [t for t in request.form.getlist('tasks') if t in TASKS] or list(DEFAULT_TASKS[:-1])
    summary = run_daily(today, tasks, delete_photo=delete_photo)
    db.session.commit()
    dispatch_notifications(limit=200)
    flash(f'每日排程（{today:%Y-%m-%d %H:%M}）完成：' + '；'.join(summary), 'success')
    return back('daily')


@app.route('/cron/daily', methods=['GET'])
@limiter.limit('10 per hour')
def cron_daily():
    secret = os.environ.get('CRON_SECRET', '').strip()
    if not secret or not hmac.compare_digest(request.args.get('key', ''), secret):
        abort(404)
    summary = run_daily(now(), DEFAULT_TASKS, delete_photo=delete_photo)
    db.session.commit()
    dispatch_notifications(limit=200)
    notify('管理員', '每日排程自動執行：' + '；'.join(summary))
    db.session.commit()
    return {'ok': True, 'summary': summary}


@app.route('/admin/notifications/retry', methods=['POST'])
def retry_notifications():
    require_admin()
    failed = Notification.query.filter_by(status='寄送失敗').all()
    for n in failed:
        n.status = '待寄送'
    db.session.commit()
    sent, still_failed = dispatch_notifications(limit=200)
    flash(f'重新寄送：成功 {sent} 封、失敗 {still_failed} 封。', 'info' if not still_failed else 'warning')
    return back('notifications')


if __name__ == '__main__':
    app.run(host=os.getenv('HOST', '127.0.0.1'), port=int(os.getenv('ADMIN_PORT', '5001')), debug=False)
