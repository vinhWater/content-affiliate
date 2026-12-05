// ===================================================================
// Nhánh B · Code node "Kiểm chữ ký và khử trùng lặp"
// ===================================================================
// Nhận chữ ký kỳ vọng từ node Crypto (trường "expected_hex"), so với header
// X-Module1-Signature, rồi quyết định nhánh đi tiếp (trường "route"):
//
//   reject     -> 401  không ký / ký sai / gói tin quá cũ
//   error      -> 500  cấu hình n8n sai (chưa bật Raw Body)
//   duplicate  -> 200  sự kiện đã xử lý rồi (Module 1 gửi lại)
//   forward    -> brief.approved: lấy brief rồi đẩy sang Module 2
//   notify     -> các sự kiện còn lại: soạn thông báo
//
// VÌ SAO TRẢ 401 CHỨ KHÔNG TRẢ 200 CHO GÓI TIN SAI: Module 1 không thử lại
// 4xx (B3.3), nên 401 dừng ngay việc gửi lại vô ích, VÀ lượt gửi đó hiện là
// THẤT BẠI trong nhật ký webhook của Module 1. Trả 200 thì nhật ký báo "đã
// giao" cho một gói tin bị vứt — đúng kiểu lỗi im lặng mà B3.3 đã chống.

const item = $input.first().json;

// So sánh không rò thời gian. Không dùng crypto.timingSafeEqual được vì Code
// node của n8n 2.x mặc định không cho require module có sẵn (xem
// ghep_chuoi_ky.js), nên tự viết: luôn chạy hết độ dài dài hơn, không dừng ở
// ký tự khác đầu tiên.
function safeEqual(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string') return false;
  let diff = a.length ^ b.length;
  const n = Math.max(a.length, b.length);
  for (let i = 0; i < n; i++) {
    diff |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  }
  return diff === 0;
}

const out = (route, extra) => [{ json: Object.assign({
  route,
  source: 'webhook',
  event: item.event,
  event_id: item.event_id,
  module1_base_url: item.module1_base_url,
  module2_url: item.module2_url,
}, extra || {}) }];

if (item.precheck === 'misconfigured') {
  return out('error', { status_code: 500, reason: item.reason });
}
if (item.precheck !== 'ok') {
  return out('reject', { status_code: 400, reason: item.reason || 'gói tin không đọc được' });
}
if (!item.signature) {
  return out('reject', { status_code: 401, reason: 'thiếu header X-Module1-Signature — Module 1 chưa đặt WEBHOOK_SECRET?' });
}
const expected = 'sha256=' + String(item.expected_hex || '');
if (!safeEqual(expected, item.signature)) {
  return out('reject', { status_code: 401, reason: 'chữ ký không khớp' });
}
// Kiểm tuổi SAU khi kiểm chữ ký: gói tin giả không đáng được báo là "quá cũ".
if (!item.fresh) {
  return out('reject', { status_code: 401, reason: `gói tin quá cũ (${item.age_s} giây) — có thể là phát lại` });
}

const payload = item.payload || {};
// Header và thân phải nói cùng một sự kiện. Chữ ký phủ thân nhưng KHÔNG phủ
// header, nên kẻ chặn được gói tin có thể đổi header X-Module1-Event. Vì vậy
// luôn định tuyến theo payload.event (đã được ký), và từ chối nếu hai bên lệch.
if (payload.event !== item.event || payload.event_id !== item.event_id) {
  return out('reject', { status_code: 401, reason: 'header không khớp nội dung đã ký' });
}

const store = $getWorkflowStaticData('global');
store.seen_events = store.seen_events || {};
store.forwarded = store.forwarded || {};

if (store.seen_events[payload.event_id]) {
  return out('duplicate', { status_code: 200, reason: 'sự kiện đã xử lý' });
}

const brief = payload.brief || {};
const ctx = {
  request_id: payload.request_id,
  brief_id: brief.brief_id || null,
  topic: brief.topic || null,
  g2_coverage_pct: brief.g2_coverage_pct,
  review: payload.review || null,
  error: payload.error || null,
};

if (payload.event === 'brief.approved') {
  if (ctx.brief_id && store.forwarded[ctx.brief_id]) {
    // Nhánh quét bù (C) đã chuyển brief này rồi
    return out('duplicate', Object.assign(ctx, { status_code: 200, reason: 'brief đã được chuyển sang Module 2' }));
  }
  return out('forward', ctx);
}
return out('notify', ctx);
