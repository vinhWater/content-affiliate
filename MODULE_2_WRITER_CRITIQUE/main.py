from pathlib import Path

from services.brief_loader import load_brief

BASE_DIR = Path(__file__).parent


def main():
    brief = load_brief(BASE_DIR / "samples" / "brief_001.json")

    print(f"Brief ID : {brief.brief_id}")
    print(f"Topic    : {brief.topic}")
    print(f"Audience : {brief.audience.persona} ({brief.audience.intent})")
    print(f"Formats  : {', '.join(brief.formats)}")

    print("\nPain points:")
    for p in brief.pain_points:
        print(f"  - {p.text} (weight={p.weight})")

    print("\nOutline:")
    for item in brief.outline:
        print(f"  - {item.h2}")

    if brief.gaps:
        print("\nGaps:")
        for g in brief.gaps:
            print(f"  ! {g}")


if __name__ == "__main__":
    main()