// ===================================================================
// Nhánh B · Code node "Soạn thông báo"
// ===================================================================
// research.completed / research.failed / brief.rejected KHÔNG đẩy gì sang
// Module 2. Quy tắc của B3.2: brief chưa duyệt không bao giờ chảy sang bước
// viết. Ba sự kiện này chỉ cần báo cho NGƯỜI — người duyệt biết có brief mới,
// người tạo yêu cầu biết yêu cầu thất bại hoặc bị từ chối.
//
// Node "Gửi thông báo" phía sau là chỗ để thay bằng Slack / Telegram / Email.
// Flow không chọn sẵn kênh nào vì mỗi nhóm dùng một kênh khác nhau, và một
// node Slack chưa có credential sẽ làm hỏng cả flow ngay khi import.

const item = $input.first().json;

const text = {
  'research.completed':
    `Brief mới chờ duyệt: "${item.topic || item.request_id}" (G2 ${item.g2_coverage_pct ?? '?'}%). ` +
    `Duyệt tại ${item.module1_base_url}/dashboard`,
  'research.failed':
    `Yêu cầu ${item.request_id} thất bại: ${item.error || 'không rõ lý do'}`,
  'brief.rejected':
    `Brief "${item.topic || item.request_id}" bị từ chối bởi ` +
    `${(item.review && item.review.reviewed_by) || '?'}: ` +
    `${(item.review && item.review.review_comment) || '(không ghi lý do)'}`,
}[item.event] || `Sự kiện ${item.event} cho ${item.request_id}`;

// Đánh dấu đã xử lý NGAY ở đây: nhánh này không có bước nào có thể thất bại
// sau đó, nên không có nguy cơ đánh dấu rồi mới hỏng.
const store = $getWorkflowStaticData('global');
store.seen_events = store.seen_events || {};
store.seen_events[item.event_id] = Date.now();

// Giữ kho khử trùng lặp gọn: static data được lưu cùng workflow, để nó lớn
// mãi thì mỗi lần chạy lại chậm thêm.
const keys = Object.keys(store.seen_events);
if (keys.length > 2000) {
  keys.sort((a, b) => store.seen_events[a] - store.seen_events[b])
      .slice(0, keys.length - 2000)
      .forEach(k => { delete store.seen_events[k]; });
}

return [{ json: Object.assign({}, item, {
  notification: text,
  status_code: 200,
  reply: { ok: true, event: item.event, event_id: item.event_id, action: 'notified' },
}) }];
