import os
from datetime import datetime
from uuid import uuid4

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text, update

from mailer import is_valid_email, send_email

db = SQLAlchemy()
CATEGORIES = ['電子產品', '證件', '錢包', '衣物', '文具', '鑰匙', '寵物', '其他']

# 前台可看見、可認領／候補的物品狀態
PUBLIC_STATUSES = ('已公告', '逾期', '認領審核中')
# 仍在進行中的認領申請（同一 Email 不可對同一物品重複申請）
ACTIVE_CLAIM_STATUSES = ('審核中', '候補中', '已核准')


class FoundItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(40), nullable=False)
    color = db.Column(db.String(40))          # 選填：顏色（供智慧比對）
    brand = db.Column(db.String(80))          # 選填：品牌／品種（供智慧比對）
    location = db.Column(db.String(120), nullable=False)
    found_at = db.Column(db.DateTime, nullable=False)
    description = db.Column(db.Text, nullable=False)
    finder = db.Column(db.String(100), nullable=False)
    image = db.Column(db.String(120), nullable=False)
    status = db.Column(db.String(30), default='待審核', nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)
    published_at = db.Column(db.DateTime)
    extended = db.Column(db.Boolean, default=False)
    review_note = db.Column(db.Text)
    claims = db.relationship('Claim', backref='item', lazy=True, order_by='Claim.id')

    @property
    def code(self):
        return f'FI{self.id:05d}'


class Claim(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey('found_item.id'), nullable=False)
    claimant = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(150), nullable=False)
    feature1 = db.Column(db.String(200), nullable=False)
    feature2 = db.Column(db.String(200), nullable=False)
    note = db.Column(db.Text)
    # 審核中／候補中／已核准／已駁回／已取消／已領取／已結案
    status = db.Column(db.String(30), default='審核中', nullable=False)
    decision_note = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.now)
    reviewed_at = db.Column(db.DateTime)
    collected_at = db.Column(db.DateTime)
    # 已移除「同一物品只能有一筆審核中」的唯一索引，改為一般索引以支援候補
    __table_args__ = (db.Index('ix_claim_item_status', 'item_id', 'status'),)

    @property
    def code(self):
        return f'CR{self.id:05d}'

    @property
    def queue_position(self):
        """候補順位（1 起算），非候補中回傳 None。"""
        if self.status != '候補中':
            return None
        return Claim.query.filter(
            Claim.item_id == self.item_id,
            Claim.status == '候補中',
            Claim.id <= self.id,
        ).count()


class LostReport(db.Model):
    """失主主動協尋單。"""
    id = db.Column(db.Integer, primary_key=True)
    token = db.Column(db.String(32), unique=True, nullable=False, default=lambda: uuid4().hex)
    owner = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(150), nullable=False)
    category = db.Column(db.String(40), nullable=False)
    core_name = db.Column(db.String(80), nullable=False)    # 物品核心名稱，例：狗、筆
    color = db.Column(db.String(40))
    brand = db.Column(db.String(80))                         # 品牌／品種
    features = db.Column(db.Text)                            # 其他特徵
    location = db.Column(db.String(120))
    lost_start = db.Column(db.Date)
    lost_end = db.Column(db.Date)
    image = db.Column(db.String(120))                        # 參考照片（Supabase 檔名）
    status = db.Column(db.String(30), default='協尋中', nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)
    matches = db.relationship('MatchRecord', backref='report', lazy=True,
                              order_by='MatchRecord.score.desc()')

    @property
    def code(self):
        return f'LR{self.id:05d}'


class MatchRecord(db.Model):
    """協尋單與拾獲物的比對紀錄；用來避免同一組合重複寄信。"""
    id = db.Column(db.Integer, primary_key=True)
    report_id = db.Column(db.Integer, db.ForeignKey('lost_report.id'), nullable=False)
    item_id = db.Column(db.Integer, db.ForeignKey('found_item.id'), nullable=False)
    score = db.Column(db.Integer, nullable=False)
    detail = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)
    item = db.relationship('FoundItem')
    __table_args__ = (db.UniqueConstraint('report_id', 'item_id', name='uq_match_report_item'),)


class Notification(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    recipient = db.Column(db.String(150), nullable=False)
    subject = db.Column(db.String(200))
    message = db.Column(db.Text, nullable=False)
    # 系統紀錄／待寄送／寄送中／已寄出／寄送失敗
    status = db.Column(db.String(30), default='系統紀錄')
    error = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)
    sent_at = db.Column(db.DateTime)


# ---------------------------------------------------------------------------
# 舊資料庫自動升級（db.create_all() 不會修改既有資料表）
# ---------------------------------------------------------------------------
_NEW_COLUMNS = {
    'found_item': {'color': 'VARCHAR(40)', 'brand': 'VARCHAR(80)'},
    'claim': {'created_at': 'TIMESTAMP'},
    'notification': {'subject': 'VARCHAR(200)', 'status': 'VARCHAR(30)',
                     'error': 'TEXT', 'sent_at': 'TIMESTAMP'},
}


def upgrade_schema():
    """補上新欄位、移除舊的唯一索引。可重複執行。"""
    engine = db.engine
    statements = ['DROP INDEX IF EXISTS one_pending_claim_per_item']
    inspector = inspect(engine)
    for table, columns in _NEW_COLUMNS.items():
        if not inspector.has_table(table):
            continue
        existing = {c['name'] for c in inspector.get_columns(table)}
        for name, ddl in columns.items():
            if name not in existing:
                statements.append(f'ALTER TABLE {table} ADD COLUMN {name} {ddl}')
    statements += [
        'CREATE INDEX IF NOT EXISTS ix_claim_item_status ON claim (item_id, status)',
        "UPDATE notification SET status = '系統紀錄' WHERE status IS NULL",
    ]
    if engine.dialect.name == 'postgresql':
        # Supabase：開啟 RLS 且不建立任何 policy，等於封鎖公開金鑰經 Data API 存取；
        # 本網站以資料庫擁有者身分直接連線，不受影響。
        statements += [f'ALTER TABLE {t} ENABLE ROW LEVEL SECURITY'
                       for t in ('found_item', 'claim', 'lost_report', 'match_record', 'notification')]
    for sql in statements:
        try:
            with engine.begin() as conn:
                conn.execute(text(sql))
        except Exception:  # 另一個程式同時升級時可能已加入，忽略即可
            pass


# ---------------------------------------------------------------------------
# 通知：寫入 Notification，若收件者為合法 Email 則 commit 後由 dispatch 真正寄出
# ---------------------------------------------------------------------------
def public_url(path=''):
    base = os.environ.get('PUBLIC_BASE_URL', 'http://127.0.0.1:5000').rstrip('/')
    return base + path


def notify(to, msg, subject=None):
    """建立通知。

    - 收件者為 '管理員' 且設定了 ADMIN_EMAIL：改寄到 ADMIN_EMAIL。
    - 收件者為合法 Email：狀態設為「待寄送」，於 commit 後呼叫 dispatch_notifications() 寄出。
    - 其他（例如拾獲者姓名）：只記錄為「系統紀錄」。
    """
    if to == '管理員' and is_valid_email(os.environ.get('ADMIN_EMAIL', '')):
        to = os.environ['ADMIN_EMAIL'].strip()
    status = '待寄送' if is_valid_email(to) else '系統紀錄'
    n = Notification(recipient=to, message=msg,
                     subject=subject or 'CGU LostFound+ 系統通知', status=status)
    db.session.add(n)
    return n


def dispatch_notifications(limit=50):
    """寄出所有「待寄送」的通知並更新結果。請在 db.session.commit() 之後呼叫。

    以條件式 UPDATE 先把狀態改為「寄送中」，避免前台與後台兩個程式重複寄出同一封。
    """
    ids = [n.id for n in Notification.query.filter_by(status='待寄送')
           .order_by(Notification.id).limit(limit).all()]
    sent = failed = 0
    for nid in ids:
        claimed = db.session.execute(
            update(Notification)
            .where(Notification.id == nid, Notification.status == '待寄送')
            .values(status='寄送中')
        ).rowcount
        db.session.commit()
        if claimed != 1:
            continue
        n = db.session.get(Notification, nid)
        ok, info = send_email(n.recipient, n.subject, n.message)
        n.status = '已寄出' if ok else '寄送失敗'
        n.error = None if ok else info
        n.sent_at = datetime.now() if ok else None
        db.session.commit()
        sent += ok
        failed += not ok
    return sent, failed


# ---------------------------------------------------------------------------
# 通知內容樣板
# ---------------------------------------------------------------------------
def item_block(item):
    return (
        f'物品編號：{item.code}\n'
        f'物品名稱：{item.name}\n'
        f'分類：{item.category}\n'
        f'拾獲地點：{item.location}\n'
        f'拾獲時間：{item.found_at:%Y-%m-%d %H:%M}\n'
        f'物品頁面：{public_url(f"/item/{item.id}")}\n'
    )


def match_mail_body(report, results):
    """results: [(item, MatchResult)]"""
    lines = [f'{report.owner} 您好：', '',
             f'您的協尋單 {report.code}（{report.core_name}）有新的拾獲物品可能吻合：', '']
    for item, r in results:
        detail = [f'規則 {r.text_score}%']
        if getattr(r, 'ai_score', None) is not None:
            detail.append(f'AI 語意 {r.ai_score}%')
        detail.append(f'照片 {r.image_score}%' if r.image_score is not None else '無照片比對')
        lines.append(f'■ 總吻合度 {r.score}%（' + '，'.join(detail) + '）')
        lines.append(item_block(item))
        notes = ([f'AI：{r.ai_reason}'] if getattr(r, 'ai_reason', '') else []) + list(r.reasons)
        if notes:
            lines.append('比對說明：' + '；'.join(notes))
        lines.append('')
    lines += ['若確認是您的物品，請開啟物品頁面提出認領申請，並提供兩項物品特徵供管理員核對。',
              '前台照片為模糊處理，實際物品以現場核對為準。', '',
              f'查看所有比對結果：{public_url(f"/lost/result/{report.token}")}',
              '若已經找到東西、不需要再收到通知，請在上面的頁面按「取消協尋」。', '',
              '— CGU LostFound+ 長庚大學失物招領系統（系統自動寄送，請勿直接回信）']
    return '\n'.join(lines)
