"""前台中英文切換。字典的 key 是中文原文，找不到翻譯時直接顯示中文。
信件內容與後台維持中文。"""
from flask import session

LANGS = {'zh': '中文', 'en': 'English'}

EN = {
    # 導覽與頁籤
    'CGU LostFound+｜學生前台': 'CGU LostFound+ | Student Portal',
    '長庚大學失物招領系統｜課程原型': 'Chang Gung University Lost & Found | Course prototype',
    '登記拾獲': 'Report found item',
    '我遺失了東西': 'I lost something',
    '拾獲物品公告': 'Found items',
    '登記拾獲物品': 'Report a found item',
    '失主協尋登記': 'Lost item request',
    '物品': 'Item',
    '比對結果': 'Match results',
    '我的申請': 'My claim',
    # 搜尋
    '物品名稱': 'Item name',
    '所有類別': 'All categories',
    '拾獲地點': 'Found location',
    '遺失區間（起）': 'Lost from',
    '遺失區間（迄）': 'Lost until',
    '搜尋': 'Search',
    '目前日期條件：拾獲於 {start} ～ {end}（共 {count} 件）': 'Date filter: found {start} – {end} ({count} items)',
    '不限': 'any',
    '認領審核中・可候補': 'Claim under review · waitlist open',
    '地點': 'Location',
    '時間': 'Date',
    '查看／認領': 'View / Claim',
    '目前尚無符合條件的公告物品。找不到嗎？可以到「失主協尋登記」留下資料，有吻合物品時系統會寄信通知你。':
        'No matching items yet. Can’t find it? Submit a lost item request and we will email you when a match turns up.',
    # 分類
    '電子產品': 'Electronics', '證件': 'ID / Cards', '錢包': 'Wallet', '衣物': 'Clothing',
    '文具': 'Stationery', '鑰匙': 'Keys', '寵物': 'Pet', '其他': 'Other',
    # 狀態
    '已公告': 'Announced', '逾期': 'Overdue', '認領審核中': 'Claim under review', '待審核': 'Pending review',
    '待取回': 'Awaiting pickup', '已認領': 'Returned', '已處置': 'Disposed', '已退件': 'Rejected',
    '待驗證': 'Awaiting email confirmation', '審核中': 'Under review', '候補中': 'Waitlisted',
    '已核准': 'Approved', '已駁回': 'Rejected', '已取消': 'Cancelled', '已領取': 'Collected',
    '已結案': 'Closed', '已撤回': 'Withdrawn', '協尋中': 'Searching',
    # 登記拾獲
    '例：柴犬、黑色原子筆': 'e.g. Shiba Inu, black ballpoint pen',
    '分類': 'Category',
    '顏色（選填，有助於失主比對）': 'Color (optional, helps matching)',
    '例：黑色': 'e.g. black',
    '品牌／品種（選填）': 'Brand / breed (optional)',
    '例：Apple、柴犬': 'e.g. Apple, Shiba Inu',
    '證件／錢包上的姓名（選填）': 'Name on the ID / wallet (optional)',
    '只用於比對；前台只顯示頭尾兩字，例如 王○明': 'Used for matching only; shown publicly as first and last character, e.g. W○g',
    '拾獲時間': 'Found at',
    '拾獲者（測試名稱）': 'Finder (test name)',
    '照片（最多 3 張，每張 5MB 以內）': 'Photos (up to 3, max 5MB each)',
    '從相簿選擇（可多選）': 'Choose from gallery (multiple)',
    '直接拍照': 'Take a photo',
    '從相簿選擇': 'Choose from gallery',
    '物品描述（選填，供管理員比對，公開頁不顯示）': 'Description (optional, for staff only, not public)',
    '送出登記': 'Submit',
    # 協尋
    '送出並確認 Email 後，系統會立即與已公告物品比對；之後若有新物品經管理員核可公告且總吻合度達 {threshold}%，會自動寄信通知你。':
        'After you submit and confirm your email, we compare your request with announced items right away, and email you whenever a newly announced item scores {threshold}% or higher.',
    '「核心名稱」可填上位詞（如：狗、筆）或下位詞（如：柴犬、原子筆）；顏色留白時不會用顏色排除任何物品。':
        '“Item type” can be general (dog, pen) or specific (Shiba Inu, ballpoint pen). Leave color blank if unsure.',
    '姓名': 'Name',
    'Email（接收比對通知）': 'Email (for match notifications)',
    '只接受以下網域的信箱：{domains}': 'Only these email domains are accepted: {domains}',
    '物品核心名稱': 'Item type',
    '例：狗、筆': 'e.g. dog, pen',
    '請確認以下資料是否正確，確認後才會送出。': 'Please check the details below. Nothing is sent until you confirm.',
    '返回修改': 'Go back and edit',
    '確認送出': 'Confirm and submit',
    '（未填）': '(not filled in)',
    '照片': 'Photos',
    '顏色（選填）': 'Color (optional)',
    '例：白色': 'e.g. white',
    '遺失地點（選填）': 'Where you lost it (optional)',
    '例：圖書館二樓': 'e.g. Library 2F',
    '可能遺失日期（起）': 'Possibly lost from',
    '可能遺失日期（迄）': 'Possibly lost until',
    '參考照片（選填，5MB 以內；僅供系統比對與管理員查看）': 'Reference photo (optional, max 5MB; only for matching and staff)',
    '其他特徵（選填）': 'Other features (optional)',
    '例：紅色項圈、貼有貼紙、有刮痕': 'e.g. red collar, sticker, scratches',
    '送出協尋單': 'Submit request',
    # 物品詳情與認領
    '類別': 'Category',
    '狀態': 'Status',
    '持有人': 'Holder',
    '領取地點': 'Pickup location',
    '此物品已有 1 筆認領申請審核中{waiting}。你仍可送出申請，系統會將你排入候補；若前面的申請被駁回或撤回，會依順位自動遞補並寄信通知。':
        'This item already has a claim under review{waiting}. You can still apply and join the waitlist; if earlier claims are rejected or withdrawn, you move up automatically and get an email.',
    '，另有 {n} 人候補': ', {n} on the waitlist',
    '加入候補': 'Join the waitlist',
    '我要認領': 'Claim this item',
    '請提供兩項不同特徵，僅供管理員核對；送出後請到信箱點確認連結，申請才會成立。':
        'Give two different features for staff to verify. After submitting, confirm via the link in your email to make the claim valid.',
    '請提供兩項不同特徵，僅供管理員核對；審核結果會寄到你的 Email。':
        'Give two different features for staff to verify; the result will be emailed to you.',
    '特徵一，例如顏色': 'Feature 1, e.g. color',
    '特徵二，例如品牌': 'Feature 2, e.g. brand',
    '補充說明（選填）': 'Notes (optional)',
    '送出申請（加入候補）': 'Submit (join waitlist)',
    '送出認領申請': 'Submit claim',
    '回公告列表': 'Back to list',
    '模糊物品照片': 'Blurred item photo',
    '模糊物品縮圖': 'Blurred thumbnail',
    # 協尋結果
    '協尋比對結果': 'Match results',
    '協尋單': 'Request',
    '請到信箱確認': 'Please confirm your email',
    '這張協尋單還沒確認 Email。請按下方按鈕完成登記，系統會開始比對。': 'This request is not confirmed yet. Press the button below to confirm and start matching.',
    '確認 Email 並開始比對': 'Confirm email and start matching',
    '系統想確認你是否還在找。若還在找，請按「還在找，繼續協尋」。': 'We would like to know whether you are still looking. If so, press “Still looking”.',
    '還在找，繼續協尋': 'Still looking',
    '我已經找到了，取消協尋': 'I found it — cancel request',
    '確定要取消協尋嗎？取消後系統不會再寄送比對通知。': 'Cancel this request? You will no longer receive match emails.',
    '這張協尋單已{state}，系統不會再寄送比對通知。': 'This request is {state}; no more match emails will be sent.',
    '請收藏本頁網址以便日後查看。總吻合度門檻 {threshold}%，綜合名稱階層、顏色、品牌、特徵、地點、時間與照片輪廓計算。':
        'Bookmark this page to check back later. Match threshold {threshold}%, combining item type, color, brand, features, location, date and photo shape.',
    '總吻合度 {score}%': 'Match {score}%',
    '目前沒有達到門檻的已公告物品。之後有吻合物品公告時，系統會寄信到你登記的信箱（{email}）。':
        'No announced item reaches the threshold yet. When one does, we will email {email}.',
    # 我的申請
    '認領申請': 'Claim',
    '候補第 {n} 順位': 'Waitlist #{n}',
    '請按下方按鈕確認你的 Email，申請才會正式成立。': 'Press the button below to confirm your email and submit the claim.',
    '確認送出申請': 'Confirm claim',
    '開放時間': 'Opening hours',
    '領取期限': 'Pickup deadline',
    '請攜帶學生證或身分證件，現場會再次核對物品特徵。逾期未領取將自動取消。':
        'Bring your student or national ID; staff will check the features again. Unclaimed after the deadline, the claim is cancelled automatically.',
    '撤回申請': 'Withdraw claim',
    '確定要撤回這筆認領申請嗎？撤回後無法恢復。': 'Withdraw this claim? This cannot be undone.',
    '說明': 'Note',
    '你提供的特徵': 'Your features',
    # 個資
    '我已閱讀並同意': 'I have read and agree to the',
    '個人資料蒐集說明': 'personal data notice',
    '關閉': 'Close',
    # 表單錯誤與訊息
    '請選擇有效類別': 'Please choose a valid category',
    '請填寫所有必填欄位': 'Please fill in all required fields',
    '請上傳至少一張照片': 'Please upload at least one photo',
    '最多只能上傳 3 張照片': 'You can upload up to 3 photos',
    '照片僅接受 JPG、PNG 或 WEBP': 'Photos must be JPG, PNG or WEBP',
    '照片檔案無效': 'Invalid photo file',
    '照片上傳失敗，請稍後重試或檢查雲端設定': 'Photo upload failed, please try again later',
    '請勾選同意個人資料蒐集說明': 'Please agree to the personal data notice',
    '日期格式錯誤': 'Invalid date',
    '日期「{value}」看不懂，請用日曆選擇或寫成 2026-12-05；此日期條件已略過。':
        'Could not read the date “{value}”. Please use the calendar or type 2026-12-05; the filter was ignored.',
    '登記成功！紀錄編號 {code}，目前待管理員審核。': 'Submitted! Record {code} is waiting for staff review.',
    '請填寫姓名與物品核心名稱': 'Please enter your name and the item type',
    '請輸入正確的 Email，系統會用它寄送比對通知': 'Please enter a valid email; match notifications are sent there',
    '請使用學校信箱：{domains}': 'Please use a school email: {domains}',
    '已寄出確認信到 {email}，請在 {hours} 小時內點信中的連結完成登記，系統才會開始比對。':
        'A confirmation email was sent to {email}. Open the link within {hours} hours to finish; matching starts after that.',
    '協尋單 {code} 已建立！系統找到 {n} 件可能吻合的物品。': 'Request {code} created! We found {n} possible matches.',
    '協尋單 {code} 已建立！目前沒有吻合物品，有新公告吻合時會寄信通知你。': 'Request {code} created! No matches yet; we will email you when one turns up.',
    '找不到這張協尋單（連結可能已失效或資料已清除）。': 'Request not found (the link may have expired or the data was removed).',
    '這張協尋單的確認連結已超過 {hours} 小時，請重新登記。': 'This confirmation link is older than {hours} hours. Please submit again.',
    '這張協尋單目前狀態為「{status}」，不需要再取消。': 'This request is already “{status}”.',
    '已取消協尋，之後不會再寄送比對通知。恭喜你找回東西！': 'Request cancelled; no more match emails. Glad you found it!',
    '已確認，會繼續幫你協尋。': 'Thanks — we will keep looking.',
    '這件物品目前不在公告中（可能已被認領、正在等待領取或已下架）。': 'This item is no longer listed (it may have been claimed, be awaiting pickup, or been removed).',
    '此物品目前無法申請認領。': 'This item cannot be claimed right now.',
    '請提供姓名、正確的 Email 及兩項不同的物品特徵': 'Please give your name, a valid email and two different features',
    '你已經對此物品提出申請（{code}，{status}），請勿重複送出。': 'You already applied for this item ({code}, {status}).',
    '已寄出確認信到 {email}，請在 {hours} 小時內點信中的連結，認領申請才會成立。':
        'A confirmation email was sent to {email}. Open the link within {hours} hours to make your claim valid.',
    '認領申請 {code} 已成立，狀態：{state}。': 'Claim {code} submitted. Status: {state}.',
    '找不到這筆申請（連結可能已失效或資料已清除）。': 'Claim not found (the link may have expired or the data was removed).',
    '這筆申請的確認連結已超過 {hours} 小時，請重新申請。': 'This confirmation link is older than {hours} hours. Please apply again.',
    '已撤回認領申請 {code}。': 'Claim {code} withdrawn.',
    '這筆申請目前狀態為「{status}」，無法撤回。': 'This claim is “{status}” and cannot be withdrawn.',
    '檔案太大：照片請小於 5MB。': 'File too large: photos must be under 5MB.',
    '操作太頻繁，請稍後再試。': 'Too many requests, please try again later.',
}

PRIVACY_ZH = [
    ('蒐集機關', '長庚大學（課程專題原型：CGU LostFound+ 失物招領系統）'),
    ('蒐集目的', '失物招領、遺失物協尋比對、認領身分核對與通知。'),
    ('蒐集項目', '姓名、Email、物品特徵與照片；證件或錢包上的姓名僅用於比對，前台只顯示頭尾兩字。'),
    ('利用方式', '僅供本系統比對與通知、管理員審核使用；物品文字特徵會送交 AI 服務協助比對，但不含您的姓名與 Email。'),
    ('保存期間', '案件結束（領回、撤回、取消或結案）後保存 {days} 天，期滿自動刪除或去識別化。'),
    ('您的權利', '可依個人資料保護法請求查詢、更正、停止利用或刪除，請洽生輔組。不提供資料將無法使用本系統的登記與認領功能。'),
]
PRIVACY_EN = [
    ('Collector', 'Chang Gung University (course prototype: CGU LostFound+)'),
    ('Purpose', 'Lost & found, matching lost item requests, verifying claimants and sending notifications.'),
    ('Data', 'Name, email, item features and photos; names on IDs or wallets are used only for matching and shown publicly as first and last character.'),
    ('Use', 'Only for matching, notifications and staff review. Item text features are sent to an AI service for matching, without your name or email.'),
    ('Retention', 'Kept for {days} days after the case ends (collected, withdrawn, cancelled or closed), then deleted or de-identified.'),
    ('Your rights', 'You may request access, correction, stop of use or deletion under the Personal Data Protection Act; contact the Student Affairs office. Without this data, you cannot register or claim items.'),
]


def current_lang():
    lang = session.get('lang', 'zh')
    return lang if lang in LANGS else 'zh'


def translate(key, **kwargs):
    text = EN.get(key, key) if current_lang() == 'en' else key
    return text.format(**kwargs) if kwargs else text


def privacy_items():
    return PRIVACY_EN if current_lang() == 'en' else PRIVACY_ZH
