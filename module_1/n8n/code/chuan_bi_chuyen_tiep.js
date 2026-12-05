// ===================================================================
// Dùng chung B + C · Code node "Chuẩn bị chuyển tiếp"
// ===================================================================
// Điểm hội tụ của nhánh B (webhook brief.approved) và nhánh C (quét bù). Các
// node phía sau tham chiếu $('Chuẩn bị chuyển tiếp').item để lấy lại ngữ cảnh
// sau mỗi lệnh HTTP, vì HTTP Request thay toàn bộ $json bằng phản hồi.
//
// Kiểm cấu hình ở đây, một lần, trước khi gọi mạng: thiếu module2_url thì
// báo đúng tên trường cần điền, không để HTTP Request báo "Invalid URL".

return $input.all().map(({ json }) => {
  if (!json.module2_url || !/^https?:\/\//i.test(json.module2_url)) {
    throw new Error('Chưa điền module2_url trong node "Cấu hình B"/"Cấu hình C" — không biết gửi brief đi đâu');
  }
  if (!json.module1_base_url) {
    throw new Error('Chưa điền module1_base_url trong node cấu hình');
  }
  if (!json.request_id) {
    throw new Error('Sự kiện không có request_id');
  }
  return { json };
});
