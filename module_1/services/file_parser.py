"""
FileParser — đọc thật CSV / JSON / JSONL cho chế độ đầu vào D
==============================================================
Bước B2.3.

Trước bước này, chế độ D chỉ là một dòng gán cứng trong `normalizer.py`:

    elif input_type == "file":
        # Giả lập bóc tách từ file CSV/JSON
        normalized_items.append(InputItem(type="file", content=item.get("content")
                                          or item.get("filename"), role="user_file"))

Tức là nó lấy **tên file** làm nội dung và không hề mở file. Một trong 5 chế độ
đầu vào mà mục tiêu G1 đòi hỏi vì thế chưa tồn tại.

README mục 4.2 mô tả chế độ D: *"CSV/JSON (danh sách sản phẩm, review, dữ liệu
xuất từ công cụ khác — VD: Chrome extension) → Đọc theo schema nhập, gắn nguồn
`user_file`"*. Nghĩa là file người dùng đưa vào không có schema cố định — mỗi
công cụ xuất ra một kiểu cột khác nhau. Nên bộ đọc này **tự dò tên cột** thay vì
đòi đúng một định dạng.

Hai thứ nó rút ra từ file, vì đó là hai thứ đường dây phía sau dùng được:

* **Sản phẩm** — tên, giá, URL, hãng, bảo hành. URL rút ra được sẽ thành nguồn
  để Fact Collector cào, nên một file CSV 20 dòng mở ra 20 trang sản phẩm.
* **Nhận xét người mua** — văn bản đánh giá kèm điểm số. Đây là đầu vào trực
  tiếp cho Pain-point Analyst, và là loại dữ liệu khó tìm nhất khi cào web
  (Tiki/Shopee chặn bot, xem B1.1b).

KHÔNG dùng LLM. Dò cột bằng danh sách từ đồng nghĩa, nên chạy được khi không có
API key và không tốn tiền.

Tự kiểm tra:  python -m module_1.services.file_parser
"""

from __future__ import annotations

import csv
import io
import json
import os
import pathlib
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.llm import safe_print

# ============================================================
# Giới hạn an toàn
# ============================================================

# File người dùng đưa vào có thể rất lớn (bản xuất của Chrome extension).
# Đọc hết vào RAM rồi mới dò là cách đơn giản nhất, nên phải có trần.
MAX_FILE_BYTES = 5 * 1024 * 1024        # 5 MB
MAX_ROWS = 500                          # số dòng được xử lý
MAX_FIELD_CHARS = 20_000                # một ô quá dài thì cắt
MAX_REVIEW_CHARS = 2_000

# csv mặc định chỉ cho 131072 ký tự một trường; file xuất từ công cụ khác
# đôi khi nhồi cả bài đánh giá vào một ô nên phải nới ra, nhưng có trần.
csv.field_size_limit(MAX_FIELD_CHARS * 10)

FORMATS = ("csv", "json", "jsonl")


# ============================================================
# Dò tên cột
# ============================================================

def _key(text: str) -> str:
    """
    Chuẩn hoá tên cột để so khớp: bỏ dấu tiếng Việt, hạ chữ thường, bỏ ký tự lạ.

    Nhờ vậy "Tên sản phẩm", "ten_san_pham", "TEN SAN PHAM" và "tensanpham" đều
    về cùng một khoá.
    """
    stripped = unicodedata.normalize("NFD", str(text or ""))
    stripped = "".join(ch for ch in stripped if unicodedata.category(ch) != "Mn")
    stripped = stripped.replace("đ", "d").replace("Đ", "D")
    return re.sub(r"[^a-z0-9]", "", stripped.lower())


# Trường chuẩn -> các tên cột có thể gặp (cả tiếng Việt và tiếng Anh).
# Thứ tự trong mỗi danh sách là thứ tự ưu tiên khi một file có nhiều cột khớp.
COLUMN_ALIASES: Dict[str, Tuple[str, ...]] = {
    "name": ("tensanpham", "sanpham", "productname", "product", "name", "title",
             "tieude", "ten", "mathang"),
    "price": ("giaban", "gia", "price", "saleprice", "currentprice", "amount",
              "cost", "giatien"),
    "price_original": ("giagoc", "originalprice", "listprice", "oldprice", "giacu"),
    "url": ("url", "link", "producturl", "productlink", "affiliateurl", "href",
            "duongdan", "lienket"),
    "brand": ("hang", "thuonghieu", "brand", "manufacturer", "nhasanxuat"),
    "warranty": ("baohanh", "warranty", "thoihanbaohanh", "guarantee"),
    "review": ("nhanxet", "danhgia", "binhluan", "review", "reviewtext", "comment",
               "feedback", "noidung", "content", "body", "text", "nhanxetcuakhach"),
    # "sosao" cho cột "Số sao", "sodiem" cho "Số điểm" — hai tên rất hay gặp
    # trong bản xuất của công cụ Việt Nam
    "rating": ("diem", "sao", "rating", "star", "stars", "score", "sodiem", "sosao",
               "diemdanhgia", "sostar"),
    "product_ref": ("sanphamlienquan", "productid", "sku", "masanpham", "itemid"),
}

# Giá trị như "4.890.000đ" hay "4,890,000 VND"
_PRICE_LIKE = re.compile(r"\d{1,3}(?:[.,]\d{3}){1,4}\s*(?:₫|đ|vnd|vnđ)?", re.IGNORECASE)
_URL_LIKE = re.compile(r"^https?://", re.IGNORECASE)

# Chuỗi trông như đường dẫn file: có dấu phân cách thư mục, hoặc kết thúc bằng
# một đuôi mà bộ đọc này hỗ trợ. Dùng để phân biệt "gõ sai đường dẫn" với
# "dán nội dung trực tiếp".
_LOOKS_LIKE_PATH = re.compile(r"[\\/]|\.(csv|json|jsonl|txt|tsv|xlsx?)$", re.IGNORECASE)


def map_columns(columns: Iterable[str]) -> Dict[str, str]:
    """
    Dò xem cột nào của file ứng với trường chuẩn nào.

    Trả về `{trường_chuẩn: tên_cột_gốc}`. Cột không nhận ra thì bị bỏ, và được
    ghi vào `warnings` của `ParsedFile` để người dùng biết dữ liệu nào không
    được dùng — im lặng bỏ qua thì tệ hơn.
    """
    normalised = {_key(c): c for c in columns if str(c).strip()}
    mapped: Dict[str, str] = {}
    used: set = set()

    for field_name, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            original = normalised.get(alias)
            if original is not None and original not in used:
                mapped[field_name] = original
                used.add(original)
                break

    # Vòng hai: khớp theo kiểu "chứa" cho những tên cột dài dòng
    # ("ten_san_pham_day_du", "customer_review_text")
    for field_name, aliases in COLUMN_ALIASES.items():
        if field_name in mapped:
            continue
        for norm, original in normalised.items():
            if original in used:
                continue
            if any(alias in norm for alias in aliases if len(alias) >= 4):
                mapped[field_name] = original
                used.add(original)
                break

    return mapped


# ============================================================
# Kết quả
# ============================================================

@dataclass
class ParsedFile:
    """Kết quả đọc một file người dùng đưa vào."""

    source: str                              # đường dẫn, hoặc "(nội dung dán trực tiếp)"
    fmt: str = ""                            # csv | json | jsonl
    rows: int = 0
    columns: List[str] = field(default_factory=list)
    mapped: Dict[str, str] = field(default_factory=dict)
    products: List[Dict[str, str]] = field(default_factory=list)
    reviews: List[Dict[str, str]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error

    @property
    def urls(self) -> List[str]:
        """URL sản phẩm rút được — sẽ thành nguồn cho Fact Collector cào."""
        seen, out = set(), []
        for product in self.products:
            url = product.get("url", "")
            if url and url not in seen:
                seen.add(url)
                out.append(url)
        return out

    def summary_text(self, max_chars: int = 6000) -> str:
        """
        Dựng khối text để đăng ký làm evidence `user_file`.

        Pain-point Analyst đọc `evidence.content`, nên dữ liệu file phải ở dạng
        text có nhãn rõ ràng mới dùng được.
        """
        lines: List[str] = [f"Dữ liệu từ file người dùng ({self.fmt}, {self.rows} dòng):"]

        if self.products:
            lines.append("")
            lines.append(f"SẢN PHẨM ({len(self.products)}):")
            for product in self.products[:40]:
                bits = [product.get("name", "(không tên)")]
                for key, label in (("price", "giá"), ("price_original", "giá gốc"),
                                   ("brand", "hãng"), ("warranty", "bảo hành")):
                    if product.get(key):
                        bits.append(f"{label} {product[key]}")
                lines.append("  - " + " · ".join(bits))

        if self.reviews:
            lines.append("")
            lines.append(f"NHẬN XÉT NGƯỜI MUA ({len(self.reviews)}):")
            for review in self.reviews[:60]:
                prefix = f"[{review['rating']}] " if review.get("rating") else ""
                ref = f" (về {review['product_ref']})" if review.get("product_ref") else ""
                lines.append(f"  - {prefix}{review['text']}{ref}")

        text = "\n".join(lines)
        return text[:max_chars]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "format": self.fmt,
            "rows": self.rows,
            "columns": self.columns,
            "mapped_columns": self.mapped,
            "products": len(self.products),
            "reviews": len(self.reviews),
            "urls": len(self.urls),
            "warnings": self.warnings,
            "error": self.error,
        }

    def __str__(self) -> str:
        if self.error:
            return f"ParsedFile({self.source}: LỖI {self.error})"
        return (f"ParsedFile({self.source}, {self.fmt}, {self.rows} dòng, "
                f"{len(self.products)} sản phẩm, {len(self.reviews)} nhận xét)")


# ============================================================
# FileParser
# ============================================================

class FileParser:
    """
    Đọc CSV / JSON / JSONL từ đường dẫn hoặc từ nội dung dán trực tiếp.

        parser = FileParser()
        parsed = parser.parse("shared/mock_data/products.csv")
        for url in parsed.urls:
            ...
    """

    def __init__(self, *, max_rows: int = MAX_ROWS, verbose: bool = True):
        self.max_rows = max_rows
        self.verbose = verbose

    # ------------------------------------------------------------

    def parse(self, source: str, fmt: Optional[str] = None) -> ParsedFile:
        """
        Đọc một file (hoặc một khối nội dung) và rút ra sản phẩm, nhận xét.

        `source` là đường dẫn nếu file tồn tại, ngược lại được coi là nội dung
        dán trực tiếp. Không bao giờ ném lỗi ra ngoài: lỗi được ghi vào
        `ParsedFile.error` để một file hỏng không làm sập cả phiên nghiên cứu.
        """
        text, label, detected_fmt, error = self._read(source)
        if error:
            return ParsedFile(source=label, error=error)

        fmt = (fmt or detected_fmt or self._sniff_format(text) or "csv").lower()
        if fmt not in FORMATS:
            return ParsedFile(source=label, error=f"định dạng không hỗ trợ: {fmt}")

        try:
            if fmt == "csv":
                records, columns = self._read_csv(text)
            elif fmt == "jsonl":
                records, columns = self._read_jsonl(text)
            else:
                records, columns = self._read_json(text)
        except Exception as exc:                 # noqa: BLE001
            return ParsedFile(source=label, fmt=fmt,
                              error=f"{type(exc).__name__}: {str(exc)[:160]}")

        parsed = ParsedFile(source=label, fmt=fmt, rows=len(records), columns=columns)

        if not records:
            parsed.warnings.append("file không có dòng dữ liệu nào")
            return parsed

        parsed.mapped = map_columns(columns)
        if not parsed.mapped:
            parsed.warnings.append(
                f"không nhận ra cột nào trong {columns[:8]} — dữ liệu không dùng được. "
                f"Đổi tên cột theo một trong các tên quen: tên sản phẩm / giá / url / "
                f"nhận xét"
            )
            return parsed

        unmapped = [c for c in columns if c not in parsed.mapped.values()]
        if unmapped:
            parsed.warnings.append(f"bỏ qua {len(unmapped)} cột không nhận ra: "
                                   f"{unmapped[:6]}")

        self._extract(records, parsed)
        self._log(str(parsed))
        return parsed

    # ------------------------------------------------------------
    # Đọc nguyên liệu
    # ------------------------------------------------------------

    def _read(self, source: str) -> Tuple[str, str, str, str]:
        """Trả `(text, nhãn_nguồn, định_dạng_suy_từ_đuôi_file, lỗi)`."""
        raw = (source or "").strip()
        if not raw:
            return "", "(rỗng)", "", "không có đường dẫn hay nội dung nào"

        # Chuỗi nhiều dòng hoặc quá dài thì chắc chắn là nội dung, không phải đường dẫn
        could_be_path = "\n" not in raw and len(raw) < 1000
        if could_be_path:
            try:
                path = pathlib.Path(raw)
                if path.exists():
                    if not path.is_file():
                        return "", raw, "", "đường dẫn không phải một file"
                    size = path.stat().st_size
                    if size > MAX_FILE_BYTES:
                        return "", raw, "", (f"file {size/1048576:.1f} MB vượt trần "
                                             f"{MAX_FILE_BYTES/1048576:.0f} MB")
                    suffix = path.suffix.lower().lstrip(".")
                    fmt = suffix if suffix in FORMATS else ""
                    return (path.read_text(encoding="utf-8", errors="replace"),
                            str(path), fmt, "")

                # Trông rõ ràng là đường dẫn mà không tồn tại thì PHẢI báo lỗi.
                # Để nó rơi xuống nhánh "nội dung dán trực tiếp" sẽ cho ra một
                # cảnh báo vô nghĩa kiểu "file không có dòng dữ liệu nào", trong
                # khi vấn đề thật là người dùng gõ sai đường dẫn.
                if _LOOKS_LIKE_PATH.search(raw):
                    return "", raw, "", "file không tồn tại"
            except OSError as exc:
                return "", raw, "", f"không đọc được file: {exc}"

        if len(raw.encode("utf-8", "ignore")) > MAX_FILE_BYTES:
            return "", "(nội dung dán trực tiếp)", "", "nội dung vượt trần kích thước"
        return raw, "(nội dung dán trực tiếp)", "", ""

    @staticmethod
    def _sniff_format(text: str) -> str:
        """Đoán định dạng từ nội dung khi đuôi file không nói gì."""
        head = text.lstrip()[:1]
        if head in ("[", "{"):
            # Nhiều object mỗi dòng -> JSONL
            lines = [l for l in text.strip().splitlines() if l.strip()]
            if len(lines) > 1 and all(l.strip().startswith("{") for l in lines[:5]):
                return "jsonl"
            return "json"
        return "csv"

    def _read_csv(self, text: str) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Đọc CSV, tự dò dấu phân cách (phẩy, chấm phẩy, tab)."""
        sample = text[:8192]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel        # mặc định dấu phẩy

        reader = csv.DictReader(io.StringIO(text), dialect=dialect)
        columns = [c for c in (reader.fieldnames or []) if c and c.strip()]
        records: List[Dict[str, Any]] = []
        for idx, row in enumerate(reader):
            if idx >= self.max_rows:
                break
            records.append({k: v for k, v in row.items() if k})
        return records, columns

    def _read_json(self, text: str) -> Tuple[List[Dict[str, Any]], List[str]]:
        """
        Đọc JSON ở nhiều hình dạng hay gặp:

        * danh sách object  — `[{...}, {...}]`
        * object bọc ngoài  — `{"products": [...]}` hoặc `{"data": [...]}`
        * một object đơn    — `{...}`
        """
        data = json.loads(text)
        records: List[Dict[str, Any]] = []

        if isinstance(data, list):
            records = [r for r in data if isinstance(r, dict)]
        elif isinstance(data, dict):
            # Lấy danh sách object dài nhất trong các khoá cấp 1
            best: List[Dict[str, Any]] = []
            for value in data.values():
                if isinstance(value, list):
                    candidate = [r for r in value if isinstance(r, dict)]
                    if len(candidate) > len(best):
                        best = candidate
            records = best or [data]

        records = records[: self.max_rows]
        columns: List[str] = []
        for record in records:
            for key in record:
                if key not in columns:
                    columns.append(key)
        return records, columns

    def _read_jsonl(self, text: str) -> Tuple[List[Dict[str, Any]], List[str]]:
        records: List[Dict[str, Any]] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if len(records) >= self.max_rows:
                break
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                records.append(record)
        columns: List[str] = []
        for record in records:
            for key in record:
                if key not in columns:
                    columns.append(key)
        return records, columns

    # ------------------------------------------------------------
    # Rút sản phẩm và nhận xét
    # ------------------------------------------------------------

    def _extract(self, records: List[Dict[str, Any]], parsed: ParsedFile) -> None:
        mapped = parsed.mapped
        seen_reviews: set = set()

        for record in records:
            def cell(field_name: str) -> str:
                column = mapped.get(field_name)
                if not column:
                    return ""
                value = record.get(column)
                if value is None:
                    return ""
                return str(value).strip()[:MAX_FIELD_CHARS]

            name = cell("name")
            url = cell("url")
            price = self._clean_price(cell("price"))

            # Một dòng là "sản phẩm" nếu có tên, hoặc có URL, hoặc có giá
            if name or url or price:
                product: Dict[str, str] = {}
                if name:
                    product["name"] = name[:200]
                if price:
                    product["price"] = price
                for key in ("price_original", "brand", "warranty"):
                    value = cell(key)
                    if value:
                        product[key] = (self._clean_price(value)
                                        if "price" in key else value[:120])
                if url and _URL_LIKE.match(url):
                    product["url"] = url[:500]
                elif url:
                    parsed.warnings.append(f"bỏ qua URL không hợp lệ: {url[:60]}")

                # Dòng chỉ có giá mà không có tên và không có URL thì vô dụng
                if product.get("name") or product.get("url"):
                    parsed.products.append(product)

            review_text = cell("review")
            if review_text and len(review_text) >= 10:
                fingerprint = re.sub(r"\s+", " ", review_text.lower())[:200]
                if fingerprint not in seen_reviews:
                    seen_reviews.add(fingerprint)
                    review: Dict[str, str] = {"text": review_text[:MAX_REVIEW_CHARS]}
                    rating = cell("rating")
                    if rating:
                        review["rating"] = rating[:20]
                    ref = name or cell("product_ref")
                    if ref:
                        review["product_ref"] = ref[:120]
                    parsed.reviews.append(review)

        if not parsed.products and not parsed.reviews:
            parsed.warnings.append(
                "đọc được dòng dữ liệu nhưng không rút được sản phẩm hay nhận xét nào"
            )

    @staticmethod
    def _clean_price(value: str) -> str:
        """
        Giữ nguyên văn giá nếu trông như giá tiền.

        KHÔNG đổi sang số: brief ghi giá nguyên văn để người đọc đối chiếu được
        với trang gốc, và lớp kiểm chứng B2.2 cũng so theo nguyên văn.
        """
        text = (value or "").strip()
        if not text:
            return ""
        match = _PRICE_LIKE.search(text)
        if match:
            return match.group(0).strip()
        # Số trơn không có dấu phân cách, ví dụ "4890000"
        if re.fullmatch(r"\d{4,12}(\.\d+)?", text):
            return text
        return text[:60]

    def _log(self, message: str) -> None:
        if self.verbose:
            safe_print(f"  [File] {message}")


# ============================================================
# TỰ KIỂM TRA:  python -m module_1.services.file_parser
# ============================================================

def _self_test() -> int:  # noqa: C901
    import tempfile

    from module_1.llm import enable_utf8_console

    enable_utf8_console()
    print("=" * 70)
    print("B2.3 — Kiểm tra FileParser (chế độ đầu vào D)")
    print("=" * 70)

    parser = FileParser(verbose=False)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="m1_fileparser_"))

    # ---------- 1. Dò tên cột, cả tiếng Việt lẫn tiếng Anh ----------
    print("\n[1] dò tên cột không phụ thuộc dấu, hoa thường hay gạch dưới")
    cases = [
        (["Tên sản phẩm", "Giá bán", "Link"], {"name", "price", "url"}),
        (["ten_san_pham", "gia", "url"], {"name", "price", "url"}),
        (["PRODUCT NAME", "Price", "Product URL"], {"name", "price", "url"}),
        (["Nhận xét", "Số sao"], {"review", "rating"}),
        (["colA", "colB"], set()),
    ]
    for columns, expect in cases:
        mapped = map_columns(columns)
        print(f"    {str(columns):<46} -> {sorted(mapped)}")
        assert set(mapped) == expect, f"{columns}: kỳ vọng {expect}, nhận {set(mapped)}"
    print("    -> OK")

    # ---------- 2. CSV thật ----------
    print("\n[2] đọc CSV thật: rút sản phẩm, giá, URL, nhận xét")
    csv_path = tmp / "san_pham.csv"
    csv_path.write_text(
        "Tên sản phẩm,Giá bán,Giá gốc,Hãng,Bảo hành,Link,Nhận xét,Số sao\n"
        "Ghế công thái học ErgoMax Pro,4.890.000đ,5.500.000đ,ErgoMax,36 tháng,"
        "https://shop.vn/ghe-ergomax,\"Ngồi 8 tiếng không mỏi, nhưng tay vịn hơi cứng\",4\n"
        "Ghế xoay Basic,1.290.000đ,,Basic,12 tháng,https://shop.vn/ghe-basic,"
        "\"Giá rẻ nhưng đệm xẹp sau 3 tháng dùng\",2\n"
        "Ghế lưới Office Z,2.450.000đ,,OfficeZ,24 tháng,https://shop.vn/ghe-z,,\n",
        encoding="utf-8",
    )
    parsed = parser.parse(str(csv_path))
    print(f"    {parsed}")
    print(f"    cột nhận ra: {parsed.mapped}")
    for p in parsed.products:
        print(f"      {p}")
    for r in parsed.reviews:
        print(f"      nhận xét: [{r.get('rating')}] {r['text'][:52]}")
    assert parsed.ok and parsed.fmt == "csv" and parsed.rows == 3
    assert len(parsed.products) == 3
    assert parsed.products[0]["price"] == "4.890.000đ"
    assert parsed.products[0]["price_original"] == "5.500.000đ"
    assert parsed.products[0]["warranty"] == "36 tháng"
    assert len(parsed.reviews) == 2, "dòng thứ 3 không có nhận xét"
    assert parsed.reviews[0]["rating"] == "4"
    assert len(parsed.urls) == 3, "URL rút ra được sẽ thành nguồn cho Fact Collector"
    print("    -> OK")

    # ---------- 3. CSV dấu chấm phẩy (Excel tiếng Việt) ----------
    print("\n[3] CSV dùng dấu chấm phẩy -> vẫn đọc được (Excel bản tiếng Việt)")
    semi = tmp / "semi.csv"
    semi.write_text("ten;gia;url\nGhế A;1.000.000đ;https://a.vn/1\n"
                    "Ghế B;2.000.000đ;https://b.vn/2\n", encoding="utf-8")
    p3 = parser.parse(str(semi))
    print(f"    {p3} | sản phẩm: {[x['name'] for x in p3.products]}")
    assert len(p3.products) == 2 and p3.products[1]["price"] == "2.000.000đ"
    print("    -> OK")

    # ---------- 4. JSON danh sách object ----------
    print("\n[4] JSON danh sách object")
    json_path = tmp / "ds.json"
    json_path.write_text(json.dumps([
        {"product_name": "Bàn nâng hạ X", "price": 3990000,
         "product_url": "https://shop.vn/ban-x", "review": "Nâng hạ êm, motor khá ồn"},
        {"product_name": "Bàn nâng hạ Y", "price": "5.200.000 ₫",
         "product_url": "https://shop.vn/ban-y", "review": "Chắc chắn, đáng tiền"},
    ], ensure_ascii=False), encoding="utf-8")
    p4 = parser.parse(str(json_path))
    print(f"    {p4}")
    for x in p4.products:
        print(f"      {x}")
    assert p4.fmt == "json" and len(p4.products) == 2 and len(p4.reviews) == 2
    assert p4.products[0]["price"] == "3990000", "số trơn vẫn phải giữ nguyên văn"
    assert p4.products[1]["price"] == "5.200.000 ₫"
    print("    -> OK")

    # ---------- 5. JSON có object bọc ngoài ----------
    print("\n[5] JSON bọc trong một khoá: {\"products\": [...]}")
    wrapped = tmp / "wrap.json"
    wrapped.write_text(json.dumps({
        "exported_at": "2026-11-22", "tool": "chrome-extension",
        "products": [{"title": "Tai nghe Z", "gia": "2.990.000đ",
                      "link": "https://shop.vn/z"}],
    }, ensure_ascii=False), encoding="utf-8")
    p5 = parser.parse(str(wrapped))
    print(f"    {p5} | {p5.products}")
    assert len(p5.products) == 1 and p5.products[0]["name"] == "Tai nghe Z"
    print("    -> OK (đúng tình huống 'dữ liệu xuất từ Chrome extension' ở README)")

    # ---------- 6. JSONL ----------
    print("\n[6] JSONL — mỗi dòng một object")
    jsonl = tmp / "reviews.jsonl"
    jsonl.write_text(
        '{"comment": "Pin tụt nhanh sau 6 tháng", "star": 2}\n'
        '{"comment": "Camera tốt, sạc hơi lâu", "star": 4}\n'
        '{"comment": "May nong khi choi game", "star": 3}\n',
        encoding="utf-8",
    )
    p6 = parser.parse(str(jsonl))
    print(f"    {p6} | nhận xét: {[r['text'][:34] for r in p6.reviews]}")
    assert p6.fmt == "jsonl" and len(p6.reviews) == 3 and not p6.products
    print("    -> OK")

    # ---------- 7. Nội dung dán trực tiếp ----------
    print("\n[7] nội dung dán trực tiếp (không phải đường dẫn)")
    pasted = parser.parse("ten,gia\nGhế dán tay,999.000đ\n")
    print(f"    {pasted} | {pasted.products}")
    assert pasted.ok and len(pasted.products) == 1
    assert pasted.source == "(nội dung dán trực tiếp)"
    print("    -> OK")

    # ---------- 8. Khử trùng lặp nhận xét ----------
    print("\n[8] nhận xét trùng nhau -> chỉ giữ một")
    dup = parser.parse(
        "nhan xet\nPin tụt rất nhanh\n  pin  TỤT   rất nhanh  \nĐệm lưng xẹp sớm\n"
    )
    print(f"    {len(dup.reviews)} nhận xét: {[r['text'] for r in dup.reviews]}")
    assert len(dup.reviews) == 2, "hai dòng chỉ khác hoa thường và dấu cách là trùng"
    print("    -> OK")

    # ---------- 9. File lỗi -> ghi error, KHÔNG ném ----------
    print("\n[9] file không tồn tại / JSON hỏng -> ghi lỗi, không làm sập phiên")
    broken_json = tmp / "hong.json"
    broken_json.write_text("{khong phai json hop le", encoding="utf-8")
    bad = parser.parse(str(broken_json))
    print(f"    JSON hỏng   : ok={bad.ok} | {bad.error[:60]}")
    assert not bad.ok and "JSONDecodeError" in bad.error

    empty = parser.parse("")
    print(f"    chuỗi rỗng  : ok={empty.ok} | {empty.error[:60]}")
    assert not empty.ok
    print("    -> OK")

    # ---------- 10. Cột không nhận ra -> cảnh báo rõ ----------
    print("\n[10] không nhận ra cột nào -> cảnh báo, không im lặng bỏ qua")
    unknown = parser.parse("foo,bar\n1,2\n")
    print(f"    cảnh báo: {unknown.warnings[0][:96]}")
    assert unknown.ok and not unknown.products
    assert any("không nhận ra cột nào" in w for w in unknown.warnings)

    partial = parser.parse("ten,ghi_chu_rieng,gia\nGhế A,abc,1.000.000đ\n")
    print(f"    cột bị bỏ: {[w for w in partial.warnings if 'bỏ qua' in w]}")
    assert any("bỏ qua" in w and "ghi_chu_rieng" in w for w in partial.warnings)
    print("    -> OK")

    # ---------- 11. Trần số dòng ----------
    print("\n[11] file nhiều dòng -> cắt theo trần, không đọc vô hạn")
    many = "ten,gia\n" + "".join(f"Ghế {i},{i}.000.000đ\n" for i in range(1, 60))
    limited = FileParser(max_rows=10, verbose=False).parse(many)
    print(f"    {limited.rows} dòng được xử lý (file có 59 dòng)")
    assert limited.rows == 10 and len(limited.products) == 10
    print("    -> OK")

    # ---------- 12. URL không hợp lệ bị loại ----------
    print("\n[12] URL không hợp lệ bị loại, có cảnh báo")
    bad_url = parser.parse("ten,url\nGhế A,khong-phai-url\nGhế B,https://ok.vn/b\n")
    print(f"    URL giữ lại: {bad_url.urls}")
    print(f"    cảnh báo   : {[w for w in bad_url.warnings if 'URL' in w]}")
    assert bad_url.urls == ["https://ok.vn/b"]
    assert any("URL không hợp lệ" in w for w in bad_url.warnings)
    print("    -> OK")

    # ---------- 13. summary_text dùng được cho evidence ----------
    print("\n[13] summary_text() tạo khối text có nhãn cho Pain-point Analyst")
    summary = parsed.summary_text()
    print("    " + "\n    ".join(summary.splitlines()[:9]))
    assert "SẢN PHẨM" in summary and "NHẬN XÉT NGƯỜI MUA" in summary
    assert "4.890.000đ" in summary
    print("    -> OK")

    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ FileParser ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
