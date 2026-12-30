"""Answer generation without Qt, UI state or persistence side effects."""

import threading

from .providers import ProviderRegistry, connection_identity


class AnswerService:
    def __init__(self, registry=None):
        self.registry = registry or ProviderRegistry()
        self._provider = None
        self._identity = None
        self._lock = threading.Lock()
        self._revision = 0

    def reset(self):
        with self._lock:
            self._provider = None
            self._identity = None
            self._revision += 1

    def answer(self, settings, question, history=()):
        identity = connection_identity(settings), settings.get("max_tokens"), settings.get("openai_reasoning")
        with self._lock:
            provider = self._provider if self._identity == identity else None
            revision = self._revision
        if provider is None:
            provider = self.registry.create(settings)
            provider.check_ready()
            with self._lock:
                # Reset never waits for a network request on the UI thread.
                if revision == self._revision:
                    self._provider, self._identity = provider, identity
        return provider.complete(question, history)

    def generate(self, settings, question, history=(), *, token):
        # A request owns an immutable provider snapshot. Cancellation also covers
        # initial connection/header wait, so do not precede it with a sync GET.
        provider = self.registry.create(settings)
        generate = (getattr(provider, "generate_spoken", provider.generate)
                    if settings.get("_dialogue_expressive") else provider.generate)
        yield from generate(question, history, token=token)
