"""Executors for Category 6: Data Transform, High-Freedom Script, and Standard Output (`data.transform`, `code.script`, `output.emit`)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import httpx
import jmespath

from geefox_actuator.browser.session import BrowserSession
from geefox_actuator.engine.resolver import resolve_kv_pairs, resolve_value
from geefox_actuator.engine.scope import ExecutionScope
from geefox_actuator.models.ir import GFlowNode


def _unwrap_items_if_envelope(val: Any) -> Any:
    """Unwrap `{items: [...], count: N}` produced by `extract.structured` when passed directly to list sinks."""
    if isinstance(val, dict) and isinstance(val.get("items"), list) and set(val.keys()) <= {"items", "count"}:
        return val["items"]
    return val


async def exec_data_transform(
    node: GFlowNode,
    session: BrowserSession,
    scope: ExecutionScope,
) -> dict[str, Any]:
    cfg = node.config
    op = str(resolve_value(cfg.get("operation", "upsertState"), scope) or "upsertState")
    state_key = str(resolve_value(cfg.get("stateKey", "items"), scope) or "items").strip()
    dedupe_key = str(resolve_value(cfg.get("dedupeKey", ""), scope) or "").strip()

    if op == "composeObject":
        composed = resolve_kv_pairs(cfg.get("fields", []), scope)
        return {"value": composed, "totalInState": len(scope.state_store.raw.get(state_key, [])) if isinstance(scope.state_store.raw.get(state_key), list) else 0}

    raw_in = resolve_value(cfg.get("inputValue"), scope)
    unwrapped = _unwrap_items_if_envelope(raw_in)

    if op == "jmespath":
        expr = str(resolve_value(cfg.get("expression", ""), scope) or "").strip()
        projected = jmespath.search(expr, unwrapped) if expr and unwrapped is not None else unwrapped
        return {"value": projected, "totalInState": 0}

    if op == "setState":
        saved = await scope.state_store.set_value(state_key, unwrapped)
        total = len(saved) if isinstance(saved, list) else 1
        return {"value": saved, "totalInState": total}

    if op == "appendState":
        total = await scope.state_store.append_value(state_key, unwrapped)
        return {"value": unwrapped, "totalInState": total}

    # Default: upsertState
    total = await scope.state_store.upsert_value(state_key, unwrapped, dedupe_key=dedupe_key)
    return {"value": unwrapped, "totalInState": total}


@dataclass
class StepScriptContext:
    """Rich context injected into `code.script` (`playwrightPython` mode)."""

    page: Any
    context: Any
    args: dict[str, Any]
    vars: dict[str, Any]
    state: Any
    session: BrowserSession


async def exec_code_script(
    node: GFlowNode,
    session: BrowserSession,
    scope: ExecutionScope,
) -> Any:
    page = await session.ensure_started()
    cfg = node.config
    runtime = str(resolve_value(cfg.get("runtime", "browserJs"), scope) or "browserJs")
    code = str(cfg.get("code") or "").strip()
    bound_args = resolve_kv_pairs(cfg.get("args", []), scope)

    if not code:
        return None

    if runtime == "browserJs":
        # Support arrow/function expressions `async ({ args }) => ...` as well as plain body `return ...;`
        stripped = code.lstrip()
        if stripped.startswith(("async ", "(", "function")):
            wrapper = f"""async (__payload) => {{
                const fn = ({code});
                return await fn(__payload);
            }}"""
            return await page.evaluate(wrapper, {"args": bound_args, **bound_args})

        wrapper = f"""async (__payload) => {{
            const args = __payload.args;
            {code}
        }}"""
        return await page.evaluate(wrapper, {"args": bound_args})

    # playwrightPython mode
    script_globals: dict[str, Any] = {"__builtins__": __builtins__}
    exec(code, script_globals)  # noqa: S102 - intentional user/author script node in local actuator
    ctx = StepScriptContext(
        page=page,
        context=page.context,
        args=bound_args,
        vars=scope.to_eval_dict(),
        state=scope.state_store,
        session=session,
    )
    if "run" in script_globals and callable(script_globals["run"]):
        return await script_globals["run"](ctx)
    if "execute" in script_globals and callable(script_globals["execute"]):
        return await script_globals["execute"](page)
    raise ValueError("Python script node must define `async def run(ctx):` (or `async def execute(page):`).")


async def exec_output_emit(
    node: GFlowNode,
    session: BrowserSession,
    scope: ExecutionScope,
    datasets: dict[str, list[Any]],
    preview_limit: int | None = None,
) -> dict[str, Any]:
    cfg = node.config
    raw_src = resolve_value(cfg.get("source"), scope)
    unwrapped = _unwrap_items_if_envelope(raw_src)
    dataset_name = str(resolve_value(cfg.get("datasetName", "default"), scope) or "default").strip()
    if preview_limit is None:
        export_fmt = str(resolve_value(cfg.get("exportFormat", "none"), scope) or "none").strip()
        export_path = str(resolve_value(cfg.get("exportPath", ""), scope) or "").strip()
        webhook_url = str(resolve_value(cfg.get("webhookUrl", ""), scope) or "").strip()
    bucket = datasets.setdefault(dataset_name, [])
    start = len(bucket)
    if isinstance(unwrapped, list):
        records = unwrapped
    elif unwrapped is not None:
        records = [unwrapped]
    else:
        records = []
    if preview_limit is not None:
        records = records[:max(0, preview_limit - start)]
    bucket.extend(records)

    if preview_limit is not None:
        return {"datasetName": dataset_name, "emittedCount": len(records), "exportFile": "", "datasetStart": start}

    export_file = ""
    if export_fmt in ("jsonl", "json", "csv") and bucket:
        art = session.artifacts.export_dataset(bucket, dataset_name=dataset_name, fmt=export_fmt, custom_path=export_path)
        export_file = art["path"]

    if webhook_url and records:
        async with httpx.AsyncClient(timeout=15.0) as client:
            await client.post(
                webhook_url,
                json={"dataset": dataset_name, "count": len(records), "items": records},
            )

    return {
        "datasetName": dataset_name,
        "emittedCount": len(records),
        "datasetStart": start,
        "exportFile": export_file,
    }
