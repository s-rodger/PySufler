# PySufler 2.0 · этап 2.1

Исходная ревизия: `8abbaf6`, ветка `feature/pysufler-2.0`. Новый интерфейс — экспериментальная версия из исходников, установленный portable v0.1.2 не заменяется.

## Взаимодействие

```mermaid
flowchart LR
    React[React + TypeScript] <-->|JSON DTO / события| Channel[Qt WebChannel]
    Channel <--> Backend[WebBackend · Qt main thread]
    Backend --> Session[SessionController]
    Session --> Audio[AudioCapture · MIC / WASAPI]
    Session --> STT[TranscriptionService]
    Session --> Answers[AnswerService / streaming]
    Backend --> Profiles[ProfileStore / DPAPI]
    Session --> History[HistoryStore · отдельный профиль]
```

Сервисы из этапов 1/2 сохранены. В AudioCapture добавлены явный `mic_enabled` и раздельные RMS MIC/SYS. Если новый флаг отсутствует, действует прежнее правило MIC/MIX. В SessionController добавлена только инъекция писателя истории; прежний GUI продолжает использовать прежнее хранение. Qt-события проходят через сигналы QObject, рабочие потоки не обращаются к виджетам. Устаревшие результаты отсекаются поколением сессии, серийным номером ответа и номером проверки подключения.

`WebBackend` экспортирует только `bootstrap()` и allowlist `dispatch(action, JSON)`. Он формирует публичные DTO, выполняет CRUD профилей, запускает проверки в worker, объединяет частые streaming-события с интервалом 100 мс. `WebWindow` владеет единственными backend/view/channel, сохраняет геометрию и переключает компактный режим без создания другой сессии. Ввод ключа осуществляется нативным Password-диалогом Python; даже DPAPI-blob не передаётся в renderer. URL очищаются от userinfo/query/fragment в DTO.

React использует только события и команды, без прямых HTTP-запросов. WebEngine работает с непостоянным профилем, отключёнными localStorage/cookies и remote access. CSP запрещает connect/frame/object; interceptor разрешает только локальную папку frontend/dist и Qt-ресурсы. Вопрос, история и ответ отображаются как текст, без HTML-интерпретации. Изоляция renderer не заменяет доверие к установленным локальным файлам и Python-процессу.

## Дизайн-система

- Системная типографика Segoe UI Variable / Segoe UI, без поставляемых шрифтов.
- Графитовые поверхности, умеренный лавандовый акцент, отдельные зелёный/красный состояния.
- CSS custom properties задают тёмную/светлую темы; системная следует prefers-color-scheme.
- Базовые отступы 4/8/12/16/24 px, радиусы controls 8–9, cards 11–14, dialogs 16.
- Lucide — локальные SVG, без emoji и внешних icon fonts.
- Видимый focus, клавиатурные dropdown/confirm, reduced-motion, тонкие скроллбары.
- Проверен контраст базовых сочетаний: основной белый текст кнопки на #6269d6 — 4.66:1; вторичный текст #9ca1af на карточке — 6.53:1; малозаметные подписи осветлены до #8b93a5 (5.47:1 на карточке).
- На узком окне sidebar сворачивается, формы переходят в одну колонку; длинные поля прокручиваются, model ID получает tooltip.

MCP/TTS впоследствии подключаются новыми backend-командами/сервисами и маршрутами React. Пустых пунктов меню для них нет.

## Файлы

```text
meeting_helper_web_gui.py        новый entry point / --classic
pysufler/
  web_window.py                 локальный WebEngine host
  web_backend.py                allowlisted Qt bridge
  history.py                    opt-in JSONL по профилям
  diagnostics.py                технические метрики без содержимого
  audio.py, session.py          минимальные совместимые расширения
frontend/
  package.json, package-lock.json
  vite.config.ts, tsconfig.json, index.html
  src/{App,components,Workspace.test}.tsx
  src/{bridge,useNative,types,test-setup}.ts
  src/styles.css, main.tsx
test_web_ui.py                  bridge/privacy/history regression
tools/check_web_ui.py           реальная Qt + React регрессия / PNG
PySufler-web.spec               отдельная будущая сборка
```

Frontend/dist и node_modules не хранятся в Git. Новый onedir при необходимости собирать в отдельное место, не поверх проверенного portable: сначала npm build, затем `python -m PyInstaller --distpath dist/web-preview --workpath build/web-preview PySufler-web.spec`. Сама portable-сборка нового UI на этом этапе не выполнялась.

## Проверки

Базовые 60 тестов прошли до изменений. После добавления bridge/history/privacy-проверок — 75 Python-тестов. Frontend: 9 Testing Library/Vitest сценариев, strict TypeScript и production build. Нативный harness проверяет шесть экранов, темы, компактный режим, отсутствие горизонтального переполнения, streaming, отмену активного запроса и смену профиля во время генерации. Его ответы синтетические: это UI/integration-тест, а не проверка сети. Штатный Start launcher открыл одно окно через pythonw на временном профиле, повторный запуск сообщил «already running». Тестовое окно закрыто штатно, без force-kill.

Проверена чистая установка frontend через `npm ci` из lockfile. Vite 7.3.8, Vitest 4.1.12 и jsdom 31.3.0 закреплены после исправления первоначальных замечаний npm audit; итоговая проверка не обнаружила известных уязвимостей. Это состояние базы audit на момент проверки, а не гарантия отсутствия будущих проблем.

Отдельно на настоящих устройствах выполнено по два цикла MIC-only, SYS-only, MIC+SYS. Отключённые потоки отсутствуют. Для SYS проигрывался короткий синусоидальный тестовый тон: ненулевые PCM и RMS подтверждены. Аудио не сохранялось и не отправлялось в STT. Сетевой запрос к настроенному Open WebUI отдельно проверен через реальный AnswerService, а затем через React → WebChannel → Python → Open WebUI → DOM; ответ появился, ошибок нет. Пользовательские адреса/ключи и содержимое ответа не включены в отчёт.

| Подключение | Реальная проверка на этом этапе |
|---|---|
| Open WebUI | streaming / отображение ответа PASS |
| Ollama | прежняя реализация сохранена, протокол покрыт тестами; повторный сетевой тест не выполнялся |
| OpenAI-compatible отдельно | BLOCKED: отдельный endpoint не настроен |
| Корпоративный AI | BLOCKED: профиль/доступ не предоставлены |
| RustingStrata | BLOCKED: профиль/доступ не предоставлены |
| Whisper | BLOCKED: синтетический речевой WAV не дал результата за 75 с в нативном тесте; отдельный POST завершился ReadTimeout через 20 с. Сервис не меняли; отображение финального STT проверено через подставной синтетический результат |

Qt_SCALE_FACTOR 1.25 / 1.5 / 2.0 проверены на настоящем Qt/Chromium: шесть страниц и compact, горизонтального переполнения нет. 100% — обычный нативный harness. Это моделирование масштаба, а не изменение настройки DPI Windows; смена DPI между мониторами и ручная проверка физического экрана остаются на приёмку.

Длинные вопрос и ответ (более 20 тысяч символов), длинный model ID и длинная ошибка проверяются в настоящем renderer: текст полный, обе панели прокручиваются, баннер ошибки ограничен по высоте. Проверка реального Whisper использовала только короткий английский текст, синтезированный штатным Windows SAPI; микрофонный разговор не отправлялся.

## Ресурсы

Один последовательный замер на текущем компьютере, одинаковые пустые временные профили, без AI/STT. От первой строки процесса до show + 150 мс для classic и до готовности React/WebChannel для web; учтены Python imports, но не старт ОС-интерпретатора до исполнения скрипта. RAM — Working Set всех потомков launcher через Win32_Process спустя 2 секунды после готовности; разделяемые страницы суммируются, это не private/unique memory. Это ориентир, не статистический benchmark.

| UI | До готовности | Working Set дерева | Процессов |
|---|---:|---:|---:|
| Classic | 9.629 с | 216.2 MiB | 2 |
| React / WebEngine | 11.334 с | 428.8 MiB | 4 |

Разница около +1.7 с и +213 MiB. В последующих прогретых нативных UI-прогонах React становился готов примерно за 2.1–2.2 с после импортов; эти значения нельзя напрямую сравнивать с полной строкой benchmark. WebEngine тяжелее QWidget; старый GUI остаётся доступен как резервный вариант. Рекомендуется измерять повторно на целевой машине перед решением о новой portable-сборке.

## Демонстрации

Все новые PNG используют временные синтетические данные и loopback localhost-адреса, без реальных ключей/разговоров. Скриншоты снимаются с Qt-окна, не являются нарисованными макетами.

- [Помощник, тёмный](screenshots/assistant-dark.png)
- [Профили](screenshots/profiles-dark.png)
- [STT и аудио](screenshots/audio-dark.png)
- [История](screenshots/history-dark.png)
- [Настройки](screenshots/settings-dark.png)
- [Диагностика](screenshots/diagnostics-dark.png)
- [Светлая тема](screenshots/assistant-light.png)
- [Компактный тёмный](screenshots/compact-dark.png)
- [Компактный светлый](screenshots/compact-light.png)

## Ограничения

Не проводились clean-Windows/portable/WebEngine distribution-тесты; установленный EXE v0.1.2 не менялся. Запуск Chromium внутри ограниченного tool sandbox прерывался до загрузки страницы; обычные нативные прогоны работали, отключение sandbox в приложении не добавлялось. Проверки ширины/DOM не заменяют окончательную ручную оценку типографики, screen reader, нескольких мониторов и всех сочетаний GPU/драйверов.

Не добавлены MCP/TTS, автопоиск и голосовая генерация. Старые файлы истории не импортируются. Встроенный Hotkey desktop — Ctrl+Enter/Esc/Ctrl+,; прежний global HOTKEY относится к CLI. Сервисы могут сохранять данные на своей стороне; домашние и рабочие профили нужно настраивать осознанно. Проект не запрещает человеку вручную скопировать текст в другой профиль.
