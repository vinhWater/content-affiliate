"""
Điểm chạy thử tầng LLM:

    python -m module_1.llm

In cấu hình đang dùng, chạy 4 phép thử (văn bản, JSON theo schema, mock fixture,
chặn tier sai) rồi in sổ chi phí.
"""

import sys

from .provider import _self_test

if __name__ == "__main__":
    sys.exit(_self_test())
