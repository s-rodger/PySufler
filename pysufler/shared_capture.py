"""One physical MIC/WASAPI input, two explicitly subscribed consumers."""
import threading
import time

from .audio import AudioCapture, SAMPLE_RATE


def enabled(settings):
    return {key for key, flag in (("mic", "mic_enabled"), ("sys", "system_audio_enabled"))
            if settings.get(flag, key == "mic")}


class SharedCapture(AudioCapture):
    """The SessionController sees only its STT subscription, including its limit.

    The physical capture owns PortAudio. Changing either subscription leaves
    the other running. No disk I/O or STT request runs in a device callback.
    """

    def __init__(self, on_status, devices=None):
        super().__init__(on_status)
        self.devices = devices or AudioCapture(on_status)
        self.devices.tap = self._distribute
        self._switch = threading.RLock()
        self._delivery = threading.Lock()
        self._assistant = set()
        self._assistant_application = None
        self._writer = None

    def _distribute(self, source, samples, end):
        with self._delivery:
            if self._writer is not None:
                self._writer.accept(source, samples, end)
            if source not in self._assistant or self.stop_event.is_set() or self.limit_reached:
                return
            if source == "sys" and self._origin is not None:
                # A reader already serving the disk recorder can deliver a
                # buffered block from before the user opted into live STT.
                allowed = int((end - self._origin) * SAMPLE_RATE)
                if allowed < 1:
                    return
                samples = samples[-allowed:]
            if source == "mic":
                self._append_mic(samples)
            else:
                self._append_sys(samples, end)

    def _set_devices(self, settings, sources, *, require_all, application=None):
        device = self.devices
        if not sources:
            device.close()
            return "Готово"
        if not device.running:
            result = device.start({**settings, "_application_audio": application, "mic_enabled": "mic" in sources,
                                   "system_audio_enabled": "sys" in sources}, threading.Event())
            if require_all and "sys" in sources and not device.system_audio_active:
                device.close()
                raise RuntimeError("Не удалось открыть SYS. Проверьте устройство вывода.")
            return result
        if ("sys" in sources and device.system_audio_active
                and getattr(device, "application_source", None) != application):
            raise RuntimeError("Завершите текущий захват SYS перед выбором другого источника.")
        # Open missing inputs before releasing others. Roll back only new ones.
        new_mic = "mic" in sources and device.stream is None
        new_sys = "sys" in sources and not device.system_audio_active
        try:
            if new_mic:
                device._open_mic()
            if new_sys:
                if device.system_stream is not None or getattr(device, "application_source", None):
                    device._close_system_audio()
                if application:
                    device.start_system_audio(application)
                    if not device.system_audio_active:
                        raise RuntimeError("Выбранное приложение завершилось.")
                else:
                    device.start_system_audio()
                    device.system_audio_active = True
        except Exception as exc:
            if new_sys:
                device._close_system_audio()
            if new_mic:
                device._close_mic()
            raise RuntimeError("Проверьте доступность выбранных устройств MIC и SYS.") from exc
        if "mic" not in sources:
            device._close_mic()
        if "sys" not in sources:
            device._close_system_audio()
        return "Слушаю..."

    def start(self, settings, stop_event):
        with self._switch:
            requested = enabled(settings)
            if not requested:
                raise RuntimeError("Выберите MIC или SYS перед записью")
            self._prepare(settings, stop_event)
            archive = self._writer.sources if self._writer else set()
            application = getattr(self._writer, "application", None)
            status = self._set_devices(settings, archive | requested, require_all=False, application=application)
            with self._delivery:
                self._origin = time.monotonic()
                self._assistant = requested
                self._assistant_application = application if "sys" in requested else None
                self.running = True
                self.stream = self.devices.stream if "mic" in requested else None
                self.system_audio_active = "sys" in requested and self.devices.system_audio_active
            return status

    def close(self):
        with self._switch:
            with self._delivery:
                self._assistant = set()
                self._assistant_application = None
                self.running = self.system_audio_active = False
                self.stream = None
                self.stop_event.set()
            self._set_devices(self.settings, self._writer.sources if self._writer else set(), require_all=True,
                              application=getattr(self._writer, "application", None))

    def attach(self, writer, settings):
        with self._switch:
            if self._writer is not None:
                raise RuntimeError("Запись встречи уже идёт")
            application = (getattr(writer, "application", None) if "sys" in writer.sources
                           else self._assistant_application)
            if "sys" in self._assistant and application != self._assistant_application:
                raise RuntimeError("Остановите SYS суфлёра перед выбором другого аудиоисточника.")
            self._set_devices(settings, self._assistant | writer.sources, require_all=True, application=application)
            with self._delivery:
                writer.resume()
                self._writer = writer

    def detach(self):
        with self._switch:
            with self._delivery:
                if self._writer is None:
                    return
                writer, self._writer = self._writer, None
                writer.pause()
            if self._assistant_application and not self.devices.system_audio_active:
                with self._delivery:
                    self._assistant.discard("sys")
                    self._assistant_application = None
                    self.system_audio_active = False
            self._set_devices(self.settings, self._assistant, require_all=False, application=self._assistant_application)
