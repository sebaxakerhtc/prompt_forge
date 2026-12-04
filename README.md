# Prompt Forge

[English version →](README-en.md)

Веб-приложение для **3-ступенчатого улучшения системных промптов**.
Работает с локальным LLM-роутером (llama.cpp, OpenAI-совместимый API —
профиль по умолчанию) и с облачными провайдерами (DeepSeek, OpenAI,
Anthropic/Claude). Авторская конфигурация — полностью офлайн, без облаков.

Автор: **sebaxakerhtc** ([GitHub](https://github.com/sebaxakerhtc)).

## Идея

Prompt Forge берёт текущий системный промпт, прогоняет его через трёх
LLM-«специалистов» и выдаёт улучшенную версию вместе с логом изменений и
оценочным отчётом. В авторской конфигурации всё считается на локальных
моделях: для экспертных стадий используется **Qwen3.8 27B**, для генерации —
локальная модель (например, **Gemma4**); обе выбираются в UI.

## Как работает пайплайн

| Этап | Роль | Что делает |
|------|------|------------|
| 1 | Специалист | диагностика текущего промпта + полный черновик ревайда |
| 2 | Аудитор | финальная проверка; выдаёт ИТОГОВЫЙ промпт и CHANGE LOG под своими sentinel-строками |
| 3 | Оценщик | прогон OLD vs NEW генератора на одном тест-кейсе (тот же seed) и отчёт с вердиктом |

Режимы: `BUG_FIX`, `OPTIMIZE`, `RESTRUCTURE`, `AUDIT` (только этап 1: анализ
и рекомендации), `FULL_REVIEW`. После аудита переключите режим на режим
изменений (напр. `OPTIMIZE`) и нажмите **Continue →**: находки аудита
передаются в этап 1 следующего цикла; целевой промпт не меняется, пока вы не
сохраните его.

- Ресонинг-трейсы (`reasoning_content`) отделяются от ответа на каждой стадии
  и показываются в сворачиваемых панелях «Thinking»; на каждой стадии и плане
  есть счётчики токенов.
- **Continue →** запускает следующую итерацию: новый промпт становится
  текущим, а отчёт и лог изменений возвращаются на этап 1.
- **User comment** — разовый: подставляется на старте цикла в этап 1, сразу
  очищается в конфиге и в поле UI, чтобы не дублироваться при «Continue».
- **Цикл (Loop)** (Settings → Cycle → «Run loop automatically»): N циклов
  подряд — после каждого цикла приложение само продолжает в следующий (новый
  промпт становится текущим, отчёт и лог изменений возвращаются в этап 1).
  Опциональное поле **Loop rules** вставляется как `MANDATORY USER RULES` в
  сообщения этапов 1, 2 и 3 КАЖДОГО цикла — жёсткие ограничения задачи
  (размер, запреты, инварианты), которые видят и которым обязаны следовать
  все три специалиста. Бейдж цикла в шапке
  показывает прогресс (`Loop 2/5`); Stop работает и внутри цикла, и между
  циклами (Stop между циклами аккуратно останавливает рун без запуска
  следующего). Цикл недоступен в режиме AUDIT.
- **Limit prompt length** (Settings → Cycle → «Limit prompt length» +
  «Limit (chars)»): опциональный лимит длины промпта в символах. При
  включении каждый специалист (этапы 1–3) получает секцию
  `LENGTH BUDGET (MEASURED)` с точной измеренной длиной промптов и этим
  лимитом — модели не умеют считать символы, поэтому числа измеряются и
  передаются явно. Работает в любом режиме, с циклом или без.
- **Обрезка по лимиту токенов**: если ответ упёрся в лимит вывода
  (`finish_reason: length` или `completion_tokens >= max_tokens`), стадия
  помечается «truncated» (тултип чипа + предупреждающий баннер + тост).
  Обрезанный ответ этапа 1 / генератора / этапа 3 сохраняется с видимым
  предупреждением; обрезанный ответ этапа 2 (Writer) — это жёсткая ошибка
  цикла: усечённый промпт никогда не становится «new prompt». Предупреждение
  подсказывает, что менять: снизить reasoning effort или выключить thinking
  для соответствующего слота.
- **Reasoning effort** — список зависит от провайдера. Для llama.cpp
  (`openai_compatible`): `default`, `low`, `medium`, `high`, `xhigh`, `max`;
  для OpenAI и Anthropic: `default`, `low`, `medium`, `high`. `default` =
  модель решает сама, неподдерживаемые значения роутер просто игнорирует.

## Провайдеры LLM

Профиль провайдера выбирается в карточке **Connection** (поле **Provider**) и
хранится в `config.json`. Провайдер определяет, как собирается запрос, какие
параметры слотов показаны в UI и какой список значений `reasoning effort`
доступен.

Каждый провайдер имеет **свои** настройки: endpoint и API-ключ хранятся
отдельно для каждого провайдера в `secrets.json`, а модели и параметры слотов
— в `config.json` (раздел по провайдеру). Переключение провайдера
восстанавливает его сохранённые настройки; провайдер без сохранённых слотов
сохраняет текущие значения (ничего не сбрасывается).

| Провайдер | API | Endpoint по умолчанию | Статус |
|-----------|-----|-----------------------|--------|
| `openai_compatible` (по умолчанию) | OpenAI Chat Completions (`/v1/chat/completions`) | `http://127.0.0.1:9931` | **проверено** (llama.cpp) |
| `deepseek` | OpenAI-совместимый | `https://api.deepseek.com` | **проверено** |
| `openai` | OpenAI Chat Completions | `https://api.openai.com` | реализовано, не проверено вживую |
| `anthropic` | Claude Messages API (`/v1/messages`) | `https://api.anthropic.com` | реализовано, не проверено вживую |

> Проект изначально разрабатывался исключительно под локальный инференс.
> Отлаженные и проверенные пути — **llama.cpp** (`openai_compatible`) и
> **DeepSeek**. Поддержка `openai` и `anthropic` написана по документации их
> API (включая нативный thinking-контроль и reasoning-поля) и покрыта
> юнит-проверками сборки запросов, но **не прогонялась против живых API** —
> если встретите несовместимость, это ожидаемое состояние, а не баг.

Нюансы по провайдерам:

- **openai_compatible / deepseek** — единый OpenAI-формат; thinking
  передаётся через `chat_template_kwargs` (llama.cpp) или нативным
  параметром (DeepSeek `R1`).
- **openai** — параметры `top_p`/`top_k`/`min_p` и «penalty»-поля не
  поддерживаются reasoning-моделями (`o1`, `o3`, `o4`, `gpt-5…`) и
  автоматически не отправляются; thinking-модели думают сами, переключателя
  нет.
- **anthropic** — используется нативный `/v1/messages` (system выносится в
  отдельное поле, `max_tokens` обязателен); thinking-параметры (`thinking.type`,
  `thinking_budget`) вычисляются из настроек слота и не показываются в UI —
  в Claude их нельзя задать произвольно.

## Установка

```powershell
git clone https://github.com/sebaxakerhtc/prompt_forge
cd prompt_forge
pip install -r requirements.txt
```

Endpoint, API-ключ и провайдер задаются в UI (карточка **Connection**) и
сохраняются **по провайдеру**: endpoint/ключ — в `secrets.json` (блок
провайдера), провайдер и слоты моделей — в `config.json` — либо создайте
`secrets.json` сами (шаблон — `secrets.example.json`):

```json
{
  "openai_compatible": {
    "endpoint": "http://127.0.0.1:9931",
    "api_key": ""
  },
  "deepseek": {
    "endpoint": "https://api.deepseek.com",
    "api_key": "your-key"
  }
}
```

`secrets.json`, `config.json` и `iterations/` исключены из git (`.gitignore`)
и в репозиторий не попадают.

## Быстрый старт

```powershell
python app.py            # -> http://127.0.0.1:8787
```

1. В карточке **Connection** выберите **Provider** (по умолчанию
   `openai_compatible` — ваш локальный llama.cpp) и укажите endpoint (и ключ,
   если нужен) — он сохранится в блок провайдера в `secrets.json`, провайдер
   и модели слотов — в `config.json`. Нажмите **Refresh models**:
   выпадающие списки моделей заполнятся из `/v1/models` (автообновление
   каждые 20 с; при офлайне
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
| `secrets.json` | endpoint + api_key **для каждого провайдера** (gitignored; редактируется в UI) |
| `config.json` | провайдер, слоты моделей **по провайдерам**, параметры, режим, seed, test case, … (gitignored) |
| `prompts/stage1_specialist.txt` | системный промпт этапа 1 |
| `prompts/stage2_auditor.txt` | системный промпт этапа 2 |
| `prompts/stage3_evaluator.txt` | системный промпт этапа 3 |

- Промпты специалистов редактируются прямо в `.txt` (после — перезапуск
  приложения). Если файла нет, используется встроенный вариант из
  `core/prompts_builtin.py` (с предупреждением в консоли).
- Переменные окружения (используются тестами): `PROMPT_FORGE_ENDPOINT`,
  `PROMPT_FORGE_API_KEY` — перекрывают подключение активного провайдера.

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
secrets.json            per-provider endpoint + api_key (gitignored; см. secrets.example.json)
config.json             сохранённые настройки (gitignored)
prompts/
  stage1_specialist.txt системный промпт этапа 1
  stage2_auditor.txt    системный промпт этапа 2
  stage3_evaluator.txt  системный промпт этапа 3
core/
  config.py             dataclass-конфиг + загрузка secrets/промптов
  providers.py          реестр LLM-провайдеров (формат API, дефолты, UI-поля)
  llm_client.py         httpx SSE-клиент (OpenAI + Anthropic), extraction reasoning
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

