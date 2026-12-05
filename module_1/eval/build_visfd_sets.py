# -*- coding: utf-8 -*-
"""
Dựng tập nhãn đánh giá từ UIT-ViSFD — bước B4.2
================================================

    python module_1\\eval\\build_visfd_sets.py            # tải bộ dữ liệu nếu chưa có, ghi 5 tập
    python module_1\\eval\\build_visfd_sets.py --self-test

Vì sao dùng bộ dữ liệu này
--------------------------
Chỉ số độ chính xác insight cần nhãn do NGƯỜI gán. UIT-ViSFD là bộ dữ liệu
công bố của Trường ĐH Công nghệ Thông tin – ĐHQG TP.HCM: 11.122 nhận xét điện
thoại trên một sàn TMĐT Việt Nam, gán nhãn tay theo 10 khía cạnh × 3 cực tính
với quy trình gán nhãn có kiểm soát (xem bài báo). Dùng nó có ba lợi ích so với
tự gán: nhãn không do nhóm làm luận văn tự viết (tránh tự chấm điểm), quy trình
gán nhãn đã được thẩm định và trích dẫn được, và bộ dữ liệu phục vụ nghiên cứu
miễn phí.

    Luc Phan, L. et al. (2021). SA2SL: From Aspect-Based Sentiment Analysis to
    Social Listening System for Business Intelligence. KSEM 2021, Springer,
    pp. 647–658. https://github.com/LuongPhan/UIT-ViSFD

Bộ dữ liệu gốc KHÔNG được commit (nằm trong .gitignore, tải lại bằng script
này); chỉ 5 tập nhỏ trích ra (60 nhận xét) nằm trong repo, kèm trích dẫn.

Ánh xạ nhãn và giới hạn của nó
------------------------------
* ``ASPECT#Negative`` -> nhãn ``pain``; ``ASPECT#Positive`` -> nhãn ``desire``
  (khía cạnh người mua khen là thứ họ coi trọng). ``Neutral`` bị bỏ.
* Bỏ GENERAL và OTHERS: chúng không chỉ ra một khía cạnh cụ thể nào, nên không
  có cách công bằng để biết một insight có "khớp" chúng hay không.
* Đây là đánh giá MỨC KHÍA CẠNH, thô hơn pain point. Nhãn "pin — tiêu cực"
  không phân biệt "pin tụt nhanh" với "sạc chậm". Báo cáo phải nói rõ điều này.
* Chỉ có MỘT nhóm sản phẩm (điện thoại). Không đo được trên ghế, robot hút bụi,
  tai nghe... — các file nhãn tự gán trong labels/ vẫn dành cho việc đó.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import pathlib
import random
import sys
import urllib.request
import zipfile
from typing import Dict, List

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

DATA_DIR = HERE / "datasets" / "uit_visfd"
LABELS_DIR = HERE / "labels"
ZIP_URL = "https://raw.githubusercontent.com/LuongPhan/UIT-ViSFD/main/UIT-ViSFD.zip"
# Đã đo 27/11/2026. Lệch là bộ dữ liệu ở nguồn đã đổi — dừng lại, đừng âm thầm
# đánh giá trên một bộ khác với bộ báo cáo đã trích dẫn.
ZIP_SHA256 = "D3C068814D23B11473C6BF774A81FFE1916B304501AC10E0C99FCD15F11A16A8"

CITATION = ("UIT-ViSFD (Luc Phan và cs., KSEM 2021) — nhận xét điện thoại thật trên "
            "sàn TMĐT Việt Nam, nhãn khía cạnh gán tay; tập Test, chọn ngẫu nhiên "
            "seed=2026")

SEED = 2026
N_SETS = 5
REVIEWS_PER_SET = 12
MIN_CHARS, MAX_CHARS = 40, 450

# Khía cạnh -> (tên tiếng Việt dùng làm nhãn, từ khoá để ghép). Từ khoá là
# những chữ người mua dùng thật khi nói về khía cạnh đó; chỉ được dùng khi
# insight và nhãn CHUNG nguồn (xem run_eval.match_insights).
ASPECTS: Dict[str, tuple] = {
    "BATTERY": ("pin", ["pin", "sạc", "hết pin"]),
    # Không có "ảnh": "hình ảnh hiển thị" là chuyện của màn hình
    "CAMERA": ("camera", ["camera", "chụp", "quay phim", "selfie"]),
    "PERFORMANCE": ("hiệu năng", ["hiệu năng", "lag", "giật", "mượt", "chậm", "nóng",
                                  "đơ", "chip", "ram", "chơi game", "treo"]),
    "SCREEN": ("màn hình", ["màn hình", "hiển thị", "cảm ứng"]),
    # Không có "đẹp" và "nặng": "màn hình hiển thị đẹp", "game nặng" xuất hiện
    # trong insight về khía cạnh khác và làm nhãn thiết kế khớp sai.
    "DESIGN": ("thiết kế", ["thiết kế", "kiểu dáng", "ngoại hình", "vỏ", "mỏng",
                            "cầm", "nắp lưng", "khay sim"]),
    "FEATURES": ("tính năng", ["tính năng", "vân tay", "mở khoá", "loa", "wifi",
                               "sóng", "bluetooth", "khuôn mặt", "facelock"]),
    "PRICE": ("giá", ["giá", "tiền", "rẻ", "đắt"]),
    "SER&ACC": ("dịch vụ và phụ kiện", ["dịch vụ", "nhân viên", "bảo hành", "giao hàng",
                                        "phụ kiện", "tư vấn", "cửa hàng", "shop"]),
    "STORAGE": ("bộ nhớ", ["bộ nhớ", "dung lượng", "thẻ nhớ"]),
}
POLARITY = {"Negative": ("pain", "kém / bị chê"), "Positive": ("desire", "tốt / được khen")}


def ensure_dataset() -> pathlib.Path:
    test_csv = DATA_DIR / "Test.csv"
    if test_csv.exists():
        return test_csv
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    print(f"  tải {ZIP_URL}")
    with urllib.request.urlopen(ZIP_URL, timeout=120) as r:
        blob = r.read()
    digest = hashlib.sha256(blob).hexdigest().upper()
    if digest != ZIP_SHA256:
        raise SystemExit(f"SHA256 lệch ({digest[:16]}…), bộ dữ liệu ở nguồn đã đổi — dừng.")
    zipfile.ZipFile(io.BytesIO(blob)).extractall(DATA_DIR)
    return test_csv


def parse_label(raw: str) -> List[tuple]:
    """'{BATTERY#Negative};{CAMERA#Positive};' -> [('BATTERY','Negative'), ...]"""
    out = []
    for part in raw.split(";"):
        part = part.strip().strip("{}")
        if "#" in part:
            aspect, pol = part.split("#", 1)
            out.append((aspect.strip(), pol.strip()))
    return out


def usable(row: dict) -> bool:
    text = (row.get("comment") or "").strip()
    if not (MIN_CHARS <= len(text) <= MAX_CHARS):
        return False
    return any(a in ASPECTS and p in POLARITY for a, p in parse_label(row.get("label", "")))


def build_sets(rows: List[dict]) -> List[dict]:
    pool = [r for r in rows if usable(r)]
    rng = random.Random(SEED)
    rng.shuffle(pool)
    need = N_SETS * REVIEWS_PER_SET
    if len(pool) < need:
        raise SystemExit(f"chỉ có {len(pool)} nhận xét dùng được, cần {need}")

    sets = []
    for k in range(N_SETS):
        chunk = pool[k * REVIEWS_PER_SET:(k + 1) * REVIEWS_PER_SET]
        reviews = [{"id": i, "text": r["comment"].strip(),
                    "_visfd_index": int(r["index"]), "_visfd_label": r["label"]}
                   for i, r in enumerate(chunk, start=1)]
        grouped: Dict[tuple, List[int]] = {}
        for rv, r in zip(reviews, chunk):
            for aspect, pol in parse_label(r["label"]):
                if aspect in ASPECTS and pol in POLARITY:
                    grouped.setdefault((aspect, pol), []).append(rv["id"])
        labels = []
        for n, ((aspect, pol), ids) in enumerate(sorted(grouped.items()), start=1):
            name, kws = ASPECTS[aspect]
            loai, word = POLARITY[pol]
            labels.append({"id": f"A{n}", "loai": loai, "text": f"{name} {word}",
                           "tu_khoa": kws, "reviews": sorted(set(ids)),
                           "_visfd": f"{aspect}#{pol}"})
        sets.append({
            "_nguon": "Trích tự động từ UIT-ViSFD bởi build_visfd_sets.py. ĐỪNG sửa tay — "
                      "chạy lại script. Nhãn là nhãn GỐC của bộ dữ liệu (người gán).",
            "trang_thai": "da_gan",
            "topic_id": f"visfd_tap_{k + 1}",
            "topic": "điện thoại — nhận xét người mua",
            "nguoi_gan_nhan": "nhóm tác giả UIT-ViSFD (gán tay, KSEM 2021)",
            "nguon_nhan_xet": CITATION,
            "muc_danh_gia": "khia_canh",
            "reviews": reviews,
            "nhan": labels,
        })
    return sets


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    from module_1.llm import enable_utf8_console
    enable_utf8_console()
    if args.self_test:
        return _self_test()

    rows = list(csv.DictReader(open(ensure_dataset(), encoding="utf-8-sig")))
    sets = build_sets(rows)
    LABELS_DIR.mkdir(parents=True, exist_ok=True)
    for s in sets:
        path = LABELS_DIR / f"{s['topic_id']}.json"
        path.write_text(json.dumps(s, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        n_pain = sum(1 for x in s["nhan"] if x["loai"] == "pain")
        print(f"  {path.name}: {len(s['reviews'])} nhận xét · {len(s['nhan'])} nhãn "
              f"({n_pain} chê, {len(s['nhan']) - n_pain} khen)")
    return 0


def _self_test() -> int:
    print("=" * 66)
    print("B4.2 — kiểm tra bộ dựng tập UIT-ViSFD")
    print("=" * 66)

    print("\n[1] tách nhãn gốc")
    got = parse_label("{BATTERY#Negative};{CAMERA#Positive};{GENERAL#Neutral};")
    print(f"    {got}")
    assert got == [("BATTERY", "Negative"), ("CAMERA", "Positive"), ("GENERAL", "Neutral")]
    print("    -> OK")

    print("\n[2] dựng tập từ dữ liệu giả: tất định, không trùng nhận xét, bỏ GENERAL/Neutral")
    fake = []
    for i in range(200):
        lab = ["{BATTERY#Negative};", "{CAMERA#Positive};{GENERAL#Neutral};",
               "{GENERAL#Positive};", "{PRICE#Negative};{SCREEN#Neutral};"][i % 4]
        fake.append({"index": str(i), "comment": f"nhận xét số {i} " + "x" * 40, "label": lab})
    a, b = build_sets(fake), build_sets(fake)
    assert a == b, "cùng seed phải ra cùng tập"
    ids = [r["_visfd_index"] for s in a for r in s["reviews"]]
    assert len(ids) == len(set(ids)) == N_SETS * REVIEWS_PER_SET, "nhận xét bị dùng lại giữa các tập"
    for s in a:
        for lab in s["nhan"]:
            assert not lab["_visfd"].startswith(("GENERAL", "OTHERS")), lab
            assert lab["_visfd"].endswith(("Negative", "Positive")), lab
            for rid in lab["reviews"]:
                src = next(r for r in s["reviews"] if r["id"] == rid)
                assert lab["_visfd"] in src["_visfd_label"], "nhãn trỏ tới nhận xét không mang nhãn đó"
    print(f"    {N_SETS} tập × {REVIEWS_PER_SET} nhận xét, {len(set(ids))} nhận xét khác nhau")
    print("    -> OK (mọi nhãn trỏ đúng nhận xét gốc mang nhãn đó)")

    print("\n[3] file đã dựng đọc được bằng run_eval và đúng định dạng")
    from module_1.eval.run_eval import load_label_set
    files = sorted(LABELS_DIR.glob("visfd_tap_*.json"))
    if not files:
        print("    bỏ qua: chưa dựng (chạy không có --self-test)")
    for f in files:
        ls = load_label_set(f)
        assert ls.status == "da_gan" and len(ls.reviews) == REVIEWS_PER_SET and ls.labels
        assert all(l.keywords for l in ls.labels), "nhãn khía cạnh phải có từ khoá"
    print(f"    {len(files)} file hợp lệ")
    print("    -> OK")

    print("\n[4] từ khoá chỉ khớp khi CHUNG nguồn")
    from module_1.eval.run_eval import Label, SystemInsight, score_label_set
    lab = [Label("A1", "pain", "pin kém / bị chê", [2], ["pin", "sạc"])]
    same = score_label_set(lab, [SystemInsight("pain", "Sạc đầy chỉ dùng được nửa ngày", [2])])
    other = score_label_set(lab, [SystemInsight("pain", "Sạc đầy chỉ dùng được nửa ngày", [5])])
    print(f"    chung nguồn -> ghép {same['matched']} · khác nguồn -> ghép {other['matched']}")
    assert same["matched"] == 1 and other["matched"] == 0
    print("    -> OK")

    print("\n" + "=" * 66)
    print("TẤT CẢ PHÉP THỬ build_visfd_sets ĐẠT")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
