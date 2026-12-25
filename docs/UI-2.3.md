# PySufler 2.0 · этап 2.3

База: `32af978`, ветка `feature/pysufler-2.0`. Принятый React UI сохранён. Логика аудио, STT, LLM, профили и credentials не менялись.

## Единый знак

`assets/brand/pysufler-mark.svg` — векторный оригинал: P, три cyan-полосы, лавандовый основной силуэт и navy-плашка с прозрачными углами. Концепт владельца использован как ориентир; мелкие боковые прорези упрощены для читаемости 16 px. PNG/ICO экспортируются из одного SVG штатным QtSvg, без генеративного перерисовывания референса и без новых runtime-зависимостей.

- [SVG](../assets/brand/pysufler-mark.svg), [PNG 512](../assets/brand/pysufler-512.png).
- PNG 16/24/32/48/64/128/256 рядом с оригиналом; [проверочная полоса двух тем](../assets/brand/sizes-review.png).
- `meeting_helper.ico`: семь PNG/RGBA-кадров 16/24/32/48/64/128/256.
- В sidebar, compact и About используется тот же SVG. QIcon приложения/окна и PE resource EXE используют тот же ICO.
- Системный трей в текущем приложении не предусмотрен; отдельная функциональность трея не добавлялась.

Повторный экспорт: `.venv\Scripts\python.exe tools/build_brand.py`.

## Окно и дизайн-система

Встроенные React-кнопки minimize/maximize удалены. Сохраняются нативная рамка Windows, системное меню, resize, snap, minimize/maximize/close. В HTML остаются только действия приложения: сведения, compact, topmost и тема.

Цвет заголовка задаётся через DWM в соответствии с dark/light/system. Неподдерживаемые атрибуты на старой Windows не мешают запуску: нативное поведение сохраняется. Ползунки используют общую лавандовую шкалу/круглый thumb; connection badges — общие токены состояний. IconButton показывает локальную стилизованную portal-подсказку с aria-describedby вместо белого системного title popup; оставшиеся Qt tooltips также оформлены под тему.

Sidebar получил фирменный wordmark PySufler. Набор из шести основных разделов и пользовательские сценарии сохранены. «О программе» доступно из header в обоих режимах и компактной секцией настроек: версия, source commit и дата сборки. Metadata не читает пользовательские настройки, ключи или endpoints.

## Идентичность Windows

Preview использует `PySufler.Modern.Preview` до создания QApplication. Это отделяет группу preview от установленной v0.1.2. Ярлык получает тот же `System.AppUserModel.ID`, иконку из EXE и рабочий каталог portable. `tools/create_preview_shortcut.ps1` создаёт новый `PySufler 2.0 Preview.lnk`; существующие ярлыки не перезаписывает. Тестовый .lnk повторно прочитан Shell: ID сохранён.

Использованы рекомендации Microsoft: [AppUserModelID](https://learn.microsoft.com/en-us/windows/win32/shell/appids), [темы нативного заголовка](https://learn.microsoft.com/en-us/windows/apps/desktop/modernize/apply-windows-themes).

## Проверки до сборки

- 87 Python-тестов PASS (82 прежних + SVG/ICO/QIcon/metadata/AppID).
- 17 frontend-тестов PASS; TypeScript и production build PASS.
- Нативный Qt/React harness: оба нативных цвета caption, ID процесса, 7 кадров QIcon, отсутствие дублирующих controls, About, обе темы, compact, сохранение split, streaming/cancel/profile isolation, длинный текст/scroll, minimize/maximize/topmost — PASS.
- Реальные MIC/SYS/MIC+SYS: по два коротких цикла PASS; отключённые потоки отсутствуют, SYS захватывает ненулевой тестовый сигнал. Аудио не сохранялось и не отправлялось.
- Реальный Open WebUI streaming → React DOM: PASS на синтетическом вопросе.

Скриншоты исходного UI (синтетические данные): [главное тёмное](screenshots/stage2.3/assistant-dark.png), [светлое](screenshots/stage2.3/assistant-light.png), [compact](screenshots/stage2.3/compact-dark.png), [About](screenshots/stage2.3/about-dark.png).

## Portable и приёмка Windows

Версия ресурса: `2.0.0.23`, experimental stage 2.3. Сборка в отдельный `dist/preview-2.3/PySufler/PySufler.exe`; установленный v0.1.2 не заменяется.

Перед упаковкой на чистой ревизии запустить `python tools/prepare_preview_build.py`: он создаёт только публичный `dist/build-info.json` с версией, commit и UTC-датой. Затем `python -m PyInstaller --noconfirm --distpath dist/preview-2.3 --workpath build/web-2.3 PySufler-web.spec`. Runtime-файлы не следует редактировать во время сборки. Сверка: `python tools/check_frozen_sources.py dist/preview-2.3/PySufler/PySufler.exe`.

Runtime зафиксирован в `d21417648115`. В итоговом EXE «О программе» показывает `2.0.0.23 preview`, этот commit и дату сборки `2026-12-25T14:16:27+00:00`. Проверены основной и компактный режимы в обычном графическом сеансе Windows. Запуск выполнен с отдельным синтетическим профилем, выключенными MIC/SYS и сокращённым PATH без Python/Node/Qt из окружения разработки.

Сверка frozen: 19 Python-модулей и 3 frontend-файла совпадают с исходниками; все семь PE-кадров иконки совпадают с ICO. Новый отдельный desktop-ярлык создан, использует иконку EXE и `PySufler.Modern.Preview`. Закрепление проверено системным меню «Открепить от панели задач»; на настоящем полноэкранном снимке панели задач виден новый P-значок вместо Python. Старый ярлык и установленный EXE v0.1.2 не заменялись.

Локальные снимки в игнорируемом `dist/qa-stage23`:

- `portable-main.png`, `portable-compact.png`, `portable-about.png` — итоговый EXE;
- `desktop-shortcut-large.png` — ярлык в папке рабочего стола Проводника (не снимок обоев);
- `pinned-menu-screenshot1.png` — подтверждение закрепления;
- `windows-taskbar.png` — настоящий полноэкранный снимок со значком панели задач, сделанный штатными «Ножницами».

Системные снимки содержат личное окружение владельца и остаются только локально: они не включены в Git и portable. В публичной документации используются только синтетические снимки UI. Штатный диалог сохранения «Ножниц» не принимал автоматизированный клик; оригинал снимка взят из его штатного автосохранения без редактирования изображения.

Security scan всех 124 отслеживаемых файлов: PASS; проверка frontend на действующие credentials: PASS. Действующие ключи не обнаружены в 3144 файлах portable. README-preview и MIT LICENSE включены в portable, пользовательские настройки/история/логи и системные снимки исключены.

Архив: `dist/PySufler-2.0-stage2.3-experimental-portable.zip`, 295149422 байта, 3144 файла. ZIP CRC проверен; SHA256:

```text
ae370be1c0538307c3e4af9d025c9874adff269876879135fd4ca1d1e69d3d01
```

Рядом сохранён файл `.sha256`. Итоговая фиксация приёмки меняет только этот документ; runtime-коммит в About и сборке остаётся `d21417648115`.

STT оставлен без изменений: подтверждение полного аудио→Whisper→AI зависит от отдельно работающего Whisper, в этапе 2.2 inference был BLOCKED (`loaded=false`/timeout). Это не исправлялось брендингом. Отдельная чистая Windows VM не проверена. Push и публикация не выполняются.
