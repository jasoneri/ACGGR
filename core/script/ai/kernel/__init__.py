import importlib
import sys

_EXPORTS = {
    "OpenAiCompatClient": ("core.script.ai.kernel.openai_client", "OpenAiCompatClient"),
    "extract_json_object": ("core.script.ai.kernel.openai_client", "extract_json_object"),
    "AiProvider": ("core.script.ai.kernel.provider", "AiProvider"),
    "AiProviderConfigSession": ("core.script.ai.kernel.provider", "AiProviderConfigSession"),
    "AiProviderConfigState": ("core.script.ai.kernel.provider", "AiProviderConfigState"),
    "AiProviderMgr": ("core.script.ai.kernel.provider", "AiProviderMgr"),
}

__all__ = [
    "AiProvider",
    "AiProviderConfigSession",
    "AiProviderConfigState",
    "AiProviderMgr",
    "OpenAiCompatClient",
    "extract_json_object",
]


class _LazyOpenAiCompatClientMeta(type):
    def _real_cls(cls):
        mod = importlib.import_module("core.script.ai.kernel.openai_client")
        real = mod.OpenAiCompatClient
        globals()["OpenAiCompatClient"] = real
        return real

    def __call__(cls, *args, **kwargs):
        return cls._real_cls()(*args, **kwargs)

    def __getattr__(cls, attr):
        return getattr(cls._real_cls(), attr)

    def __instancecheck__(cls, instance):
        return isinstance(instance, cls._real_cls())

    def __subclasscheck__(cls, subclass):
        return issubclass(subclass, cls._real_cls())


class _LazyOpenAiCompatClient(metaclass=_LazyOpenAiCompatClientMeta):
    """Deferred proxy for ``OpenAiCompatClient`` until first use."""


def __getattr__(name: str):
    if name == "OpenAiCompatClient" and "core.script.ai.kernel.openai_client" not in sys.modules:
        return _LazyOpenAiCompatClient
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    value = getattr(importlib.import_module(module_name), attr_name)
    globals()[name] = value
    return value
