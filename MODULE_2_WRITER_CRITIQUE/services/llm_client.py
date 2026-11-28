
import os
from dotenv import load_dotenv
from langchain_google_genai import ChatGoogleGenerativeAI

# Đọc biến môi trường từ file .env
load_dotenv()

def get_gemini_model():
    api_key = os.getenv("GOOGLE_API_KEY")

    if not api_key:
        raise ValueError("Không tìm thấy GOOGLE_API_KEY trong file .env")

    model = ChatGoogleGenerativeAI(
        model=os.getenv("MODEL_GEMINI", "gemini-2.5-flash"),
        temperature=0,
        max_retries=2,
    )

    return model
