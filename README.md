# Prompt Forge

[English version →](README-en.md)

Локальное веб-приложение для **3-ступенчатого улучшения системных промптов**.
Общается только с вашим LLM-роутером (llama.cpp, OpenAI-совместимый API) —
полностью офлайн, без облаков.

Автор: **sebaxakerhtc** ([GitHub](https://github.com/sebaxakerhtc)).

## Идея

Prompt Forge берёт текущий системный промпт, прогоняет его через трёх
LLM-«специалистов» и выдаёт улучшенную версию вместе с логом изменений и
оценочным отчётом. Всё считается на локальных моделях; в авторской
конфигурации для экспертных стадий используется **Qwen3.8 27B**, для генерации —
локальная модель (например, **Gemma4**); обе выбираются в UI.

## Как работает пайплайн

| Этап | Роль | Что делает |
|------|------|------------|
| 1 | Специалист | диагностика текущего промпта + полный черновик ревайда |
| 2 | Аудитор | финальная проверка; выдаёт ИТОГОВЫЙ промпт и CHANGE LOG под своими sentinel-строками |
| 3 | Оценщик | прогон OLD vs NEW генератора на одном тест-кейсе (тот же seed) и отчёт с вердиктом |

Режимы: `BUG_FIX`, `OPTIMIZE`, `RESTRUCTURE`, `AUDIT` (только этап 1),
`FULL_REVIEW`.

- Ресонинг-трейсы (`reasoning_content`) отделяются от ответа на каждой стадии
  и показываются в сворачиваемых панелях «Thinking»; на каждой стадии и плане
  есть счётчики токенов.
- **Continue →** запускает следующую итерацию: новый промпт становится
  текущим, а отчёт и лог изменений возвращаются на этап 1.
- **User comment** — разовый: подставляется на старте цикла в этап 1, сразу
  очищается в конфиге и в поле UI, чтобы не дублироваться при «Continue».
- **Reasoning effort** — фиксированный список `default`, `low`, `medium`,
  `high`, `xhigh`, `max`; `default` = модель решает сама, неподдерживаемые
  значения роутер просто игнорирует.

## Установка

```powershell
git clone https://github.com/sebaxakerhtc/prompt_forge
cd prompt_forge
pip install -r requirements.txt
```

Endpoint и API-ключ роутера задаются в UI (карточка **Connection**) и
сохраняются в `secrets.json` — либо создайте этот файл сами (шаблон —
`secrets.example.json`):

```json
{
  "endpoint": "http://127.0.0.1:9931",
  "api_key": "your-key"
}
```

`secrets.json`, `config.json` и `iterations/` исключены из git (`.gitignore`)
и в репозиторий не попадают.

## Быстрый старт

```powershell
python app.py            # -> http://127.0.0.1:8787
```

1. В карточке **Connection** укажите endpoint (и ключ, если нужен) — он
   сохранится в `secrets.json`. Нажмите **Refresh models**: выпадающие списки
   моделей заполнятся из `/v1/models` (автообновление каждые 20 с; при офлайне
   списка старые значения сохраняются).
2. Для каждой роли выберите модель: **Improver** (этапы 1–2), **Generator**
   (целевая система, OLD/NEW-прогоны), **Evaluator** (этап 3). Остальные
   параметры (temperature, top_k, max_tokens, thinking, reasoning effort) — в
   «Advanced parameters».
3. Загрузите целевой системный промпт: по **пути** (`.txt`) или через
   **Browse** (загрузка файла).
4. Напишите **Test case** — один и тот же текст и seed подаются и OLD, и NEW
   промптам, поэтому сравнение честное.
5. **Run**. Стадии стримятся вживую (блоки «Thinking» сворачиваются).
   **Continue →** — следующая итерация, **Reset** — сброс состояния пайплайна.

Все настройки автосохраняются в `config.json`. Целевой файл не изменяется
автоматически — используйте **Save new prompt to target file** (сначала делает
`.bak`-бэкап) или **Download new prompt**.

## Язык ответов

**Response language** (карточка Cycle) задаёт язык всех ответов и отчётов LLM:
`Русский` (по умолчанию) или `English`. Сам интерфейс приложения — на
английском.

## Файлы конфигурации

| Файл | Что хранит |
|------|------------|
| `secrets.json` | endpoint + api_key (gitignored; редактируется в UI) |
| `config.json` | слоты моделей, параметры, режим, seed, test case, … (gitignored) |
| `prompts/stage1_specialist.txt` | системный промпт этапа 1 |
| `prompts/stage2_auditor.txt` | системный промпт этапа 2 |
| `prompts/stage3_evaluator.txt` | системный промпт этапа 3 |

- Промпты специалистов редактируются прямо в `.txt` (после — перезапуск
  приложения). Если файла нет, используется встроенный вариант из
  `core/prompts_builtin.py` (с предупреждением в консоли).
- Переменные окружения (используются тестами): `PROMPT_FORGE_ENDPOINT`,
  `PROMPT_FORGE_API_KEY` — перекрывают `secrets.json`.

## Артефакты

Каждый завершённый цикл сохраняется в `iterations/iteration_NNN/` (ответы всех
стадий, ресонинг, новый промпт, лог изменений, OLD/NEW-планы, отчёт,
`metadata.json`) и отображается в панели истории. Папка исключена из git.

## Тесты

```powershell
python test_parsing.py           # юнит-тесты sentinel-парсера
python scripts\e2e_test.py       # полный e2e с mock-роутером (self-contained)
python scripts\test_shutdown.py  # корректный выход по Ctrl+C (in-process)
```

## Структура

```
app.py                  FastAPI: config/state/cycle/history API + SSE
secrets.json            endpoint + api_key (gitignored; см. secrets.example.json)
config.json             сохранённые настройки (gitignored)
prompts/
  stage1_specialist.txt системный промпт этапа 1
  stage2_auditor.txt    системный промпт этапа 2
  stage3_evaluator.txt  системный промпт этапа 3
core/
  config.py             dataclass-конфиг + загрузка secrets/промптов
  llm_client.py         httpx SSE-клиент, extraction reasoning_content
  messages.py           шаблоны user-сообщений этапов (EN, универсальные)
  parsing.py            sentinel-парсер этапа 2 (strict / loose / fallback)
  pipeline.py           CycleRunner: state machine + артефакты + история
  prompts_builtin.py    встроенные промпты специалистов (fallback)
static/                 index.html / style.css / app.js (тёмная тема)
scripts/
  mock_router.py        фейковый llama.cpp-роутер для e2e
  e2e_test.py           полный e2e (self-contained)
  test_shutdown.py      graceful Ctrl+C / SIGINT shutdown
iterations/iteration_NNN/  артефакты по циклам (gitignored)
```

## Changelog

См. [CHANGELOG.md](CHANGELOG.md).

---

## Благодарности

- **Qwen** — за модели (Qwen3.8 27B), которые отлично тянут экспертные стадии.
- **llama.cpp** — локальный OpenAI-совместимый инференс.
- **VS Code** и **Cline** — там это и писалось.

