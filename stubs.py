"""A stand-in for aiogram, so the tests can run on a computer that does not have it installed. Test tooling only; the live bot never imports it."""
import sys
import types


class BaseMiddleware:
    pass


_m = types.ModuleType("aiogram")
_m.BaseMiddleware = BaseMiddleware
sys.modules.setdefault("aiogram", _m)
