// ===================================================================
// Dùng chung B + C · Code node "Đóng gói cho Module 2"
// ===================================================================
// Chạy cho TỪNG item (mode runOnceForEachItem). Nhận phản hồi của
// GET /v1/research/{id}/brief và dựng gói tin gửi sang Module 2.
//
// Nguồn đường dẫn: lấy module1_base_url từ cấu hình, KHÔNG lấy links.brief
// trong payload webhook. links.* dựng từ PUBLIC_BASE_URL của Module 1, thường
// là http://localhost:8000 — đúng với trình duyệt của người dùng, nhưng sai
// khi n8n chạy trong Docker hoặc trên máy khác.

const res = $json;
const ctx = $('Chuẩn bị chuyển tiếp').item.json;

if (res.error) {
  const msg = typeof res.error === 'string' ? res.error : (res.error.message || JSON.stringify(res.error));
  // Ném lỗi: với nhánh webhook, n8n trả 500 nên Module 1 THỬ LẠI (đúng ý);
  // với nhánh quét bù, brief chưa được đánh dấu nên lần quét sau thử lại.
  throw new Error(`Không lấy được brief ${ctx.request_id} từ Module 1: ${msg}`);
}
const code = Number(res.statusCode) || 0;
if (code !== 200) {
  throw new Error(`Lấy brief ${ctx.request_id} nhận HTTP ${code}`);
}

const brief = res.body || {};
const review = ctx.review || {};

// Kiểm lại ngay trước khi đẩy đi. Giữa lúc duyệt và lúc chuyển, người duyệt
// có thể đã đổi ý; và brief không đạt kiểm chứng thì không được tới Module 2
// dù vì lý do gì (cam kết G2).
const validation = (brief.metadata || {}).validation || {};
if (validation.passed === false) {
  throw new Error(`Brief ${brief.brief_id} không đạt kiểm chứng (G2 ${validation.coverage_after_pct}%), không chuyển`);
}
if (ctx.brief_id && brief.brief_id && ctx.brief_id !== brief.brief_id) {
  throw new Error(`brief_id lệch: sự kiện nói ${ctx.brief_id}, Module 1 trả ${brief.brief_id}`);
}

return { json: Object.assign({}, ctx, {
  brief_id: brief.brief_id,
  module2_body: {
    event: 'brief.ready',
    source: 'module_1',
    delivered_via: ctx.source,          // 'webhook' hoặc 'quet_bu' — để Module 2 đo được tỉ lệ mất webhook
    request_id: ctx.request_id,
    brief_id: brief.brief_id,
    review: {
      review_status: review.review_status || 'approved',
      reviewed_by: review.reviewed_by || null,
      reviewed_at: review.reviewed_at || null,
      review_comment: review.review_comment || null,
    },
    brief,
  },
}) };
