
from pathlib import Path
import streamlit as st

# 1. Cau hinh trang web
st.set_page_config(
    page_title="Writer Report | Content Affiliate",
    page_icon="📝",
    layout="wide"
)

# 2. Duong dan bao cao
REPORT_DIR = Path("outputs/reports")

REPORT_FILES = {
    "Tiếng Việt": "writer_report_vi_20261128_135740.md",
    "English": "writer_report_en_20261128_135740.md"
}

# 3. Giao dien
st.title("CONTENT AFFILIATE")
st.subheader("Writer Agent – Content Planning Report")

st.caption(
    "Hệ thống tạo và hiển thị báo cáo phân tích nội dung bằng AI."
)

st.divider()

# 4. Chon ngon ngu
language = st.selectbox(
    "Chọn ngôn ngữ báo cáo:",
    list(REPORT_FILES.keys())
)

# 5. Doc va hien thi bao cao
filename = REPORT_FILES[language]
report_path = REPORT_DIR / filename

if report_path.exists():
    report_content = report_path.read_text(encoding="utf-8")
    st.markdown(report_content)
else:
    st.error(f"Không tìm thấy báo cáo: {report_path}")

# 6. Chan trang
st.divider()
st.caption("Content Affiliate Project | Module 2 – Writer & Critique")

