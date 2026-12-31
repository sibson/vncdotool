from __future__ import annotations

import struct
from typing import Callable, assert_type

from mypy.nodes import StrExpr
from mypy.plugin import FunctionContext, Plugin
from mypy.types import Instance, TupleType, Type


def unpacked_type(ctx: FunctionContext) -> Type:
    fmt = ctx.args[0][0] if ctx.args[0] else None
    if not isinstance(fmt, StrExpr):
        return ctx.default_return_type
    try:
        sample = struct.unpack(fmt.value, bytes(struct.calcsize(fmt.value)))
    except struct.error as exc:
        ctx.api.fail(f"struct format {fmt.value!r}: {exc}", ctx.context)
        return ctx.default_return_type
    items: list[Type] = [
        ctx.api.named_generic_type(f"builtins.{type(v).__name__}", []) for v in sample
    ]
    assert isinstance(ctx.default_return_type, Instance)
    return TupleType(items, ctx.default_return_type)


class StructPlugin(Plugin):
    def get_function_hook(self, fullname: str) -> Callable[[FunctionContext], Type] | None:
        if fullname in ("_struct.unpack", "_struct.unpack_from"):
            return unpacked_type
        return None


def plugin(version: str) -> type[Plugin]:
    return StructPlugin


assert_type(struct.unpack("!H16s", bytes(18)), tuple[int, bytes])
