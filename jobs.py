"""每日排程工作。後台「每日排程」頁籤可以用測試時鐘手動執行，
cron-job.org 每天呼叫 /cron/daily?key=... 自動執行。"""
import os
from datetime import timedelta

from models import (FINAL_CLAIM_STATUSES, LOST_CLOSE_DAYS, LOST_REMIND_DAYS, PICKUP_DAYS, RETENTION_DAYS,
                    SIGNATURE, VERIFY_HOURS, Claim, FoundItem, LostReport, Notification, close_lost_report, db,
                    item_block, notify, now, promote_next)

OVERDUE_DAYS = int(os.environ.get('OVERDUE_DAYS', '30'))
EXTEND_DAYS = int(os.environ.get('EXTEND_DAYS', '15'))

TASKS = {
    'overdue': '公告逾期檢查',
    'pickup': '領取期限檢查（逾期未領取自動取消並遞補）',
    'lost': '協尋單追蹤（詢問是否還在找、無回應自動結案）',
    'unverified': '清除超過時限未驗證的申請與協尋單',
    'retention': f'個資清除（案件結束超過 {RETENTION_DAYS} 天）',
}
DEFAULT_TASKS = ('overdue', 'pickup', 'lost', 'unverified', 'retention')


def check_overdue(today):
    count = 0
    for item in FoundItem.query.filter_by(status='已公告').all():
        limit = OVERDUE_DAYS + (EXTEND_DAYS if item.extended else 0)
        if item.published_at and (today - item.published_at).days > limit:
            item.status = '逾期'
            notify('管理員', f'物品 {item.code} 已逾期，請處理（可延長或處置）')
            count += 1
    return count


def check_pickup(today):
    count = 0
    expired = Claim.query.filter(Claim.status == '已核准', Claim.pickup_deadline.isnot(None),
                                 Claim.pickup_deadline < today).all()
    for c in expired:
        item = c.item
        if item.status != '待取回':
            continue
        c.status, c.decision_note, c.reviewed_at = '已取消', '逾期未領取', today
        nxt = promote_next(item)
        notify(c.email,
               f'{c.claimant} 您好：\n\n您的認領申請 {c.code} 已超過領取期限（{PICKUP_DAYS} 天）未領取，系統已自動取消。\n'
               f'{item_block(item, with_link=False)}\n如有疑問請洽生輔組。\n' + SIGNATURE,
               subject=f'【CGU LostFound+】認領申請 {c.code} 逾期未領取，已取消')
        notify('管理員', f'{c.code} 逾期未領取已自動取消' + (f'，{nxt.code} 已遞補' if nxt else '，物品回到已公告'))
        count += 1
    return count


def check_lost_reports(today):
    reminded = closed = 0
    for r in LostReport.query.filter_by(status='協尋中').all():
        active = r.last_active_at or r.verified_at or r.created_at
        if r.reminded_at is None and (today - active).days >= LOST_REMIND_DAYS:
            r.reminded_at = today
            notify(r.email,
                   f'{r.owner} 您好：\n\n您的協尋單 {r.code}（{r.core_name}）已登記 {LOST_REMIND_DAYS} 天，'
                   '請問還在尋找嗎？\n\n'
                   f'● 還在找：請打開 {r.result_url} 按「還在找，繼續協尋」。\n'
                   f'● 已經找到或不用了：在同一個頁面按「取消協尋」。\n\n'
                   f'若 {LOST_CLOSE_DAYS} 天內沒有回應，系統會自動結案，之後不再寄送通知。\n' + SIGNATURE,
                   subject=f'【CGU LostFound+】協尋單 {r.code} 還在找嗎？')
            reminded += 1
        elif r.reminded_at is not None and (today - r.reminded_at).days >= LOST_CLOSE_DAYS:
            close_lost_report(r, '已結案')
            r.closed_at = today
            notify(r.email,
                   f'{r.owner} 您好：\n\n您的協尋單 {r.code}（{r.core_name}）因 {LOST_CLOSE_DAYS} 天內沒有回應，'
                   '系統已自動結案，之後不會再寄送比對通知。\n若仍在尋找，歡迎重新登記協尋單。\n' + SIGNATURE,
                   subject=f'【CGU LostFound+】協尋單 {r.code} 已自動結案')
            closed += 1
    return reminded, closed


def cleanup_unverified(today, delete_photo=None):
    limit = today - timedelta(hours=VERIFY_HOURS)
    claims = Claim.query.filter(Claim.status == '待驗證', Claim.created_at < limit).all()
    for c in claims:
        db.session.delete(c)
    reports = LostReport.query.filter(LostReport.status == '待驗證', LostReport.created_at < limit).all()
    photos = [r.image for r in reports if r.image]
    for r in reports:
        db.session.delete(r)
    if delete_photo:
        for p in photos:
            try:
                delete_photo(p)
            except Exception:
                pass
    return len(claims), len(reports)


def apply_retention(today, delete_photo=None):
    """案件結束超過 RETENTION_DAYS 天：去識別化個資、刪除協尋參考照片與舊通知。"""
    limit = today - timedelta(days=RETENTION_DAYS)
    removed = {'claims': 0, 'reports': 0, 'items': 0, 'notifications': 0}
    for c in Claim.query.filter(Claim.status.in_(FINAL_CLAIM_STATUSES), Claim.claimant != '（已刪除）').all():
        ended = c.collected_at or c.reviewed_at or c.created_at
        if ended and ended < limit:
            c.claimant, c.email, c.note = '（已刪除）', '', None
            c.feature1 = c.feature2 = '（已刪除）'
            removed['claims'] += 1
    for r in LostReport.query.filter(LostReport.status.in_(('已取消', '已結案')),
                                     LostReport.owner != '（已刪除）').all():
        if r.closed_at and r.closed_at < limit:
            if r.image and delete_photo:
                try:
                    delete_photo(r.image)
                except Exception:
                    pass
            r.owner, r.email, r.image = '（已刪除）', '', None
            r.features = r.location = r.holder_name = None
            removed['reports'] += 1
    for item in FoundItem.query.filter(FoundItem.status.in_(('已認領', '已處置', '已退件')),
                                       FoundItem.finder != '（已刪除）').all():
        if item.closed_at and item.closed_at < limit:
            item.finder, item.holder_name = '（已刪除）', None
            removed['items'] += 1
    removed['notifications'] = Notification.query.filter(Notification.created_at < limit).delete(
        synchronize_session=False)
    return removed


def run_daily(today=None, tasks=DEFAULT_TASKS, delete_photo=None):
    """執行每日工作，回傳摘要文字清單。呼叫端負責 commit 與寄信。"""
    today = today or now()
    summary = []
    if 'overdue' in tasks:
        summary.append(f'逾期：{check_overdue(today)} 件')
    if 'pickup' in tasks:
        summary.append(f'逾期未領取取消：{check_pickup(today)} 件')
    if 'lost' in tasks:
        reminded, closed = check_lost_reports(today)
        summary.append(f'協尋提醒：{reminded} 張、自動結案：{closed} 張')
    if 'unverified' in tasks:
        c, r = cleanup_unverified(today, delete_photo)
        summary.append(f'清除未驗證：申請 {c} 筆、協尋單 {r} 張')
    if 'retention' in tasks:
        removed = apply_retention(today, delete_photo)
        summary.append('個資清除：申請 {claims}、協尋單 {reports}、物品 {items}、通知 {notifications}'.format(**removed))
    return summary
