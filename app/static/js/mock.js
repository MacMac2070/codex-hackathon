/* TangTua AI: sample-data layer for visual checks. OFF by default.
   It is only loaded when the page address carries ?mock=1, and it answers the
   API calls below with made-up data in the shapes of docs/API.md. GET /api/passport
   still comes from the real server (an integrity block is added if it has none).
   Extras: ?mock=1&empty=1 shows empty states; share tokens "missing" and "expired"
   answer 404 and 410. */
(function () {
  'use strict';

  var realFetch = window.fetch.bind(window);
  var params = new URLSearchParams(window.location.search);
  var EMPTY = params.get('empty') === '1';

  var offsetMs = 0; // demo clock, moved by "advance time"
  function nowMs() {
    return Date.now() + offsetMs;
  }
  function iso(ms) {
    return new Date(ms === undefined ? nowMs() : ms).toISOString().replace(/\.\d{3}Z$/, 'Z');
  }
  function bkk(ms) {
    return new Date((ms === undefined ? nowMs() : ms) + 7 * 3600e3).toISOString().slice(0, 19) + '+07:00';
  }
  function bkkTime(ms) {
    return bkk(ms).slice(11, 16);
  }
  function B(th, en) {
    return { th: th, en: en };
  }
  function baht(n) {
    return '฿' + Number(n).toLocaleString('en-US');
  }

  var MIN = 60e3;
  var HOUR = 3600e3;
  var DAY = 24 * HOUR;

  // ---------- Chat ----------

  var messages = [];
  var nextId = 1;
  var nextLine = 100;
  function push(sender, kind, payload, at) {
    messages.push({ id: nextId++, sender: sender, kind: kind, payload: payload, created_at: iso(at) });
  }

  var checkinReplies = [
    { label: B('ขายดี', 'Good day'), action: 'checkin_good' },
    { label: B('พอได้', 'Okay'), action: 'checkin_okay' },
    { label: B('เงียบ', 'Slow'), action: 'checkin_slow' },
    { label: B('เท่าเมื่อวาน', 'Same as yesterday'), action: 'checkin_same' },
  ];

  function approval(id, status, expiresAt) {
    return {
      action_id: id,
      title: B('ส่ง Passport ให้ผู้ให้กู้', 'Share your Passport with a lender'),
      rows: [
        { label: B('ส่งอะไร', 'What'), value: TT_pick(B('สรุปรายได้ รายการ และที่มาของข้อมูล', 'Summary, lines and source trail')) },
        { label: B('ส่งให้ใคร', 'To whom'), value: TT_pick(B('สหกรณ์ตัวอย่าง (จำลอง)', 'Sample co-operative (simulated)')) },
        { label: B('ใช้ได้นาน', 'For how long'), value: TT_pick(B('30 วัน ยกเลิกได้ทุกเมื่อ', '30 days, withdraw any time')) },
      ],
      expires_at: iso(expiresAt),
      status: status,
      buttons: [
        { label: B('ตกลง', 'Yes'), decision: 'yes' },
        { label: B('ยังก่อน', 'Not now'), decision: 'no' },
      ],
    };
  }

  // Row values are plain strings in the contract, so the mock picks a language once.
  function TT_pick(v) {
    var lang = document.documentElement.lang === 'en' ? 'en' : 'th';
    return v[lang];
  }

  function seedChat() {
    var t0 = nowMs();
    push('bot', 'text', { text: B('สวัสดีครับคุณสมชาย ผมช่วยจดรายได้ให้เอง ไม่ต้องพิมพ์อะไร ส่งสลิปหรือไฟล์มาได้เลยครับ', 'Hello Somchai. I keep track of your income for you, with nothing to type. Just send a slip or any file.') }, t0 - 6 * HOUR);
    push('bot', 'payment', { amount_thb: 350, source: B('พร้อมเพย์', 'PromptPay'), time: '14:02', line_id: 'ln_901', tier: 'payment_verified' }, t0 - 4 * HOUR);
    push('user', 'file', { filename: 'ridehail_2026-10.png', mime: 'image/png', size: 284120, evidence_id: 'ev_mock1' }, t0 - 3 * HOUR);
    push('bot', 'status', { text: B('กำลังอ่านไฟล์', 'Reading your file'), state: 'working' }, t0 - 3 * HOUR + 2000);
    push('bot', 'status', { text: B('อ่านเสร็จแล้ว พบ 1 รายการ และตรงกับเงินเข้าบัญชี', 'Done. Found 1 line and it matches a bank credit'), state: 'done' }, t0 - 3 * HOUR + 9000);
    push('bot', 'card', {
      title: B('สรุปวันนี้', 'Today so far'),
      subtitle: B('28 พ.ย. 2026', '28 Nov 2026'),
      rows: [
        { label: B('พร้อมเพย์ 6 รายการ', 'PromptPay, 6 payments'), value: baht(2140), tier: 'payment_verified' },
        { label: B('แอปเรียกรถ', 'Ride-hailing app'), value: baht(10200), tier: 'bank_verified' },
        { label: B('เงินสด (ยืนยันเอง)', 'Cash (your estimate)'), value: baht(600), tier: 'confirmed_estimate' },
      ],
      total: { label: B('รวมที่นับ', 'Counted total'), value: baht(12940) },
      note: B('รายการที่มีข้อสังเกตจะไม่ถูกนับรวม', 'Lines with a possible issue are not counted.'),
      buttons: [
        { label: B('เปิด Passport', 'Open Passport'), url: '/passport' },
        { label: B('สรุปสัปดาห์นี้', 'This week'), action: 'summary' },
      ],
    }, t0 - 3 * HOUR + 12000);
    push('bot', 'status', { text: B('ไฟล์ courier_2026-09 อาจมีปัญหา ยังไม่นับรวม', 'courier_2026-09 has a possible issue. Not counted yet'), state: 'warn' }, t0 - 2 * HOUR);
    push('bot', 'approval', approval('act_old', 'expired', t0 - 90 * MIN), t0 - 2 * HOUR);
    push('user', 'text', { text: 'ขอส่งให้สหกรณ์หน่อยครับ' }, t0 - 20 * MIN);
    push('bot', 'approval', approval('act_1', 'pending', t0 + 14 * MIN + 32000), t0 - 20 * MIN + 3000);
    push('bot', 'text', { text: B('วันนี้ขายเป็นอย่างไรบ้างครับ แตะตอบได้เลย', 'How was business today? One tap is enough.'), quick_replies: checkinReplies }, t0 - 2 * MIN);
  }
  if (!EMPTY) seedChat();

  function botReply(action) {
    if (action.indexOf('checkin_') === 0) {
      push('bot', 'status', { text: B('บันทึกยอดประมาณการของวันนี้แล้ว', 'Saved today as a confirmed estimate'), state: 'done' });
      push('bot', 'text', { text: B('ขอบคุณครับ ผมจดไว้ให้แล้ว พรุ่งนี้เช้าจะสรุปให้ดูนะครับ', 'Thank you. I have noted it and will send a short summary in the morning.') });
    } else if (action === 'summary') {
      push('bot', 'card', {
        title: B('สรุปสัปดาห์นี้', 'This week'),
        rows: [
          { label: B('รายได้ที่นับ', 'Counted income'), value: baht(4620) },
          { label: B('ยืนยันแล้ว', 'Verified'), value: '81%' },
        ],
        total: { label: B('เฉลี่ยต่อวัน', 'Average per day'), value: baht(660) },
        buttons: [{ label: B('แชร์ให้ผู้ให้กู้', 'Share with a lender'), action: 'share_start' }],
      });
    } else if (action === 'share_start') {
      push('bot', 'approval', approval('act_' + nextId, 'pending', nowMs() + 15 * MIN));
    } else {
      push('bot', 'text', { text: B('รับทราบครับ', 'Understood.') });
    }
  }

  // ---------- Evidence ----------

  var evidence = EMPTY
    ? []
    : [
        { id: 'ev_m5', source_type: 'platform_screenshot', source_name: 'Delivery app', filename: 'delivery_2026-11.png', status: 'processing', period_start: null, period_end: null, uploaded_at: iso(nowMs() - 20000), line_count: 0, error: null, used_fallback: false, tamper_score: null, flags: [], _doneAt: Date.now() + 7000 },
        { id: 'ev_m4', source_type: 'platform_screenshot', source_name: 'Courier app', filename: 'courier_2026-09_doctored.png', status: 'done', period_start: '2026-09-01', period_end: '2026-09-30', uploaded_at: iso(nowMs() - 2 * HOUR), line_count: 1, error: null, used_fallback: false, tamper_score: 0.74, flags: ['possible_edit', 'total_mismatch'] },
        { id: 'ev_m3', source_type: 'bank_statement', source_name: 'Bank acct ****1234', filename: 'bank_statement_2026-10.pdf', status: 'done', period_start: '2026-10-01', period_end: '2026-10-31', uploaded_at: iso(nowMs() - 5 * HOUR), line_count: 14, error: null, used_fallback: true, tamper_score: 0.02, flags: [] },
        { id: 'ev_m2', source_type: 'platform_screenshot', source_name: 'Ride-hailing app', filename: 'ridehail_2026-10.png', status: 'done', period_start: '2026-10-01', period_end: '2026-10-31', uploaded_at: iso(nowMs() - 6 * HOUR), line_count: 1, error: null, used_fallback: false, tamper_score: 0.05, flags: [] },
        { id: 'ev_m1', source_type: null, source_name: null, filename: 'IMG_0412.heic', status: 'failed', period_start: null, period_end: null, uploaded_at: iso(nowMs() - DAY), line_count: 0, error: 'unsupported image', used_fallback: false, tamper_score: null, flags: [] },
      ];

  function listEvidence() {
    evidence.forEach(function (item) {
      if (item.status === 'processing' && item._doneAt && Date.now() >= item._doneAt) {
        item.status = 'done';
        item.line_count = 1;
        item.period_start = '2026-11-01';
        item.period_end = '2026-11-30';
        item.used_fallback = true;
        item.source_type = item.source_type || 'platform_screenshot';
        item.source_name = item.source_name || 'Delivery app';
      }
    });
    return {
      items: evidence.map(function (item) {
        var copy = {};
        Object.keys(item).forEach(function (k) {
          if (k.charAt(0) !== '_') copy[k] = item[k];
        });
        return copy;
      }),
    };
  }

  function addEvidence(filename) {
    var id = 'ev_m' + (evidence.length + 10);
    evidence.unshift({ id: id, source_type: null, source_name: null, filename: filename, status: 'processing', period_start: null, period_end: null, uploaded_at: iso(), line_count: 0, error: null, used_fallback: false, tamper_score: null, flags: [], _doneAt: Date.now() + 5000 });
    return id;
  }

  // ---------- Share links ----------

  var shares = EMPTY
    ? []
    : [
        { id: 'sh_1', token_hint: 'k3f9', recipient_name: 'สหกรณ์ตัวอย่าง (จำลอง)', created_at: iso(nowMs() - 2 * DAY), expires_at: iso(nowMs() + 28 * DAY), revoked_at: null, status: 'active', access_log: [{ viewed_at: iso(nowMs() - DAY) }, { viewed_at: iso(nowMs() - 3 * HOUR) }] },
        { id: 'sh_2', token_hint: '7c2a', recipient_name: 'Sample microfinance lender (simulated)', created_at: iso(nowMs() - 40 * DAY), expires_at: iso(nowMs() - 10 * DAY), revoked_at: null, status: 'expired', access_log: [{ viewed_at: iso(nowMs() - 35 * DAY) }] },
        { id: 'sh_3', token_hint: 'p0d1', recipient_name: 'Loan officer', created_at: iso(nowMs() - 12 * DAY), expires_at: iso(nowMs() + 18 * DAY), revoked_at: iso(nowMs() - 11 * DAY), status: 'revoked', access_log: [] },
      ];

  // ---------- Passport and verification ----------

  var tampered = false;
  var HASH = '9f2c4e1ab07d5563c1e8a4f09b7d2e6610c3a5f48e9d7b2c64a1f0e3d5b79c28';
  var HASH_TAMPERED = '41b7e09d3c5a8f6612e4d7c0a9b35f8e27d6c1a4093e5b7f8d2c6a10e4f93b75';
  var INTEGRITY = {
    passport_id: 'pp_mock2026',
    sha256: HASH,
    signature: 'mK9v0Yt3QmFzZTY0c2lnbmF0dXJlLXNhbXBsZS1vbmx5LW5vdC1yZWFsLWRhdGEtMDEyMzQ1Njc4OWFiY2RlZg==',
    public_key: 'c2FtcGxlLXB1YmxpYy1rZXktMzItYnl0ZXMtb25seSE=',
    key_id: 'demo-key-1',
    signed_at: iso(nowMs() - HOUR),
    verify_url: '/verify/pp_mock2026',
  };

  function emptyPassport() {
    return {
      worker: { display_name: 'Somchai K.' },
      summary: { avg_monthly_income_thb: 0, min_month_thb: 0, max_month_thb: 0, stable_months: 0, months_covered: 0, verified_share: 0, counted_total_thb: 0, flagged_count: 0, income_streams: 0, summary_text: B('', '') },
      months: [],
      lines: [],
      generated_at: iso(),
      integrity: null,
    };
  }

  function getPassport() {
    if (EMPTY) return Promise.resolve(emptyPassport());
    return realFetch('/api/passport', { headers: { Accept: 'application/json' } })
      .then(function (res) {
        if (!res.ok) throw new Error('passport ' + res.status);
        return res.json();
      })
      .then(function (passport) {
        if (!passport.integrity) passport.integrity = INTEGRITY;
        return passport;
      });
  }

  // ---------- Lender ----------

  var PRODUCTS = {
    items: [
      {
        id: 'nano-1',
        name: B('สินเชื่อนาโนเพื่ออาชีพ (ตัวอย่าง)', 'Nano finance for a livelihood (sample)'),
        kind: 'nano_finance',
        max_amount_thb: 100000,
        rate_ceiling_pct: 33,
        term_months: 24,
        requirements: B('รายได้สม่ำเสมออย่างน้อย 3 เดือน', 'At least 3 months of steady income'),
        indicative: { status: 'likely', indicative_amount_thb: 36000, reasons: [B('มีประวัติรายได้ครบ 3 เดือน', '3 full months of income on record'), B('รายได้ 81% ยืนยันด้วยข้อมูลการรับเงิน', '81% of income is verified by payment records')] },
      },
      {
        id: 'pl-1',
        name: B('สินเชื่อส่วนบุคคลภายใต้การกำกับ (ตัวอย่าง)', 'Regulated personal loan (sample)'),
        kind: 'personal_loan',
        max_amount_thb: 90000,
        rate_ceiling_pct: 25,
        term_months: 36,
        requirements: B('ประวัติรายได้ 6 เดือน', '6 months of income history'),
        indicative: { status: 'possible', indicative_amount_thb: 27000, reasons: [B('ประวัติรายได้ยังไม่ครบ 6 เดือน', 'Income history is shorter than 6 months')] },
      },
      {
        id: 'sme-1',
        name: B('สินเชื่อร้านค้ารายย่อย (ตัวอย่าง)', 'Small shop loan (sample)'),
        kind: 'microfinance',
        max_amount_thb: 300000,
        rate_ceiling_pct: 15,
        term_months: 48,
        requirements: B('ประวัติรายได้ 12 เดือน และทะเบียนการค้า', '12 months of income history and a trade registration'),
        indicative: { status: 'not_yet', indicative_amount_thb: 0, reasons: [B('ต้องมีประวัติรายได้ 12 เดือน', 'Needs 12 months of income history')] },
      },
    ],
    disclaimer: B('ผลเบื้องต้นจากข้อมูลตัวอย่าง ไม่ใช่การอนุมัติสินเชื่อ', 'Indicative only, from sample data. Not a credit decision.'),
  };

  function apr(body) {
    var P = Number(body.principal_thb);
    var daily = Number(body.informal.daily_payment_thb);
    var days = Number(body.informal.days);
    var rate = Number(body.regulated.apr_pct);
    var months = Number(body.regulated.months);
    var totalInformal = daily * days;
    // Daily rate that makes the repayments worth the amount borrowed (bisection).
    var lo = 0;
    var hi = 1;
    for (var i = 0; i < 60; i += 1) {
      var mid = (lo + hi) / 2;
      var pv = mid === 0 ? totalInformal : (daily * (1 - Math.pow(1 + mid, -days))) / mid;
      if (pv > P) lo = mid;
      else hi = mid;
    }
    var r = rate / 100 / 12;
    var monthly = r === 0 ? P / months : (P * r) / (1 - Math.pow(1 + r, -months));
    var totalRegulated = Math.round(monthly * months);
    return {
      informal: { total_repaid_thb: Math.round(totalInformal), interest_thb: Math.round(totalInformal - P), apr_pct: Math.round(lo * 365 * 1000) / 10 },
      regulated: { monthly_payment_thb: Math.round(monthly), total_repaid_thb: totalRegulated, interest_thb: Math.round(totalRegulated - P), apr_pct: rate },
      saving_thb: Math.round(totalInformal - totalRegulated),
      method: B('คิดอัตราต่อปีจากกระแสเงินจ่ายจริง (ลดต้นลดดอก)', 'Yearly rate worked out from the actual repayments (reducing balance).'),
    };
  }
  var APR_DEFAULT = { principal_thb: 10000, informal: { daily_payment_thb: 200, days: 60 }, regulated: { apr_pct: 25, months: 6 } };

  // ---------- Nudges, activity, worker ----------

  var nudges = EMPTY
    ? []
    : [
        { id: 'ng_1', type: 'flagged_line', item_ref: 'ln_003', text: B('ไฟล์ courier_2026-09 อาจมีปัญหา ยังไม่นับรวม ช่วยดูหน่อยนะครับ', 'courier_2026-09 has a possible issue and is not counted. Could you take a look?'), buttons: [{ label: B('ดูรายการ', 'Review it'), action: 'review' }], status: 'pending', created_at: iso(nowMs() - HOUR) },
        { id: 'ng_2', type: 'link_viewed', item_ref: 'sh_1', text: B('สหกรณ์ตัวอย่างเปิดดู Passport ของคุณแล้ว', 'The sample co-operative has opened your Passport.'), buttons: [{ label: B('ดูลิงก์', 'See links'), action: 'open_links' }], status: 'sent', created_at: iso(nowMs() - 3 * HOUR) },
        { id: 'ng_3', type: 'missing_evidence', item_ref: '2026-11', text: B('ยังไม่มีรายการเดินบัญชีเดือน พ.ย. ส่งมาเมื่อสะดวกนะครับ', 'There is no November bank statement yet. Send it when convenient.'), buttons: [{ label: B('ส่งไฟล์', 'Send a file'), action: 'upload' }, { label: B('เตือนทีหลัง', 'Later'), action: 'later' }], status: 'pending', created_at: iso(nowMs() - DAY) },
        { id: 'ng_4', type: 'weekly_brief', item_ref: '2026-W47', text: B('สรุปสัปดาห์ที่แล้ว รายได้ที่นับ 4,620 บาท', 'Last week: 4,620 baht of counted income.'), buttons: [], status: 'acted', created_at: iso(nowMs() - 6 * DAY) },
      ];

  var activity = EMPTY
    ? []
    : [
        { id: 7, kind: 'payment', text: B('จดรายได้ 350 บาทจากพร้อมเพย์ให้อัตโนมัติ (จำลอง)', 'Recorded 350 baht from PromptPay automatically (simulated)'), created_at: iso(nowMs() - 4 * HOUR) },
        { id: 6, kind: 'match', text: B('จับคู่รายได้แอปเรียกรถกับเงินเข้าบัญชีแล้ว', 'Matched the ride-hailing payout to a bank credit'), created_at: iso(nowMs() - 5 * HOUR) },
        { id: 5, kind: 'flag', text: B('พบข้อสังเกตในไฟล์ courier_2026-09 จึงยังไม่นับรวม', 'Possible issue in courier_2026-09, so it is not counted'), created_at: iso(nowMs() - 6 * HOUR) },
        { id: 4, kind: 'share_view', text: B('สหกรณ์ตัวอย่างเปิดดู Passport', 'The sample co-operative opened the Passport'), created_at: iso(nowMs() - DAY) },
        { id: 3, kind: 'brief', text: B('ส่งสรุปตอนเช้า', 'Sent the morning brief'), created_at: iso(nowMs() - DAY - 2 * HOUR) },
        { id: 2, kind: 'checkin', text: B('ถามยอดขายตอนเย็น', 'Asked the evening check-in'), created_at: iso(nowMs() - 2 * DAY) },
        { id: 1, kind: 'consent', text: B('คุณอนุญาตให้ผู้ช่วยจดรายได้ให้', 'You agreed to let the assistant keep your income record'), created_at: iso(nowMs() - 3 * DAY) },
      ];
  function log(kind, th, en) {
    activity.unshift({ id: activity.length + 1, kind: kind, text: B(th, en), created_at: iso() });
  }

  var worker = { display_name: 'Somchai K.', language: 'th', consented_at: iso(nowMs() - 3 * DAY), contact_consent_at: iso(nowMs() - 3 * DAY), paused_until: null, nudge_level: 'normal' };
  var LEVELS = ['less', 'normal', 'more'];

  var statements = EMPTY
    ? []
    : [
        { month: '2026-10', counted_thb: 17700, url: '/api/statement/2026-10.pdf' },
        { month: '2026-09', counted_thb: 20000, url: '/api/statement/2026-09.pdf' },
        { month: '2026-08', counted_thb: 16300, url: '/api/statement/2026-08.pdf' },
      ];

  // ---------- Router ----------

  function HttpError(status, message) {
    this.status = status;
    this.message = message;
  }

  function quiet() {
    var hour = Number(bkk().slice(11, 13));
    return hour >= 21 || hour < 7;
  }

  function route(method, path, query, body) {
    var m;
    if (path === '/api/chat/messages' && method === 'GET') {
      var after = Number(query.get('after') || 0);
      return { items: messages.filter(function (msg) { return msg.id > after; }), worker: { consented: true, language: 'th' } };
    }
    if (path === '/api/chat/send') {
      push('user', 'text', { text: body.text });
      push('bot', 'text', { text: B('ได้เลยครับ ผมจดไว้ให้แล้ว', 'Sure. I have noted that.') });
      return { ok: true };
    }
    if (path === '/api/chat/upload') {
      var name = body && body.get && body.get('file') ? body.get('file').name : 'file';
      var size = body && body.get && body.get('file') ? body.get('file').size : 0;
      var evId = addEvidence(name);
      push('user', 'file', { filename: name, mime: '', size: size, evidence_id: evId });
      push('bot', 'status', { text: B('กำลังอ่านไฟล์ ไม่ต้องเลือกประเภทครับ', 'Reading your file. No need to pick a type'), state: 'working' });
      setTimeout(function () {
        push('bot', 'status', { text: B('อ่านจากข้อมูลตัวอย่าง (จำลอง) พบ 1 รายการ', 'Read from sample data (simulated). Found 1 line'), state: 'done' });
      }, 2500);
      return { _status: 202, evidence_id: evId, status: 'processing' };
    }
    if (path === '/api/chat/action') {
      if (body.action === 'nudge_less' || body.action === 'nudge_more') {
        var at = LEVELS.indexOf(worker.nudge_level) + (body.action === 'nudge_more' ? 1 : -1);
        worker.nudge_level = LEVELS[Math.max(0, Math.min(2, at))];
      } else {
        botReply(String(body.action || ''));
      }
      return { ok: true };
    }
    if ((m = /^\/api\/actions\/([^/]+)\/decide$/.exec(path))) {
      var status = body.decision === 'yes' ? 'approved' : 'declined';
      messages.forEach(function (msg) {
        if (msg.kind === 'approval' && msg.payload.action_id === decodeURIComponent(m[1])) msg.payload.status = status;
      });
      push('bot', 'status', status === 'approved'
        ? { text: B('สร้างลิงก์แชร์แล้ว ใช้ได้ 30 วัน', 'Share link created. Valid for 30 days'), state: 'done' }
        : { text: B('ยังไม่ส่งครับ', 'Nothing was shared'), state: 'done' });
      return { status: status };
    }

    if (path === '/api/dev/clock') return { now: iso(), now_bkk: bkk(), quiet_hours: quiet() };
    if (path === '/api/dev/advance-time') {
      offsetMs += Number(body.days || 0) * DAY + Number(body.hours || 0) * HOUR;
      return { now: iso(), now_bkk: bkk() };
    }
    if (path === '/api/dev/simulate-payment') {
      var amount = Number(body.amount_thb) || [120, 180, 250, 350, 90][Math.floor(Math.random() * 5)];
      var lineId = 'ln_' + nextLine++;
      push('bot', 'payment', { amount_thb: amount, source: B('พร้อมเพย์', 'PromptPay'), time: bkkTime(), line_id: lineId, tier: 'payment_verified' });
      log('payment', 'จดรายได้ ' + amount + ' บาทจากพร้อมเพย์ให้อัตโนมัติ (จำลอง)', 'Recorded ' + amount + ' baht from PromptPay automatically (simulated)');
      return { line: { id: lineId, label: 'PromptPay payment', amount_thb: amount, earned_on: bkk().slice(0, 10), tier: 'payment_verified', counted: true, flags: [], source: { type: 'promptpay', name: 'PromptPay (simulated)' }, verification: {} } };
    }
    if (path === '/api/dev/run-job') {
      if (body.job === 'evening_checkin') push('bot', 'text', { text: B('วันนี้ขายเป็นอย่างไรบ้างครับ แตะตอบได้เลย', 'How was business today? One tap is enough.'), quick_replies: checkinReplies });
      else if (body.job === 'morning_brief') push('bot', 'text', { text: B('อรุณสวัสดิ์ครับ เมื่อวานจดรายได้ให้ 1,240 บาท ยืนยันแล้ว 82%', 'Good morning. Yesterday I recorded 1,240 baht, 82% of it verified.') });
      else if (body.job === 'weekly_brief') botReply('summary');
      else push('bot', 'text', { text: B('ยังไม่มีรายการเดินบัญชีเดือน พ.ย. ส่งมาเมื่อสะดวกนะครับ', 'There is no November bank statement yet. Send it when convenient.') });
      log('job', 'ส่งข้อความอัตโนมัติ (' + body.job + ')', 'Sent an automatic message (' + body.job + ')');
      return { ok: true, sent: 1 };
    }
    if (path === '/api/dev/seed') {
      if (!messages.length) seedChat();
      return { ok: true, lines: 8, evidence: 9 };
    }
    if (path === '/api/dev/reset') {
      messages.length = 0;
      return { ok: true };
    }
    if (path === '/api/me') return { worker: worker, llm_enabled: false, line_enabled: false, clock: { now_bkk: bkk() } };
    if (path === '/api/consent') return { consented_at: iso() };
    if (path === '/api/contact') {
      worker.contact_consent_at = body.consent ? worker.contact_consent_at || iso() : null;
      worker.paused_until = body.consent ? body.paused_until || null : null;
      log('contact', 'เปลี่ยนการตั้งค่าข้อความอัตโนมัติ', 'Changed the proactive message setting');
      return { contact_consent_at: worker.contact_consent_at, paused_until: worker.paused_until };
    }

    if (path === '/api/evidence' && method === 'GET') return listEvidence();
    if (path === '/api/evidence' && method === 'POST') {
      var f = body && body.get ? body.get('file') : null;
      return { _status: 202, evidence_id: addEvidence(f ? f.name : 'file'), status: 'processing' };
    }
    if (path === '/api/lines/self-declared') {
      return { id: 'ln_' + nextLine++, label: body.label, amount_thb: body.amount_thb, earned_on: body.month + '-28', tier: 'self_declared', counted: true, extraction_confidence: null, flags: [], source: { type: 'self_declared', name: 'Self-declared' }, verification: {} };
    }
    if (/^\/api\/lines\/[^/]+$/.test(path) && method === 'PATCH') return { ok: true };

    if (path === '/api/share' && method === 'GET') return { items: shares };
    if (path === '/api/share' && method === 'POST') {
      var token = 'mock' + Math.random().toString(36).slice(2, 12);
      var item = { id: 'sh_' + (shares.length + 1), token_hint: token.slice(-4), recipient_name: body.recipient_name, created_at: iso(), expires_at: iso(nowMs() + Number(body.expires_in_days) * DAY), revoked_at: null, status: 'active', access_log: [] };
      shares.unshift(item);
      return { token: token, url: window.location.origin + '/share/' + token, expires_at: item.expires_at, id: item.id };
    }
    if ((m = /^\/api\/share\/([^/]+)\/revoke$/.exec(path))) {
      var revokedAt = iso();
      shares.forEach(function (s) {
        if (s.id === decodeURIComponent(m[1])) {
          s.revoked_at = revokedAt;
          s.status = 'revoked';
        }
      });
      return { revoked_at: revokedAt };
    }
    if ((m = /^\/api\/share\/([^/]+)$/.exec(path))) {
      if (m[1] === 'missing') throw new HttpError(404, 'Share link not found');
      if (m[1] === 'expired' || m[1] === 'revoked') throw new HttpError(410, 'Share link expired or revoked');
      return getPassport().then(function (passport) {
        passport.lines.forEach(function (line) {
          if (line.source) delete line.source.file_url;
        });
        passport.share = { recipient_name: TT_pick(B('สหกรณ์ตัวอย่าง (จำลอง)', 'Sample co-operative (simulated)')), expires_at: iso(nowMs() + 28 * DAY) };
        return passport;
      });
    }

    if (path === '/api/passport') return getPassport();
    if ((m = /^\/api\/verify\/([^/]+)$/.exec(path))) {
      return getPassport().then(function (passport) {
        return {
          passport_id: decodeURIComponent(m[1]),
          valid: !tampered,
          checks: { hash_matches: !tampered, signature_valid: !tampered },
          sha256_signed: HASH,
          sha256_recomputed: tampered ? HASH_TAMPERED : HASH,
          signed_at: INTEGRITY.signed_at,
          key_id: INTEGRITY.key_id,
          public_key: INTEGRITY.public_key,
          tampered_demo: tampered,
          payload: query.get('token') ? passport : null,
          payload_included: !!query.get('token'),
        };
      });
    }
    if (/^\/api\/dev\/tamper\/[^/]+$/.test(path)) {
      tampered = true;
      return { ok: true, field: 'summary.avg_monthly_income_thb', old: 18000, new: 28000 };
    }
    if (/^\/api\/dev\/tamper\/[^/]+\/restore$/.test(path)) {
      tampered = false;
      return { ok: true };
    }

    if (/^\/api\/lender\/[^/]+\/products$/.test(path)) return PRODUCTS;
    if (path === '/api/apr/default') {
      var d = apr(APR_DEFAULT);
      d.inputs = APR_DEFAULT;
      return d;
    }
    if (path === '/api/apr') return apr(body);

    if (path === '/api/statements') return { items: statements };
    if (path === '/api/nudges') return { items: nudges };
    if ((m = /^\/api\/nudges\/([^/]+)\/(act|dismiss)$/.exec(path))) {
      var next = m[2] === 'act' ? 'acted' : 'dismissed';
      nudges.forEach(function (n) {
        if (n.id === decodeURIComponent(m[1])) n.status = next;
      });
      return { status: next };
    }
    if (path === '/api/activity') return { items: activity };

    return undefined; // not mocked: use the real server
  }

  function respond(status, data) {
    return new Response(JSON.stringify(data), { status: status, headers: { 'Content-Type': 'application/json' } });
  }

  window.fetch = function (input, init) {
    var url = new URL(typeof input === 'string' ? input : input.url, window.location.origin);
    if (url.origin !== window.location.origin || url.pathname.indexOf('/api/') !== 0) return realFetch(input, init);
    var method = ((init && init.method) || 'GET').toUpperCase();
    var body = init && init.body;
    if (typeof body === 'string') {
      try {
        body = JSON.parse(body);
      } catch (err) {
        body = {};
      }
    }
    if (body === undefined || body === null) body = {};

    return new Promise(function (resolve) {
      // A short delay so loading states can be seen.
      setTimeout(function () {
        var result;
        try {
          result = route(method, url.pathname, url.searchParams, body);
        } catch (err) {
          if (err instanceof HttpError) return resolve(respond(err.status, { error: err.message }));
          console.error('mock route failed', err);
          return resolve(respond(500, { error: 'Mock layer error' }));
        }
        if (result === undefined) return resolve(realFetch(input, init));
        Promise.resolve(result).then(
          function (data) {
            var status = (data && data._status) || 200;
            if (data && data._status) delete data._status;
            resolve(respond(status, data));
          },
          function (err) {
            console.error('mock data failed', err);
            resolve(respond(500, { error: 'Mock layer error' }));
          }
        );
      }, 180);
    });
  };

  console.info('TangTua mock layer is ON (sample data, simulated).');
})();
