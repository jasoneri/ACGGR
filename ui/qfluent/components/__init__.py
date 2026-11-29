#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Component exports, resolved lazily per name.

Importing one component module must not import the whole package: a caller of
``ui.qfluent.components.elided_card`` pays only that module. Each name below is
resolved from its owner submodule on first access and cached in module globals.
"""
import importlib

#: Owner modules are spelled in full so reachability tooling that scans dotted
#: module strings (``harness/deadcode.py``) can follow them; resolution stays lazy.
_MODULE_SYMBOLS = {
    "ui.qfluent.components.text_componet": ("BgMgr", "TextBrowserWithBg", "TextEditWithBg"),
    "ui.qfluent.components.icons": ("FIXED_LIGHT_SURFACE_ICON", "AcggrIcon"),
    "ui.qfluent.components.flyout_kit": ("CustomFlyout", "CustomTeachingTip", "ExpandButton"),
    "ui.qfluent.components.range_calendar": ("RangeCalendar",),
    "ui.qfluent.components.cust": ("CustEdit", "LinkEdit", "AcceptEdit", "FlexImageLabel", "CustomInfoBar", "IndeterminateBarFView"),
    "ui.qfluent.components.badge": ("ClickableIconInfoBadge", "CustomBadge", "CountBadge"),
    "ui.qfluent.components.busy_ring": ("BusyRingHost", "DualBusyRingHost"),
    "ui.qfluent.components.elided_card": ("ElidedBodyLabel", "ElidedCaptionLabel", "ElidedGroupHeaderCardWidget"),
}

_SYMBOL_MODULE = {
    symbol: module_name
    for module_name, symbols in _MODULE_SYMBOLS.items()
    for symbol in symbols
}

__all__ = list(_SYMBOL_MODULE)

#: Resolved from the separate ``updater`` module, which pulls ui + deploy.update.
_lazy = {"UpdaterMessageBox"}


def __getattr__(name):
    if name in _lazy:
        from . import updater
        value = getattr(updater, name)
        globals()[name] = value
        return value
    module_name = _SYMBOL_MODULE.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(module_name)
    value = getattr(module, name)
    globals()[name] = value
    return value
