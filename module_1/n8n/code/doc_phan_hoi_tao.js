// ===================================================================
// Nhánh A · Code node "Đọc phản hồi Module 1"
// ===================================================================
// HTTP Request đặt fullResponse + neverError + onError=continueRegularOutput,
// nên node này nhận MỌI kết quả — kể cả 409, 422 và lỗi mạng — và tự quyết
// trả gì cho người gọi. Không làm vậy thì một 409 "request_id đã tồn tại" sẽ
// thành lỗi workflow và người gọi chỉ thấy 500 chung chung.

const res = $input.first().json;
const sent = $('Dựng research_request').first().json;
const rid = sent.request && sent.request.request_id;

if (res.error) {
  const msg = typeof res.error === 'string' ? res.error : (res.error.message || JSON.stringify(res.error));
  return [{ json: {
    status_code: 502,
    reply: { ok: false, request_id: rid, message: `Không gọi được Module 1: ${msg}` },
  } }];
}

const code = Number(res.statusCode) || 0;
const body = res.body || {};

if (code >= 200 && code < 300) {
  return [{ json: {
    status_code: 202,
    reply: {
      ok: true,
      request_id: body.request_id || rid,
      status: body.status,
      // Đường dẫn để người gọi tự theo dõi nếu muốn; không bắt buộc, vì kết
      // quả sẽ tới qua webhook ở nhánh B.
      check_status_url: sent.module1_base_url + (body.check_status_url || `/v1/research/${rid}`),
    },
  } }];
}

// Chuyển nguyên mã 4xx của Module 1 cho người gọi (409 trùng id, 422 sai
// schema...). Họ cần biết đó là lỗi của request, không phải lỗi hạ tầng.
let detail = body.detail;
if (Array.isArray(detail)) {
  detail = detail.map(e => (e.loc ? e.loc.join('.') + ': ' : '') + e.msg).join(' · ');
}
return [{ json: {
  status_code: (code >= 400 && code < 500) ? code : 502,
  reply: { ok: false, request_id: rid, module1_status: code, message: detail || `Module 1 trả ${code}` },
} }];
