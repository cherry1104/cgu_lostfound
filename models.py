import json
import os
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text, update

from mailer import is_valid_email, send_email

db = SQLAlchemy()
CATEGORIES = ['電子產品', '證件', '錢包', '衣物', '文具', '鑰匙', '寵物', '其他']
# 這些類別在前台改用馬賽克照片，並遮罩持有人姓名、證號、地址
SENSITIVE_CATEGORIES = ('證件', '錢包')

# 前台可看見、可認領／候補的物品狀態
PUBLIC_STATUSES = ('已公告', '逾期', '認領審核中')
# 仍在進行中的認領申請（同一 Email 不可對同一物品重複申請）
ACTIVE_CLAIM_STATUSES = ('待驗證', '審核中', '候補中', '已核准')
# 已結束的認領申請（個資保存期限從這時開始算）
FINAL_CLAIM_STATUSES = ('已駁回', '已取消', '已領取', '已結案', '已撤回')

TAIPEI = timezone(timedelta(hours=8))
SIGNATURE = '\n— CGU LostFound+ 長庚大學失物招領系統（系統自動寄送，請勿直接回信）'


def now():
    """台灣時間（不含時區資訊）。Render 主機是 UTC，統一用這個避免差 8 小時。"""
    return datetime.now(TAIPEI).replace(tzinfo=None)


def env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def setting(name, default=''):
    return os.environ.get(name, default).strip() or default


# 可在 .env／Render 調整的規則
PICKUP_DAYS = env_int('PICKUP_DAYS', 7)                  # 核准後幾天內要領取
VERIFY_HOURS = env_int('VERIFY_HOURS', 24)               # Email 驗證連結有效時數
LOST_REMIND_DAYS = env_int('LOST_REMIND_DAYS', 60)       # 協尋多久後詢問是否還在找
LOST_CLOSE_DAYS = env_int('LOST_CLOSE_DAYS', 7)          # 詢問後幾天沒回應就結案
RETENTION_DAYS = env_int('RETENTION_DAYS', 180)          # 案件結束後保留個資天數
EMAIL_VERIFY = os.environ.get('EMAIL_VERIFY', '1') != '0'


def allowed_domains():
    raw = os.environ.get('ALLOWED_EMAIL_DOMAINS', '')
    return [d.strip().lower().lstrip('@') for d in raw.split(',') if d.strip()]


def email_allowed(email):
    """合法 Email，且（有設定時）屬於允許的網域，例如 cgu.edu.tw。"""
    if not is_valid_email(email):
        return False
    domains = allowed_domains()
    if not domains:
        return True
    host = email.rsplit('@', 1)[1].lower()
    return any(host == d or host.endswith('.' + d) for d in domains)


# ---------------------------------------------------------------------------
# 個資遮罩
# ---------------------------------------------------------------------------
def mask_name(name):
    """姓名只保留第一個與最後一個字：王小明 → 王○明、陳一 → 陳○。"""
    name = (name or '').strip()
    if len(name) <= 1:
        return '○' if name else ''
    if len(name) == 2:
        return name[0] + '○'
    return name[0] + '○' * (len(name) - 2) + name[-1]


_ID_RE = re.compile(r'(?<![A-Za-z0-9])[A-Za-z][12890]\d{8}(?![A-Za-z0-9])')     # 身分證／居留證號
_LONG_NUM_RE = re.compile(r'(?<![A-Za-z0-9])[A-Za-z]{0,2}\d{6,}(?![A-Za-z0-9])')  # 學號、卡號、電話
_ADDRESS_RE = re.compile(
    r'([一-鿿]{1,3}[市縣])[一-鿿\d０-９\-－之]*?[路街道巷弄號樓段村里鄰][一-鿿\d０-９\-－之]*')


def _mask_token(s):
    return s[:2] + '*' * max(len(s) - 4, 2) + s[-2:] if len(s) > 4 else '*' * len(s)


def mask_text(text, holder_name=None):
    """遮罩文字中的證號、長號碼、地址與持有人姓名。"""
    if not text:
        return text
    out = _ID_RE.sub(lambda m: _mask_token(m.group()), text)
    out = _LONG_NUM_RE.sub(lambda m: _mask_token(m.group()), out)
    out = _ADDRESS_RE.sub(lambda m: m.group(1) + '＊＊＊', out)
    if holder_name and len(holder_name.strip()) >= 2:
        out = out.replace(holder_name.strip(), mask_name(holder_name))
    return out


def new_token():
    return uuid4().hex


# ---------------------------------------------------------------------------
# 資料表
# ---------------------------------------------------------------------------
class FoundItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(40), nullable=False)
    color = db.Column(db.String(40))          # 選填：顏色（供智慧比對）
    brand = db.Column(db.String(80))          # 選填：品牌／品種（供智慧比對）
    holder_name = db.Column(db.String(40))    # 選填：證件／錢包上的姓名（前台遮罩顯示）
    location = db.Column(db.String(120), nullable=False)
    found_at = db.Column(db.DateTime, nullable=False)
    description = db.Column(db.Text, nullable=False, default='')
    finder = db.Column(db.String(100), nullable=False)
    image = db.Column(db.String(120), nullable=False)
    extra_images = db.Column(db.Text)         # 其他照片檔名（JSON 陣列）
    storage = db.Column(db.String(120))       # 存放／領取地點
    status = db.Column(db.String(30), default='待審核', nullable=False)
    created_at = db.Column(db.DateTime, default=now, nullable=False)
    published_at = db.Column(db.DateTime)
    extended = db.Column(db.Boolean, default=False)
    review_note = db.Column(db.Text)
    disposal = db.Column(db.String(30))       # 處置方式：捐贈／轉交警方／銷毀…
    disposal_note = db.Column(db.Text)
    closed_at = db.Column(db.DateTime)        # 已認領／已處置／已退件的時間（個資保存期限起算）
    claims = db.relationship('Claim', backref='item', lazy=True, order_by='Claim.id')

    @property
    def code(self):
        return f'FI{self.id:05d}'

    @property
    def images(self):
        extra = []
        if self.extra_images:
            try:
                extra = [x for x in json.loads(self.extra_images) if isinstance(x, str)]
            except ValueError:
                extra = []
        return [self.image] + extra

    @property
    def sensitive(self):
        return self.category in SENSITIVE_CATEGORIES

    @property
    def public_name(self):
        """前台顯示用名稱：敏感類別會遮罩姓名、證號、地址。"""
        return mask_text(self.name, self.holder_name) if self.sensitive else self.name

    @property
    def masked_holder(self):
        return mask_name(self.holder_name) if self.holder_name else ''

    @property
    def pickup_place(self):
        return self.storage or setting('DEFAULT_STORAGE', '生輔組')


class Claim(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey('found_item.id'), nullable=False)
    token = db.Column(db.String(32), index=True)   # 申請人專屬查詢／撤回連結
    claimant = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(150), nullable=False)
    feature1 = db.Column(db.String(200), nullable=False)
    feature2 = db.Column(db.String(200), nullable=False)
    note = db.Column(db.Text)
    # 待驗證／審核中／候補中／已核准／已駁回／已取消／已領取／已結案／已撤回
    status = db.Column(db.String(30), default='審核中', nullable=False)
    decision_note = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now)
    verified_at = db.Column(db.DateTime)
    reviewed_at = db.Column(db.DateTime)
    approved_at = db.Column(db.DateTime)
    pickup_deadline = db.Column(db.DateTime)
    collected_at = db.Column(db.DateTime)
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

    @property
    def status_url(self):
        return public_url(f'/claim/{self.token}') if self.token else ''


class LostReport(db.Model):
    """失主主動協尋單。"""
    id = db.Column(db.Integer, primary_key=True)
    token = db.Column(db.String(32), unique=True, nullable=False, default=new_token)
    owner = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(150), nullable=False)
    category = db.Column(db.String(40), nullable=False)
    core_name = db.Column(db.String(80), nullable=False)    # 物品核心名稱，例：狗、筆
    color = db.Column(db.String(40))
    brand = db.Column(db.String(80))                         # 品牌／品種
    holder_name = db.Column(db.String(40))                   # 證件／錢包上的姓名
    features = db.Column(db.Text)                            # 其他特徵
    location = db.Column(db.String(120))
    lost_start = db.Column(db.Date)
    lost_end = db.Column(db.Date)
    image = db.Column(db.String(120))                        # 參考照片（Supabase 檔名）
    # 待驗證／協尋中／已取消／已結案
    status = db.Column(db.String(30), default='協尋中', nullable=False)
    created_at = db.Column(db.DateTime, default=now, nullable=False)
    verified_at = db.Column(db.DateTime)
    last_active_at = db.Column(db.DateTime)                  # 最後一次確認「還在找」
    reminded_at = db.Column(db.DateTime)                     # 寄出「還在找嗎？」的時間
    closed_at = db.Column(db.DateTime)
    matches = db.relationship('MatchRecord', backref='report', lazy=True,
                              order_by='MatchRecord.score.desc()')

    @property
    def code(self):
        return f'LR{self.id:05d}'

    @property
    def result_url(self):
        return public_url(f'/lost/result/{self.token}')

    @property
    def masked_email(self):
        if '@' not in (self.email or ''):
            return ''
        user, host = self.email.split('@', 1)
        return f'{user[:2]}***@{host}'


class MatchRecord(db.Model):
    """協尋單與拾獲物的比對紀錄；用來避免同一組合重複寄信。"""
    id = db.Column(db.Integer, primary_key=True)
    report_id = db.Column(db.Integer, db.ForeignKey('lost_report.id'), nullable=False)
    item_id = db.Column(db.Integer, db.ForeignKey('found_item.id'), nullable=False)
    score = db.Column(db.Integer, nullable=False)
    detail = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now, nullable=False)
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
    created_at = db.Column(db.DateTime, default=now, nullable=False)
    sent_at = db.Column(db.DateTime)


# ---------------------------------------------------------------------------
# 舊資料庫自動升級（db.create_all() 不會修改既有資料表）
# ---------------------------------------------------------------------------
_NEW_COLUMNS = {
    'found_item': {'color': 'VARCHAR(40)', 'brand': 'VARCHAR(80)', 'holder_name': 'VARCHAR(40)',
                   'extra_images': 'TEXT', 'storage': 'VARCHAR(120)', 'disposal': 'VARCHAR(30)',
                   'disposal_note': 'TEXT', 'closed_at': 'TIMESTAMP'},
    'claim': {'created_at': 'TIMESTAMP', 'token': 'VARCHAR(32)', 'verified_at': 'TIMESTAMP',
              'approved_at': 'TIMESTAMP', 'pickup_deadline': 'TIMESTAMP'},
    'lost_report': {'holder_name': 'VARCHAR(40)', 'verified_at': 'TIMESTAMP',
                    'last_active_at': 'TIMESTAMP', 'reminded_at': 'TIMESTAMP', 'closed_at': 'TIMESTAMP'},
    'notification': {'subject': 'VARCHAR(200)', 'status': 'VARCHAR(30)',
                     'error': 'TEXT', 'sent_at': 'TIMESTAMP'},
}


def upgrade_schema():
    """補上新欄位、移除舊的唯一索引。可重複執行。"""
    engine = db.engine
    statements = ['DROP INDEX IF EXISTS one_pending_claim_per_item']
    inspector = inspect(engine)
    # 依照模型自動補齊資料庫缺少的欄位（不論是哪一版留下來的舊資料表）
    for table in db.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue
        existing = {c['name'] for c in inspector.get_columns(table.name)}
        hints = _NEW_COLUMNS.get(table.name, {})
        for col in table.columns:
            if col.name in existing or col.primary_key:
                continue
            try:
                ddl = hints.get(col.name) or col.type.compile(dialect=engine.dialect)
            except Exception:
                ddl = 'TEXT'
            statements.append(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {ddl}')
    statements += [
        'CREATE INDEX IF NOT EXISTS ix_claim_item_status ON claim (item_id, status)',
        'CREATE INDEX IF NOT EXISTS ix_claim_token ON claim (token)',
        "UPDATE notification SET status = '系統紀錄' WHERE status IS NULL",
        "UPDATE lost_report SET last_active_at = created_at WHERE last_active_at IS NULL",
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
        n.sent_at = now() if ok else None
        db.session.commit()
        sent += ok
        failed += not ok
    return sent, failed


# ---------------------------------------------------------------------------
# 通知內容樣板
# ---------------------------------------------------------------------------
def item_block(item, with_link=True):
    lines = (f'物品編號：{item.code}\n'
             f'物品名稱：{item.public_name}\n'
             f'分類：{item.category}\n'
             f'拾獲地點：{item.location}\n'
             f'拾獲時間：{item.found_at:%Y-%m-%d %H:%M}\n')
    if with_link:
        lines += f'物品頁面：{public_url(f"/item/{item.id}")}\n'
    return lines


def pickup_block(claim):
    item = claim.item
    deadline = f'{claim.pickup_deadline:%Y-%m-%d %H:%M}' if claim.pickup_deadline else '—'
    return (f'領取地點：{item.pickup_place}\n'
            f'開放時間：{setting("PICKUP_HOURS", "週一至週五 09:00–17:00")}\n'
            f'領取期限：{deadline} 前（逾期未領取將自動取消，並讓給下一位候補者）\n'
            '請攜帶：學生證或身分證件，現場會再次核對物品特徵。\n')


def claim_link_block(claim):
    return f'查看申請進度或撤回申請：{claim.status_url}\n' if claim.token else ''


def match_mail_body(report, results):
    """results: [(item, MatchResult)]"""
    lines = [f'{report.owner} 您好：', '',
             f'您的協尋單 {report.code}（{report.core_name}）有新的拾獲物品可能吻合：', '']
    for item, r in results:
        lines.append(f'■ 吻合度 {r.score}%｜{r.level}')
        lines.append(item_block(item))
        pts = r.points()
        if pts:
            lines.append('吻合的地方：')
            lines += [f'  ・{p}' for p in pts]
        lines.append('')
    lines += ['若確認是您的物品，請開啟物品頁面提出認領申請，並提供兩項物品特徵供管理員核對。',
              '前台照片為模糊處理，實際物品以現場核對為準。', '',
              f'查看所有比對結果：{report.result_url}',
              '若已經找到東西、不需要再收到通知，請在上面的頁面按「取消協尋」。',
              SIGNATURE]
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# 認領流程共用：遞補、生效
# ---------------------------------------------------------------------------
def promote_next(item):
    """把最早的候補者遞補為「審核中」；沒有候補時物品改回「已公告」。回傳被遞補的申請或 None。"""
    nxt = (Claim.query.filter_by(item_id=item.id, status='候補中')
           .order_by(Claim.id).with_for_update().first())
    if nxt is None:
        item.status = '已公告'
        return None
    nxt.status = '審核中'
    item.status = '認領審核中'
    notify(nxt.email,
           f'{nxt.claimant} 您好：\n\n您的認領申請 {nxt.code} 已由「候補」遞補為「審核中」，'
           f'管理員將開始核對您提供的物品特徵。\n\n{item_block(item, with_link=False)}\n'
           f'您提供的特徵：{nxt.feature1}；{nxt.feature2}\n審核結果將再以 Email 通知。\n'
           + claim_link_block(nxt) + SIGNATURE,
           subject=f'【CGU LostFound+】候補遞補通知：認領申請 {nxt.code} 開始審核')
    notify('管理員', f'物品 {item.code}：候補 {nxt.code} 已自動遞補為審核中')
    return nxt


def activate_claim(claim, item):
    """把一筆（已驗證的）申請排入：沒人審核中就是「審核中」，否則「候補中」。
    呼叫前請先鎖定 item。回傳狀態說明文字。"""
    has_pending = Claim.query.filter(Claim.item_id == item.id, Claim.status == '審核中',
                                     Claim.id != claim.id).first() is not None
    claim.status = '候補中' if has_pending else '審核中'
    claim.verified_at = claim.verified_at or now()
    db.session.flush()
    if has_pending:
        state_text = f'候補第 {claim.queue_position} 順位'
    else:
        item.status = '認領審核中'
        state_text = '審核中'
    notify('管理員', f'物品 {item.code} 有新的認領申請 {claim.code}（{state_text}）')
    notify(claim.email,
           f'{claim.claimant} 您好：\n\n您的認領申請 {claim.code} 已成立，目前狀態：{state_text}。\n\n'
           f'{item_block(item, with_link=False)}\n'
           + ('目前此物品已有其他申請人在審核中。若該申請被駁回或撤回，系統會依順位自動遞補，並寄信通知您。\n'
              if has_pending else '管理員會核對您提供的兩項特徵，審核結果將以 Email 通知。\n')
           + claim_link_block(claim) + SIGNATURE,
           subject=f'【CGU LostFound+】認領申請 {claim.code} 已成立（{state_text}）')
    return state_text


def close_lost_report(report, status):
    report.status = status
    report.closed_at = now()
