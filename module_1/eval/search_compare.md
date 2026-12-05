# So sánh nhà cung cấp tìm kiếm cho SERP Analyst (Module 1)

Đo ngày 22/11/2026 · 4 từ khoá affiliate · đọc dàn ý 3 bài đầu mỗi từ khoá · không gọi LLM nên không tốn token.

Từ khoá dùng để đo:

1. điện thoại pin trâu dưới 25 triệu
2. ghế công thái học dưới 5 triệu
3. robot hút bụi loại nào tốt
4. tai nghe chống ồn tầm giá 3 triệu

| Chỉ số | duckduckgo | tavily |
|---|---|---|
| Kết quả trung bình mỗi truy vấn | 8.0 | 6.0 |
| Truy vấn không ra kết quả | 0/4 | 0/4 |
| Domain khác nhau (tổng) | 25 | 19 |
| Domain Việt Nam khác nhau | 19 | 16 |
| Bài thử đọc dàn ý | 12 | 12 |
| Bài đọc được dàn ý | 12 (100.0%) | 11 (91.7%) |
| Heading trung bình mỗi bài đọc được | 23.9 | 20.2 |
| Bị robots.txt chặn | 0 | 0 |
| Thời gian trung bình mỗi truy vấn | 0.82s | 0.58s |

## Domain Việt Nam tìm được

- **duckduckgo**: 24hstore.vn, cellphones.com.vn, chiaki.vn, dergo.vn, dienmayphannguyen.vn, dienthoaivui.com.vn, finhay.com.vn, flexhouse.vn, fptshop.com.vn, govi.vn, hoaphatnoithat.net.vn, hungmobile.vn, memoryzone.com.vn, mychair.vn, o-tech.com.vn, thinkpro.vn, upgen.vn, viettelstore.vn, xtmobile.vn
- **tavily**: cellphones.com.vn, dergo.vn, dienthoaivui.com.vn, flexhouse.vn, hungmobile.vn, mychair.vn, noithathoaphat.info.vn, senbot.vn, thanhnienviet.vn, thegioigear.vn, tinhte.vn, vietnamrobotics.com.vn, viettelstore.vn, vnexpress.net, voz.vn, xtmobile.vn

## Độ bền khi gọi nhiều truy vấn liên tiếp

Đây là phép đo quyết định. Một brief cần 4–8 truy vấn (SERP Analyst cộng vòng lặp Gap-filling), và B4.1 phải sinh 20 brief liên tiếp.

| Nhà cung cấp | Truy vấn thành công | Tổng kết quả | Bắt đầu trả rỗng từ truy vấn thứ | Thời gian |
|---|---|---|---|---|
| duckduckgo | 3/6 (50.0%) | 16 | 4 | 8.0s |
| tavily | 6/6 (100.0%) | 27 | không trả rỗng | 13.6s |

## Cách đọc bảng này

Chỉ số quan trọng nhất **không phải** số kết quả trả về, mà là **độ bền khi gọi liên tiếp**. Nhà cung cấp nào trả rỗng giữa phiên sẽ làm vòng lặp Gap-filling (B1.4) dừng sớm với `no_new_source_found`, và brief mất hẳn phần phân tích đối thủ — dù những truy vấn đầu tiên vẫn chạy tốt.

Chỉ số quan trọng thứ hai là **số bài đọc được dàn ý**, không phải số kết quả. SERP Analyst cần tiêu đề H2/H3 của bài đối thủ để tìm khoảng trống nội dung; một kết quả không đọc được dàn ý thì không dùng được, dù API có trả về nó.

Lưu ý khi đọc số của DuckDuckGo: nó dùng trang HTML không chính thức (`html.duckduckgo.com/html/`), không phải API có hợp đồng. Kết quả vì thế phụ thuộc vào markup trang và vào việc IP của mình có đang bị giới hạn nhịp hay không, nên hai lần đo cách nhau vài phút có thể cho số rất khác nhau.
