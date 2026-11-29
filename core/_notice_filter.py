# -*- coding: utf-8 -*-
"""Stdlib-only startup guards for QFluentWidgets import side effects."""
import builtins
import importlib.abc
import importlib.util
import sys

_IMAGE_UTILS_MOD = "qfluentwidgets.common.image_utils"


class _MissingColorthiefLoader(importlib.abc.Loader):
    def create_module(self, spec):
        return None

    def exec_module(self, module):
        raise ModuleNotFoundError("No module named 'colorthief'", name="colorthief")


class _DeadAcrylicImageUtilsBlocker(importlib.abc.MetaPathFinder):
    """Short-circuit ``qfluentwidgets.common.image_utils`` when ``colorthief`` is absent."""

    _acggr_dead_acrylic_blocker = True

    def __init__(self):
        self._has_colorthief = None

    def find_spec(self, fullname, path, target=None):
        if fullname != _IMAGE_UTILS_MOD:
            return None
        if self._has_colorthief is None:
            self._has_colorthief = importlib.util.find_spec("colorthief") is not None
        if self._has_colorthief:
            return None
        return importlib.util.spec_from_loader(fullname, _MissingColorthiefLoader())


def _install_dead_acrylic_blocker():
    if any(getattr(finder, "_acggr_dead_acrylic_blocker", False) for finder in sys.meta_path):
        return
    sys.meta_path.insert(0, _DeadAcrylicImageUtilsBlocker())


def install_qfluentwidgets_notice_filter():
    """Drop the QFluentWidgets Pro notice and skip dead numpy acrylic import."""
    _install_dead_acrylic_blocker()

    current_print = builtins.print
    if getattr(current_print, "_acggr_qfluent_notice_filter", False):
        return

    def filtered_print(*args, **kwargs):
        output = kwargs.get("file")
        if output is None or output is sys.stdout:
            sep = kwargs.get("sep")
            if sep is None:
                sep = " "
            text = sep.join(str(arg) for arg in args)
            if "QFluentWidgets Pro is now released" in text and "qfluentwidgets.com/pages/pro" in text:
                return
        return current_print(*args, **kwargs)

    filtered_print._acggr_qfluent_notice_filter = True
    builtins.print = filtered_print
