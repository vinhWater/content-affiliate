
from services.writer_prompt import WRITER_PROMPT
from services.llm_client import get_gemini_model


def get_writer_chain():
    # Khởi tạo Gemini
    model = get_gemini_model()

    # Kết hợp Prompt với Gemini
    writer_chain = WRITER_PROMPT | model

    return writer_chain
