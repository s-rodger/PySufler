# TinyASR как отдельный сервис

Движок закреплён на ревизии `39021c5372df3d311c9968583c60331e03ab097b`. Код, DLL/SO и веса поставляются отдельно от программы. Перед загрузкой сверяйте SHA256 в `deploy.sh`. Архивы моделей и сторонний исходный код получают у авторов. После сборки и распаковки весов обращения к сети для распознавания не нужны.

- [TinyASR, исходники и лицензия](https://github.com/dkaraush/tinyasr/tree/39021c5372df3d311c9968583c60331e03ab097b)
- [Модель en-ru-uk](https://huggingface.co/TelegramMessenger/TinyASR)
- [Open WebUI, протокол STT](https://docs.openwebui.com/features/voice/speech-to-text/)
- [RUAccent, исходники и лицензия](https://github.com/Den4ikAI/ruaccent)

На Linux соберите библиотеку из указанной ревизии командой `cargo build --release --offline --locked --features c-api` после подготовки зависимостей Rust. Запустите `python3 server.py --library /path/libtinyasr.so --model /path/en-ru-uk.tzf --vad /path/silero_vad.onnx`. В Windows укажите путь к отдельно собранному `tinyasr.dll`. Нужен FFmpeg. Сервис слушает loopback. Укажите свободный порт через `--port`, от 1 до 4 потоков через `--threads`. Для Linux `deploy.sh` читает предварительно подготовленный TAR из stdin с каталогом `upstream/`, файлами `server.py`, двумя архивами модели и синтетическим `stt-probe.wav`. Перед включением автозапуска он проверяет контрольные суммы, health, каталог и реальный ответ. Установленный unit управляется командами `systemctl start pysufler-tinyasr.service` и `systemctl stop pysufler-tinyasr.service`.

API поддерживает `GET /health`, `GET /v1/models` и `POST /v1/audio/transcriptions`. Multipart-поля включают `file`, `model=tinyasr-en-ru-uk`, язык `ru`, `en` или `uk` и необязательный `response_format=verbose_json`. Лимиты на вызов составляют 64 МиБ и 15 минут. Один запрос распознаётся за раз. Занятый сервер отвечает 503 и `Retry-After: 2`. API не поддерживает потоковое распознавание, диаризацию и отмену уже начатого вычисления со стороны клиента. STT-клиент PySufler может отменить собственное ожидание.

## Open WebUI

В отдельной тестовой конфигурации откройте «Admin Panel → Settings → Audio → Speech-to-Text», выберите движок OpenAI-compatible («OpenAI»), задайте базовый адрес с окончанием `/v1` и модель `tinyasr-en-ru-uk`. Адрес должен быть доступен **из backend Open WebUI**. На том же Linux-хосте при host networking используйте `http://127.0.0.1:8018/v1`. При стандартной Docker-сети адрес loopback контейнера указывает на сам контейнер. Используйте отдельно согласованную локальную прокладку сети. Публичный доступ к этому сервису без авторизации не предусмотрен. Если тестовый Open WebUI требует непустое поле API Key, используйте локальное тестовое значение, поскольку этот адаптер слушает loopback и не применяет ключ как средство авторизации.

Для отката верните прежние значения движка, URL и модели Whisper в том окружении, где переключали STT. Для Windows можно открыть туннель `ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18018:127.0.0.1:8018 voice-server`. Туннель можно закрыть после проверки.

## RUAccent

Установите RUAccent в отдельном окружении и подготовьте закешированные веса. Запустите `python experiments/ruaccent/server.py --weights /path/to/weights` и используйте `http://127.0.0.1:8020/accent`. Код пакета заявлен под MIT. Проверка условий распространения конкретных весов остаётся отдельной задачей. RUAccent и TinyASR загружаются за пределами Setup и portable PySufler.
