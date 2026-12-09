import argparse
import json
from pathlib import Path


def load_tasks(path: Path) -> list[str]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def main() -> None:
    parser = argparse.ArgumentParser(description="Локальный трекер задач")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="Добавить задачу")
    add.add_argument("title", metavar="название")
    commands.add_parser("list", help="Показать задачи")
    args = parser.parse_args()

    path = Path("tasks.json")
    if args.command == "add":
        title = args.title.strip()
        if not title:
            add.error("Укажите непустое название задачи.")
        tasks = load_tasks(path)
        tasks.append(title)
        path.write_text(json.dumps(tasks, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    tasks = load_tasks(path)
    if not tasks:
        print("Нет задач.")
    for number, title in enumerate(tasks, start=1):
        print(f"{number}. {title}")


if __name__ == "__main__":
    main()
