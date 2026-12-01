"""Model serialization that works on both pydantic 1 and pydantic 2.

Check for the pydantic 2 method first: pydantic 2 still ships the old `.json()` and
`.dict()` as deprecated shims, so `hasattr(model, "json")` is true on both versions,
and the old `.json(indent=2)` raises TypeError on pydantic 2.

JSON output keeps the pydantic 1 format on both versions: Decimal values are written
as numbers (pydantic 2 would write "445.00" as a string), so reports and MCP replies
look the same whichever pydantic is installed.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, Dict, Optional


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    from pydantic_core import to_jsonable_python  # pydantic 2 only

    return to_jsonable_python(value)


def model_to_json(model: Any, indent: Optional[int] = None) -> str:
    if hasattr(model, "model_dump"):  # pydantic 2
        return json.dumps(model.model_dump(), default=_json_default, indent=indent)
    return model.json(indent=indent)  # pydantic 1


def model_to_dict(model: Any) -> Dict[str, Any]:
    if hasattr(model, "model_dump"):  # pydantic 2
        return model.model_dump()
    return model.dict()  # pydantic 1
