# TinyASR в PySufler 2.9

Код PySufler распространяется по MIT. Встроенный комплект лежит в каталоге `_internal/tinyasr`.

| Компонент | Закреплённая версия | Лицензия и уведомление |
|---|---|---|
| TinyASR DLL для Windows x64 | `dkaraush/tinyasr@c2e03f26442ab2e4b9e14c3919a85eede2f86d84`, C API 10 | Apache 2.0, `TinyASR-APACHE-2.0.txt` |
| TinyASR `en-ru-uk.tzf.gz`, INT4 | `TelegramMessenger/TinyASR@0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239` | Apache 2.0, `TinyASR-weights-APACHE-2.0.txt` |
| Silero VAD `silero_vad.onnx.gz` | Копия из того же закреплённого набора TinyASR | MIT, Copyright © 2020-present Silero Team, `Silero-VAD-MIT.txt` |
| Связанные компоненты Rust | Rust 1.95.0, Windows GNU x64, `59807616e` | `Rust-COPYRIGHT.txt`, `Rust-LICENSE-MIT.txt`, `Rust-LICENSE-APACHE.txt` |

SHA256 `en-ru-uk.tzf.gz` — `5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53`.
SHA256 `silero_vad.onnx.gz` — `4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13`.

В менеджере Preview 2 доступны два дополнительных комплекта, закреплённые на той же ревизии TelegramMessenger/TinyASR. Они используют общий Silero VAD и встроенный C API 10. Установка проверяет SHA256 и открывает сессию для каждого указанного языка перед сохранением комплекта.

| Загружаемая модель Apache 2.0 | Размер, байт | SHA256 |
|---|---:|---|
| `en-es-it-pt.tzf.gz` | 32 201 841 | `7f2dcfcf16abd076769291aff538afa48ae08697c1ec69b90c7b9896f28b2e20` |
| `fr-de.tzf.gz` | 32 274 593 | `bad824503ae2250abab9004e36e863746e540209e01200a2294314e185a6b226` |

DLL собрана с флагами `--features c-api --crate-type cdylib`. Исходные файлы TinyASR не изменялись. `Cargo.lock` не содержит сторонних crates. Для VAD TinyASR использует встроенный код чтения Silero, отдельная библиотека ONNX Runtime для этого пути отсутствует. Импорты DLL ограничены библиотеками Windows. Rust нужен только для сборки.

Источники лицензий и атрибуции: [TinyASR](https://github.com/dkaraush/tinyasr/blob/c2e03f26442ab2e4b9e14c3919a85eede2f86d84/LICENSE), [веса Telegram](https://huggingface.co/TelegramMessenger/TinyASR/blob/0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239/LICENSE), [Silero VAD](https://github.com/snakers4/silero-vad/blob/446da2ad95fc90d67a3b12e12ea3f5410b9b3ec4/LICENSE), [Rust](https://github.com/rust-lang/rust/blob/59807616e/COPYRIGHT). Для обучения TinyASR преимущественно использовался [YODAS v3](https://huggingface.co/datasets/espnet/yodas3). Исходные записи датасета в комплект не входят.

Лицензии остальных компонентов Windows-приложения описаны в [third-party-distribution.md](third-party-distribution.md).

В Preview 3 добавлены синтетические контрольные фразы STT. Русская фраза создана [голосом Denis](https://huggingface.co/rhasspy/piper-voices/blob/b4e358ffcb232591bf73a540e70f7de528e4174a/ru/ru_RU/denis/medium/MODEL_CARD). Карточка указывает набор CC0 и предыдущий голос Lessac. Украинская фраза создана [голосом Lada](https://huggingface.co/rhasspy/piper-voices/tree/main/uk/uk_UA/lada/x_low). Карточка модели указывает [набор Lada](https://github.com/egorsmkv/ukrainian-tts-datasets/tree/main/lada) под Apache 2.0. Движок Piper и голосовые веса устанавливаются отдельно пользователем.
