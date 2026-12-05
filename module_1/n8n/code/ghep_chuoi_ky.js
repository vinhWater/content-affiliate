// ===================================================================
// Nhánh B · Code node "Ghép chuỗi cần ký"
// ===================================================================
// Module 1 ký HMAC-SHA256 trên `<X-Module1-Timestamp>.<raw body>` (B3.3).
// Node này dựng đúng chuỗi đó để node Crypto phía sau tính HMAC.
//
// VÌ SAO PHẢI DÙNG RAW BODY: n8n đã parse JSON sẵn trong $json.body, nhưng
// serialise lại object đó KHÔNG cho ra đúng những byte Module 1 đã ký (thứ tự
// khoá, khoảng trắng, cách thoát ký tự Unicode đều có thể khác). Webhook node
// phải bật "Raw Body" để bản gốc nằm ở binary property "data".
//
// VÌ SAO TÁCH HMAC SANG NODE CRYPTO thay vì require('crypto') ở đây: n8n 2.x
// chặn $env trong Code node và chặn module có sẵn của Node.js nếu không đặt
// NODE_FUNCTION_ALLOW_BUILTIN. Muốn có secret trong Code node thì phải mở
// N8N_BLOCK_ENV_ACCESS_IN_NODE=false — tức là lộ MỌI biến môi trường của n8n
// cho mọi biểu thức. Node Crypto đọc secret từ một credential, nên secret
// không nằm trong workflow JSON, không nằm trong biến môi trường, và không
// phải nới lỏng gì.

const MAX_AGE_S = 300;   // khớp DEFAULT_MAX_AGE_S của module_1/services/webhook.py

const item = $input.first();
const cfg = $('Cấu hình B').first().json;
const headers = item.json.headers || {};

// n8n đưa tên header về chữ thường
const header = (name) => {
  const v = headers[name.toLowerCase()];
  return Array.isArray(v) ? String(v[0]) : (v === undefined ? '' : String(v));
};

const base = {
  module1_base_url: String(cfg.module1_base_url || '').replace(/\/+$/, ''),
  module2_url: String(cfg.module2_url || ''),
  event: header('x-module1-event'),
  event_id: header('x-module1-event-id'),
  timestamp: header('x-module1-timestamp'),
  signature: header('x-module1-signature'),
  attempt: header('x-module1-delivery-attempt'),
};

let raw = null;
if (item.binary && item.binary.data) {
  const buf = await this.helpers.getBinaryDataBuffer(0, 'data');
  raw = buf.toString('utf8');
}

if (raw === null) {
  // Cấu hình sai, không phải gói tin sai: trả 500 để Module 1 ghi là thất bại
  // và người vận hành thấy ngay trong GET /v1/webhooks/deliveries.
  return [{ json: Object.assign(base, {
    precheck: 'misconfigured',
    message: '',
    reason: 'Webhook node chưa bật "Raw Body" nên không xác minh được chữ ký',
  }) }];
}

let payload = null;
try {
  payload = JSON.parse(raw);
} catch (e) {
  return [{ json: Object.assign(base, { precheck: 'bad_json', message: '', reason: 'thân request không phải JSON' }) }];
}

const ts = Number(base.timestamp);
const ageS = Number.isFinite(ts) ? Math.abs(Date.now() / 1000 - ts) : Infinity;

return [{ json: Object.assign(base, {
  precheck: 'ok',
  // Chuỗi node Crypto sẽ ký. Ghép trên chuỗi đã giải mã UTF-8: body là JSON
  // UTF-8 hợp lệ nên giải mã rồi mã hoá lại cho đúng từng byte cũ.
  message: `${base.timestamp}.${raw}`,
  age_s: Math.round(ageS),
  fresh: ageS <= MAX_AGE_S,
  payload,
}) }];
