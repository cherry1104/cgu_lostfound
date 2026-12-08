"""Separate admin app: python admin_app.py -> http://127.0.0.1:5001"""
import hmac
import os
from datetime import datetime

from flask import abort, flash, redirect, render_template, request, session, url_for
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from sqlalchemy import select

from common import create_app
from mailer import smtp_configured
from matcher import MATCH_THRESHOLD, find_matches, match
from models import (PUBLIC_STATUSES, Claim, FoundItem, LostReport, MatchRecord, Notification, db,
                    dispatch_notifications, item_block, match_mail_body, notify)
from photo_storage import photo_response

app = create_app('admin_templates', 'cgu_admin_session')
limiter = Limiter(get_remote_address, app=app, default_limits=[], storage_uri='memory://')

# 公告逾期天數（測試時可在 .env／Render 設 OVERDUE_DAYS=5）與延長天數
OVERDUE_DAYS = int(os.environ.get('OVERDUE_DAYS', '30'))
EXTEND_DAYS = int(os.environ.get('EXTEND_DAYS', '15'))

SIGNATURE = '\n— CGU LostFound+ 長庚大學失物招領系統（系統自動寄送，請勿直接回信）'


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
    return render_template(
        'admin.html', logged_in=True,
        tab=request.args.get('tab', 'items'),
        items=FoundItem.query.order_by(FoundItem.id.desc()).all(),
        claims=claims, positions=positions,
        reports=LostReport.query.order_by(LostReport.id.desc()).all(),
        notifications=Notification.query.order_by(Notification.id.desc()).limit(200).all(),
        smtp_ready=smtp_configured(), threshold=MATCH_THRESHOLD,
        overdue_days=OVERDUE_DAYS, extend_days=EXTEND_DAYS,
    )


@app.route("/uploads/<filename>")
def uploaded(filename):
    require_admin()
    if not (FoundItem.query.filter_by(image=filename).first()
            or LostReport.query.filter_by(image=filename).first()):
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
# 拾獲登記審核
# ---------------------------------------------------------------------------
@app.route('/admin/item/<int:item_id>/<action>', methods=['POST'])
def review_item(item_id, action):
    require_admin()
    item = db.get_or_404(FoundItem, item_id)
    if action == 'publish' and item.status == '待審核':
        item.status = '已公告'
        item.published_at = datetime.now()
        db.session.commit()  # 先確定公告，再做比對（比對可能需下載照片）
        count = scan_reports_for_item(item)
        db.session.commit()
        sent, failed = dispatch_notifications()
        flash(f'{item.code} 已公告。智慧比對：{count} 張協尋單達 {MATCH_THRESHOLD}% 門檻'
              + (f'，已寄出 {sent} 封、失敗 {failed} 封。' if count else '。'), 'success')
        return back('items')
    elif action == 'reject' and item.status == '待審核':
        item.status = '已退件'
        item.review_note = request.form.get('reason', '').strip() or '資料不完整'
        notify(item.finder, f'物品 {item.code} 登記被退回：{item.review_note}')
    elif action == 'extend' and item.status == '逾期' and not item.extended:
        item.extended = True
        item.status = '已公告'
    else:
        abort(400)
    db.session.commit()
    return back('items')


# ---------------------------------------------------------------------------
# 認領與候補管理
# ---------------------------------------------------------------------------
def promote_next(item):
    """把最早的候補者遞補為「審核中」；沒有候補時物品改回「已公告」。"""
    nxt = (Claim.query.filter_by(item_id=item.id, status='候補中')
           .order_by(Claim.id).with_for_update().first())
    if nxt is None:
        item.status = '已公告'
        return None
    nxt.status = '審核中'
    item.status = '認領審核中'
    notify(nxt.email,
           f'{nxt.claimant} 您好：\n\n您的認領申請 {nxt.code} 已由「候補」遞補為「審核中」，'
           f'管理員將開始核對您提供的物品特徵。\n\n{item_block(item)}\n'
           f'您提供的特徵：{nxt.feature1}；{nxt.feature2}\n審核結果將再以 Email 通知。\n' + SIGNATURE,
           subject=f'【CGU LostFound+】候補遞補通知：認領申請 {nxt.code} 開始審核')
    notify('管理員', f'物品 {item.code}：候補 {nxt.code} 已自動遞補為審核中')
    return nxt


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
            body = (f'{c.claimant} 您好：\n\n恭喜！您的認領申請 {c.code} 已核准。\n\n{item_block(item)}\n'
                    '請攜帶學生證或身分證件至生輔組辦理領取。\n' + SIGNATURE)
            subject = f'【CGU LostFound+】認領申請 {c.code} 已核准，請前往領取'
        else:
            reason = request.form.get('reason', '').strip()
            if not reason:
                abort(400)
            c.status, c.decision_note = '已駁回', reason
            nxt = promote_next(item)
            body = (f'{c.claimant} 您好：\n\n您的認領申請 {c.code} 未通過審核。\n駁回原因：{reason}\n\n'
                    f'{item_block(item)}\n如有疑問請洽生輔組。\n' + SIGNATURE)
            subject = f'【CGU LostFound+】認領申請 {c.code} 審核結果：已駁回'
            message = (f'{c.code} 已駁回；候補 {nxt.code} 已自動遞補為審核中並寄信通知。' if nxt
                       else f'{c.code} 已駁回；無候補者，物品改回「已公告」。')
        c.reviewed_at = datetime.now()
        notify(c.email, body, subject=subject)

    elif action == 'reject' and c.status == '候補中':
        reason = request.form.get('reason', '').strip()
        if not reason:
            abort(400)
        c.status, c.decision_note, c.reviewed_at = '已駁回', reason, datetime.now()
        notify(c.email, f'{c.claimant} 您好：\n\n您對物品 {item.code} 的候補申請 {c.code} 已被移除。\n'
                        f'原因：{reason}\n' + SIGNATURE,
               subject=f'【CGU LostFound+】候補申請 {c.code} 已移除')
        message = f'{c.code} 已移出候補名單。'

    elif action == 'revoke' and c.status == '已核准' and item.status == '待取回':
        reason = request.form.get('reason', '').strip() or '逾期未到場領取'
        c.status, c.decision_note, c.reviewed_at = '已取消', reason, datetime.now()
        nxt = promote_next(item)
        notify(c.email, f'{c.claimant} 您好：\n\n您的認領申請 {c.code} 已被取消。原因：{reason}\n' + SIGNATURE,
               subject=f'【CGU LostFound+】認領申請 {c.code} 已取消')
        message = (f'{c.code} 已取消；候補 {nxt.code} 已遞補為審核中。' if nxt
                   else f'{c.code} 已取消；物品改回「已公告」。')

    elif action == 'collect' and c.status == '已核准' and item.status == '待取回':
        c.status, item.status = '已領取', '已認領'
        c.collected_at = datetime.now()
        # 物品已被領走：結束其餘候補並通知
        for w in Claim.query.filter_by(item_id=item.id, status='候補中').all():
            w.status, w.decision_note = '已結案', '物品已由其他申請人領回'
            notify(w.email, f'{w.claimant} 您好：\n\n物品 {item.code}（{item.name}）已由其他申請人核對領回，'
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
        report.status = '已結案'
        db.session.commit()
    elif action == 'reopen' and report.status in ('已結案', '已取消'):
        report.status = '協尋中'
        db.session.commit()
    else:
        abort(400)
    return back('reports')


# ---------------------------------------------------------------------------
# 逾期檢查／通知
# ---------------------------------------------------------------------------
@app.route('/admin/check-overdue', methods=['POST'])
def check_overdue():
    require_admin()
    try:
        today = datetime.fromisoformat(request.form.get('test_date')) if request.form.get('test_date') else datetime.now()
    except ValueError:
        abort(400)
    count = 0
    for item in FoundItem.query.filter_by(status='已公告').all():
        if item.published_at and (today - item.published_at).days > (OVERDUE_DAYS + (EXTEND_DAYS if item.extended else 0)):
            item.status = '逾期'
            notify('管理員', f'物品 {item.code} 已逾期，請處理')
            count += 1
    db.session.commit()
    dispatch_notifications()
    flash(f'逾期檢查完成：{count} 筆已標記逾期。', 'success')
    return back('overdue')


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
