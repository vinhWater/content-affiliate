// ===================================================================
// Dùng chung B + C · Code node "Ghi đã chuyển"
// ===================================================================
// Chạy cho TỪNG item. Chỉ đánh dấu "đã chuyển" SAU KHI Module 2 trả 2xx.
// Đánh dấu trước rồi mới gửi thì một lần Module 2 sập sẽ làm brief đó bị coi
// là đã giao — và cả webhook gửi lại lẫn lượt quét bù đều bỏ qua nó mãi mãi.

const res = $json;
const ctx = $('Đóng gói cho Module 2').item.json;

if (res.error) {
  const msg = typeof res.error === 'string' ? res.error : (res.error.message || JSON.stringify(res.error));
  throw new Error(`Module 2 không nhận brief ${ctx.brief_id}: ${msg}`);
}
const code = Number(res.statusCode) || 0;
if (code < 200 || code >= 300) {
  throw new Error(`Module 2 trả HTTP ${code} cho brief ${ctx.brief_id}`);
}

const store = $getWorkflowStaticData('global');
store.forwarded = store.forwarded || {};
store.seen_events = store.seen_events || {};
store.forwarded[ctx.brief_id] = Date.now();
if (ctx.event_id) store.seen_events[ctx.event_id] = Date.now();

for (const key of ['forwarded', 'seen_events']) {
  const ids = Object.keys(store[key]);
  if (ids.length > 2000) {
    ids.sort((a, b) => store[key][a] - store[key][b])
       .slice(0, ids.length - 2000)
       .forEach(k => { delete store[key][k]; });
  }
}

return { json: {
  source: ctx.source,
  status_code: 200,
  reply: {
    ok: true,
    event: ctx.event,
    event_id: ctx.event_id,
    action: 'forwarded_to_module_2',
    brief_id: ctx.brief_id,
    module2_status: code,
  },
} };
