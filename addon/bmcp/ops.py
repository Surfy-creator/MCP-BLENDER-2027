# SPDX-License-Identifier: GPL-3.0-or-later
"""Operations run on Blender's main thread. Each takes the args dict, returns JSON-able data."""

import bpy


def ping(args, server):
    return {"blender": bpy.app.version_string, "executed": server.executed}


OPS = {"ping": ping}


def run(op, args, server):
    fn = OPS.get(op)
    if fn is None:
        raise KeyError(f"unknown op {op!r}; ops: {', '.join(OPS)}")
    return fn(args, server)
