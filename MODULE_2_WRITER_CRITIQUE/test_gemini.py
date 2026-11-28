
from services.llm_client import get_gemini_model

def main():
    print("Dang ket noi Gemini...")

    model = get_gemini_model()

    response = model.invoke(
        "Reply exactly: GEMINI CONNECTION SUCCESS"
    )

    print("\nKet qua tu Gemini:")
    print(response.content)

if __name__ == "__main__":
    main()
