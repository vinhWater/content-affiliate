// ===================================================================
// Nhánh A · Code node "Dựng research_request"
// ===================================================================
// Nhận yêu cầu từ bên ngoài (form, Chrome extension, Module 2...) và dựng
// thành research_request.v1 để gửi POST /v1/research.
//
// Nhận HAI dạng thân request:
//   1. research_request.v1 đầy đủ (có "inputs")      -> chuyển nguyên
//   2. dạng gọn {keyword, url, urls, text, request_id} -> tự dựng "inputs"
//
// Dạng gọn tồn tại vì người dùng n8n hay nối form hoặc Google Sheet vào đây,
// và bắt họ tự viết mảng inputs lồng nhau là cách chắc chắn để nhận 422.
//
// File này được build_flow.py nhúng vào research_flow.json. SỬA Ở ĐÂY, rồi
// chạy lại build_flow.py — đừng sửa trong n8n rồi quên xuất lại.

const item = $input.first().json;
const cfg = $('Cấu hình A').first().json;
const body = (item && typeof item.body === 'object' && item.body) ? item.body : {};

function fail(message) {
  // Phải đặt trong "reply": node Respond trả nguyên $json.reply. Bản đầu chỉ
  // đặt "message" ở cấp ngoài nên người gọi nhận 400 với reason = null —
  // biết là sai mà không biết sai chỗ nào. Phép thử end-to-end bắt được.
  return [{ json: {
    route: 'invalid',
    status_code: 400,
    reply: { ok: false, message },
  } }];
}

function slug() {
  // request_id phải duy nhất: Module 1 trả 409 khi trùng (B3.1).
  const t = new Date().toISOString().replace(/[-:TZ.]/g, '').slice(0, 14);
  const r = Math.random().toString(36).slice(2, 8);
  return `rq_n8n_${t}_${r}`;
}

let request;
if (Array.isArray(body.inputs)) {
  request = Object.assign({}, body);
} else {
  const inputs = [];
  if (typeof body.keyword === 'string' && body.keyword.trim()) {
    inputs.push({ type: 'keyword', value: body.keyword.trim() });
  }
  const urls = [];
  if (typeof body.url === 'string') urls.push(body.url);
  if (Array.isArray(body.urls)) urls.push(...body.urls.filter(u => typeof u === 'string'));
  for (const u of urls) {
    const v = u.trim();
    if (!v) continue;
    // Chặn sớm URL sai giao thức. Module 1 cũng chặn, nhưng chặn ở đây thì
    // người gửi nhận 400 kèm lý do ngay, không phải chờ một phiên rỗng.
    if (!/^https?:\/\//i.test(v)) return fail(`URL phải bắt đầu bằng http:// hoặc https://: ${v}`);
    inputs.push({ type: 'url', url: v, role: 'product_page' });
  }
  if (typeof body.text === 'string' && body.text.trim()) {
    inputs.push({ type: 'text', content: body.text.trim(), role: body.text_role || 'user_experience' });
  }
  request = { inputs };
  for (const k of ['goal', 'lang', 'budget', 'allow_web_research']) {
    if (body[k] !== undefined) request[k] = body[k];
  }
}

if (!Array.isArray(request.inputs) || request.inputs.length === 0) {
  return fail('Cần ít nhất một đầu vào: keyword, url/urls, text, hoặc mảng inputs');
}
if (request.inputs.length > 50) {
  return fail(`Quá nhiều đầu vào (${request.inputs.length}); tối đa 50`);
}

request.request_id = (typeof body.request_id === 'string' && body.request_id.trim())
  ? body.request_id.trim()
  : slug();

// Ngân sách mặc định THẤP. Flow này nhận request từ bên ngoài, nên ai gọi
// được webhook là tiêu được tiền LLM. Mặc định của research_request.v1 là
// $0,5/brief; ở đây hạ xuống theo cấu hình (mặc định $0,05).
if (!request.budget) {
  request.budget = {
    max_sources: Number(cfg.ngan_sach_nguon_mac_dinh) || 8,
    max_llm_cost_usd: Number(cfg.ngan_sach_usd_mac_dinh) || 0.05,
  };
}

return [{
  json: {
    route: 'ok',
    request,
    module1_base_url: String(cfg.module1_base_url || '').replace(/\/+$/, ''),
  },
}];
