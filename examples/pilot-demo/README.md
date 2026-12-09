# Задача для отдельного прогона

Задача и команды приёмки заданы в [task.json](task.json). Исходная реализация сохраняет внешние пробелы, поэтому второй критерий на базе ещё не выполняется. Реализацию меняет агент после передачи подготовленной задачи. Тесты остаются в базе.

Для отдельного доверенного Git-репозитория оператор копирует два исходных файла из этой директории в корень нового репозитория и коммитит их:

```sh
git init "$repo"
cp "$src/examples/pilot-demo/"{format_label.py,test_format_label.py} "$repo/"
git -C "$repo" add format_label.py test_format_label.py
git -C "$repo" commit -m 'Add pilot demo baseline'
```

Для прогона в Engineering Harness используйте отдельный чистый checkout опубликованного варианта Toolkit. Создайте ветку `task/06-toolkit-pilot-sample` от него и задайте `repo` равным корню checkout. Файлы уже лежат в `examples/pilot-demo/`.

Оператор готовит постоянный конфиг вне обоих checkout. Для отдельного репозитория задайте `subdir=.`, для Engineering Harness задайте `subdir=examples/pilot-demo`. Команды используют Bash.

```sh
base=$(git -C "$repo" rev-parse HEAD)
python3 - "$src/examples/pilot-demo/task.json" "$run/task.json" "$base" "$subdir" <<'PY'
import json
from pathlib import Path
import sys

source, destination, base, subdir = sys.argv[1:]
task = json.loads(Path(source).read_text(encoding="utf-8"))
task["base_sha"] = base
if subdir != ".":
    task["paths"] = [f"{subdir}/{path}" for path in task["paths"]]
    task["checks"][0].extend(["-s", subdir])
    task["checks"][1][-1] = (
        f"import sys; sys.path.insert(0, {subdir!r}); " + task["checks"][1][-1]
    )
with Path(destination).open("x", encoding="utf-8") as stream:
    json.dump(task, stream, indent=2)
PY
```

Далее используйте [команды подготовки, проверки и ручного ревью](../../toolkit/README.md#быстрый-запуск-пилота). Передайте `agent-task.json` агенту с отдельным checkout базы. Например, если установлен и настроен Codex CLI:

```sh
{
  printf '%s\n' 'Выполни задачу из JSON ниже в этом checkout. Меняй только разрешённый файл. Не коммить и не публикуй.'
  cat "$run/agent-task.json"
} | codex exec --sandbox workspace-write -C "$repo" -
```

Оператор просматривает изменения, создаёт коммит и открывает PR. SHA кандидата возьмите на странице PR или через `gh pr view "$pr_url" --json headRefOid --jq .headRefOid`. Проверьте отдельный чистый checkout этого SHA. Для повторения сохраните конфиг, исходную базу, подготовленную задачу и отчёт.
