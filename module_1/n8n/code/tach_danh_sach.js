// ===================================================================
// Nhánh C · Code node "Tách danh sách brief"
// ===================================================================
// HTTP Request trả phản hồi đầy đủ {statusCode, body} — body là MẢNG brief.
// Tách mảng thành từng item. Lỗi thì ném ra để lượt quét hiện là THẤT BẠI
// trong danh sách Executions của n8n; im lặng trả rỗng thì không ai biết
// lưới an toàn đã thủng.

const res = $input.first().json;

if (res.error) {
  const msg = typeof res.error === 'string' ? res.error : (res.error.message || JSON.stringify(res.error));
  throw new Error(`Quét bù: không gọi được Module 1: ${msg}`);
}
const code = Number(res.statusCode) || 0;
if (code !== 200) {
  throw new Error(`Quét bù: GET /v1/briefs trả HTTP ${code}` +
                  (code === 401 ? ' — Module 1 bật API_KEY, xem README mục xác thực' : ''));
}
if (!Array.isArray(res.body)) {
  throw new Error('Quét bù: GET /v1/briefs không trả về mảng');
}
return res.body.map(b => ({ json: b }));
