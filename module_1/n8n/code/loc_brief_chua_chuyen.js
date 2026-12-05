// ===================================================================
// Nhánh C · Code node "Lọc brief chưa chuyển"
// ===================================================================
// LƯỚI AN TOÀN cho webhook. B3.3 ghi rõ giới hạn: Module 1 KHÔNG có hàng đợi
// bền, nên nếu Module 1 tắt giữa lúc đang thử gửi lại, hoặc n8n tắt đúng lúc
// sự kiện tới, thì sự kiện brief.approved đó mất — và Module 2 không bao giờ
// nhận được một brief đã duyệt.
//
// Nhánh này định kỳ hỏi GET /v1/briefs?review_status=approved và chuyển những
// brief CHƯA chuyển. Nó thay cho bước "poll" trong kế hoạch ban đầu: không
// poll trạng thái từng yêu cầu (webhook đã lo), chỉ quét bù đúng một thứ có
// hậu quả nếu mất.
//
// Khử trùng lặp với nhánh B qua cùng một kho static data: forwarded[brief_id].

const cfg = $('Cấu hình C').first().json;
const items = $input.all().map(i => i.json).filter(b => b && b.brief_id);

const store = $getWorkflowStaticData('global');
store.forwarded = store.forwarded || {};

// Lần chạy ĐẦU TIÊN sau khi kích hoạt: chỉ nhận brief duyệt trong N giờ gần
// đây. Không có mốc này thì kích hoạt flow trên một Module 1 đã chạy lâu sẽ
// đổ toàn bộ brief cũ sang Module 2 một lượt.
const lookbackH = Number(cfg.quet_bu_lui_gio);
if (!store.scan_since) {
  const hours = Number.isFinite(lookbackH) && lookbackH >= 0 ? lookbackH : 24;
  store.scan_since = Date.now() - hours * 3600 * 1000;
}

const maxPerRun = Number(cfg.quet_bu_toi_da_moi_lan) || 10;
const since = store.scan_since;

const pending = items.filter(b => {
  if (store.forwarded[b.brief_id]) return false;
  const t = Date.parse(b.reviewed_at || '');
  return Number.isFinite(t) ? t >= since : false;
});

// Cũ trước: brief duyệt sớm nhất được chuyển trước
pending.sort((a, b) => Date.parse(a.reviewed_at) - Date.parse(b.reviewed_at));

return pending.slice(0, maxPerRun).map(b => ({
  json: {
    source: 'quet_bu',
    event: 'brief.approved',
    event_id: null,
    request_id: b.request_id,
    brief_id: b.brief_id,
    topic: b.topic,
    review: { review_status: b.review_status, reviewed_by: b.reviewed_by, reviewed_at: b.reviewed_at },
    module1_base_url: String(cfg.module1_base_url || '').replace(/\/+$/, ''),
    module2_url: String(cfg.module2_url || ''),
  },
}));
