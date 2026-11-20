"""Hierarchical lexical scope and coroutine-safe workflow $state store."""

from __future__ import annotations

import asyncio
import copy
from typing import Any
from playwright.async_api import Locator

from geefox_actuator.models.ir import FieldSchema, StateSlotDef


class StateStore:
    """Coroutine-safe workflow state ($state) supporting set, append, and deduplicated upsert."""

    def __init__(self, schema: list[StateSlotDef] | None = None) -> None:
        self._lock = asyncio.Lock()
        self._data: dict[str, Any] = {"items": []}
        for slot in schema or []:
            if slot.initialValue is not None:
                self._data[slot.name] = copy.deepcopy(slot.initialValue)
            elif slot.type == "array":
                self._data[slot.name] = []
            elif slot.type == "object":
                self._data[slot.name] = {}
            elif slot.type == "number":
                self._data[slot.name] = 0
            elif slot.type == "boolean":
                self._data[slot.name] = False
            else:
                self._data[slot.name] = ""

    async def set_value(self, key: str, value: Any) -> Any:
        async with self._lock:
            self._data[key] = copy.deepcopy(value)
            return self._data[key]

    async def append_value(self, key: str, value: Any) -> int:
        async with self._lock:
            bucket = self._data.get(key)
            if not isinstance(bucket, list):
                bucket = []
                self._data[key] = bucket
            if isinstance(value, list):
                bucket.extend(copy.deepcopy(value))
            elif value is not None:
                bucket.append(copy.deepcopy(value))
            return len(bucket)

    async def upsert_value(self, key: str, value: Any, dedupe_key: str = "") -> int:
        async with self._lock:
            bucket = self._data.get(key)
            if not isinstance(bucket, list):
                bucket = []
                self._data[key] = bucket

            incoming = value if isinstance(value, list) else ([value] if value is not None else [])
            if not dedupe_key:
                bucket.extend(copy.deepcopy(incoming))
                return len(bucket)

            index_by_key: dict[Any, int] = {}
            for idx, existing in enumerate(bucket):
                if isinstance(existing, dict) and dedupe_key in existing and existing[dedupe_key] not in (None, ""):
                    index_by_key[existing[dedupe_key]] = idx

            for row in incoming:
                row_copy = copy.deepcopy(row)
                if isinstance(row_copy, dict) and dedupe_key in row_copy and row_copy[dedupe_key] not in (None, ""):
                    k = row_copy[dedupe_key]
                    if k in index_by_key:
                        bucket[index_by_key[k]] = {**bucket[index_by_key[k]], **row_copy}
                    else:
                        index_by_key[k] = len(bucket)
                        bucket.append(row_copy)
                else:
                    bucket.append(row_copy)
            return len(bucket)

    def snapshot(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)

    @property
    def raw(self) -> dict[str, Any]:
        return self._data


class ExecutionScope:
    """Lexical execution environment supporting nested loops, tab scopes, and catch blocks."""

    def __init__(
        self,
        inputs: dict[str, Any] | None = None,
        input_schema: list[FieldSchema] | None = None,
        state_store: StateStore | None = None,
        parent: ExecutionScope | None = None,
        local_bindings: dict[str, Any] | None = None,
        loop_element: Locator | None = None,
    ) -> None:
        self.parent = parent
        self.state_store = state_store or (parent.state_store if parent else StateStore())
        self._loop_element = loop_element if loop_element is not None else (parent.loop_element if parent else None)

        if parent is None:
            resolved_inputs: dict[str, Any] = {}
            for field in input_schema or []:
                if field.default is not None:
                    resolved_inputs[field.name] = copy.deepcopy(field.default)
            if inputs:
                resolved_inputs.update(copy.deepcopy(inputs))
            self._inputs = resolved_inputs
        else:
            self._inputs = parent._inputs

        self._locals: dict[str, Any] = dict(local_bindings or {})

    @property
    def loop_element(self) -> Locator | None:
        return self._loop_element

    def fork(
        self,
        bindings: dict[str, Any] | None = None,
        loop_element: Locator | None = None,
    ) -> ExecutionScope:
        return ExecutionScope(
            state_store=self.state_store,
            parent=self,
            local_bindings=bindings,
            loop_element=loop_element,
        )

    def set_output(self, slug: str, node_id: str, value: Any) -> None:
        self._locals[slug] = value
        self._locals[node_id] = value

    def copy_for_replay(self) -> ExecutionScope:
        bindings = copy.deepcopy(self.to_eval_dict())
        inputs = bindings.pop("$input")
        state_store = StateStore()
        state_store.raw.clear()
        state_store.raw.update(bindings.pop("$state"))
        bindings.pop("input")
        bindings.pop("state")
        return ExecutionScope(
            inputs=inputs, state_store=state_store, local_bindings=bindings, loop_element=self.loop_element
        )

    def to_eval_dict(self) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        chain: list[ExecutionScope] = []
        cur: ExecutionScope | None = self
        while cur is not None:
            chain.append(cur)
            cur = cur.parent
        for frame in reversed(chain):
            merged.update(frame._locals)
        merged["$input"] = self._inputs
        merged["input"] = self._inputs
        merged["$state"] = self.state_store.raw
        merged["state"] = self.state_store.raw
        return merged
