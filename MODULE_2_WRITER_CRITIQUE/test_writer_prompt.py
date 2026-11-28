
from services.brief_loader import load_brief
from services.writer_prompt import build_writer_messages


def main():
    # Read the sample research brief from Module 1
    brief = load_brief("samples/brief_001.json")

    # Build LangChain messages
    messages = build_writer_messages(brief)

    print("=" * 60)
    print("LANGCHAIN PROMPT TEST")
    print("=" * 60)

    for message in messages:
        print(f"\n[{message.type.upper()}]")
        print(message.content)

    print("\nPROMPT CREATED SUCCESSFULLY!")


if __name__ == "__main__":
    main()
