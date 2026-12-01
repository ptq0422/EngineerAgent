"""Persistent user-variable memory for the local workbench."""

import asyncio
from pathlib import Path
from typing import Literal
from uuid import UUID

from openjiuwen.core.foundation.store.kv.shelve_store import ShelveStore
from openjiuwen.core.memory.manage.index.variable_manager import VariableManager
from openjiuwen.core.memory.manage.mem_model.memory_unit import MemoryType, VariableUnit

Unit = Literal["mm", "cm", "m", "in", "ft"]
UNITS = {"mm": ("毫米", 4), "cm": ("厘米", 5), "m": ("米", 6), "in": ("英寸", 1), "ft": ("英尺", 2)}
SCOPE = "engineer"
KEY = "drawing_unit"
TEMPLATE_KEY = "cad_template"
OUTPUT_KEY = "output_folder"
_lock = asyncio.Lock()
_memory = None


def _manager():
    global _memory
    if _memory is None:
        location = Path(__file__).resolve().parent / ".data" / "memory" / "preferences"
        _memory = VariableManager(ShelveStore(str(location)), b"")
    return _memory


async def _read(user: UUID, key: str) -> str | None:
    async with _lock:
        stored = await _manager().query_variable(user.hex, SCOPE, key)
    return stored.get(key) or None


async def _save(user: UUID, key: str, value: str) -> None:
    async with _lock:
        await _manager().add_memories(user.hex, SCOPE, {
            MemoryType.VARIABLE.value: [VariableUnit(variable_name=key, variable_mem=value)],
        })


async def drawing_unit(user: UUID) -> Unit | None:
    return await _read(user, KEY)


async def remember_unit(user: UUID, unit: Unit) -> None:
    await _save(user, KEY, unit)


async def cad_template(user: UUID) -> str | None:
    return await _read(user, TEMPLATE_KEY)


async def remember_template(user: UUID, name: str) -> None:
    await _save(user, TEMPLATE_KEY, name)


async def output_folder(user: UUID) -> str | None:
    return await _read(user, OUTPUT_KEY)


async def remember_output_folder(user: UUID, path: str) -> None:
    await _save(user, OUTPUT_KEY, path)
