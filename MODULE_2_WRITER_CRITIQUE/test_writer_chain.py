
from pathlib import Path
from datetime import datetime

from services.writer_chain import get_writer_chain
from services.brief_loader import load_brief


# =====================================================
# 1. CHUAN HOA NOI DUNG GEMINI TRA VE
# =====================================================

def extract_text(content):
    """Chuyen noi dung Gemini thanh chuoi van ban sach."""

    if isinstance(content, str):
        return content

    if isinstance(content, list):
        text_parts = []

        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text_parts.append(block.get("text", ""))

        return "\n".join(text_parts)

    return str(content)


# =====================================================
# 2. TAO WRITER REPORT THEO NGON NGU
# =====================================================

def generate_writer_report(writer_chain, brief, language):
    """Gui Research Brief den Writer va tao bao cao."""

    response = writer_chain.invoke(
        {
            "brief_json": brief.model_dump_json(indent=2),
            "output_language": language
        }
    )

    report_text = extract_text(response.content)

    if not report_text.strip():
        raise ValueError(
            f"Writer khong tao duoc bao cao bang {language}."
        )

    return report_text


# =====================================================
# 3. LUU BAO CAO THANH FILE MARKDOWN
# =====================================================

def save_report(report_text, language, timestamp):
    """Luu bao cao vao outputs/reports."""

    output_dir = Path("outputs/reports")
    output_dir.mkdir(parents=True, exist_ok=True)

    filename = f"writer_report_{language}_{timestamp}.md"
    output_file = output_dir / filename

    output_file.write_text(
        report_text,
        encoding="utf-8"
    )

    return output_file


# =====================================================
# 4. MAIN WORKFLOW
# =====================================================

def main():

    print("Dang tai Research Brief...")

    brief = load_brief("samples/brief_001.json")

    print("Dang khoi tao Writer Chain...")

    writer_chain = get_writer_chain()

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    # Danh sach ngon ngu can tao bao cao
    languages = [
        ("Vietnamese", "vi"),
        ("English", "en")
    ]

    # Tao bao cao cho tung ngon ngu
    for language, language_code in languages:

        print(f"\nDang tao bao cao: {language}...")

        try:
            report_text = generate_writer_report(
                writer_chain=writer_chain,
                brief=brief,
                language=language
            )

            # Hien thi ket qua
            print("\n========== WRITER OUTPUT ==========\n")
            print(report_text)

            # Luu file
            output_file = save_report(
                report_text=report_text,
                language=language_code,
                timestamp=timestamp
            )

            print(f"\nDa luu bao cao: {output_file}")

        except Exception as error:
            print(f"\nLoi khi tao bao cao {language}: {error}")
            raise

    print("\n====================================")
    print("HOAN TAT TAO BAO CAO SONG NGU!")
    print("====================================")


# =====================================================
# 5. RUN PROGRAM
# =====================================================

if __name__ == "__main__":
    main()
