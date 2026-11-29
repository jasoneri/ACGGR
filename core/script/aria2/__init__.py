"""Aria2 package surface, resolved lazily per exported name.

Importing a single submodule (``core.script.aria2.settings``) must not pull the
engine, RPC client, ``httpx`` or the site layer. Each name in ``__all__`` is
resolved from its owner submodule on first access and cached in module globals.
"""
import importlib

_EXPORTS = {
    "Aria2BinaryBootstrapError": ("bootstrap", "Aria2BinaryBootstrapError"),
    "UnsupportedAria2PlatformError": ("bootstrap", "UnsupportedAria2PlatformError"),
    "ensure_aira2_binary": ("bootstrap", "ensure_aira2_binary"),
    "FROZEN_ARIA2_OPTIONS": ("conf", "FROZEN_ARIA2_OPTIONS"),
    "build_aria2_option_map": ("conf", "build_aria2_option_map"),
    "build_dns_options": ("conf", "build_dns_options"),
    "normalize_proxy": ("conf", "normalize_proxy"),
    "render_aria2_conf": ("conf", "render_aria2_conf"),
    "write_aria2_conf": ("conf", "write_aria2_conf"),
    "AcggrAria2Engine": ("engine", "AcggrAria2Engine"),
    "RuntimeEndpoint": ("engine", "RuntimeEndpoint"),
    "create_managed_rpc_client": ("engine", "create_managed_rpc_client"),
    "ensure_engine": ("engine", "ensure_engine"),
    "get_engine": ("engine", "get_engine"),
    "stop_engine": ("engine", "stop_engine"),
    "Aria2RpcClient": ("rpc", "Aria2RpcClient"),
    "HTTPX_USER_AGENT": ("rpc", "HTTPX_USER_AGENT"),
    "create_aria2_http_client": ("rpc", "create_aria2_http_client"),
    "get_cgs_aria2_section": ("settings", "get_cgs_aria2_section"),
    "get_proxy": ("settings", "get_proxy"),
    "set_proxy": ("settings", "set_proxy"),
}

__all__ = [
    "Aria2BinaryBootstrapError",
    "Aria2RpcClient",
    "AcggrAria2Engine",
    "FROZEN_ARIA2_OPTIONS",
    "HTTPX_USER_AGENT",
    "RuntimeEndpoint",
    "UnsupportedAria2PlatformError",
    "build_aria2_option_map",
    "build_dns_options",
    "create_aria2_http_client",
    "create_managed_rpc_client",
    "ensure_aira2_binary",
    "ensure_engine",
    "get_cgs_aria2_section",
    "get_engine",
    "get_proxy",
    "normalize_proxy",
    "render_aria2_conf",
    "set_proxy",
    "stop_engine",
    "write_aria2_conf",
]


def __getattr__(name):
    try:
        module_name, attr_name = _EXPORTS[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    value = getattr(importlib.import_module(f"{__name__}.{module_name}"), attr_name)
    globals()[name] = value
    return value
