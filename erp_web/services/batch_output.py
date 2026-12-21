"""批量工具按实际 UTF-8 JSON 字节数选择需要分页或改为摘要的项。"""

from collections.abc import Callable
import json
from typing import TypeVar

from pydantic import BaseModel


Item = TypeVar("Item", bound=BaseModel)


def json_bytes(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"))


def shrink_largest(items: list[Item], excess: int, project: Callable[[Item], Item]) -> int:
    """仅替换能节省空间的项，保留原顺序和计数。按差值扣减，避免每改一项重编码整批。"""
    if excess <= 0:
        return excess
    savings = []
    for index, item in enumerate(items):
        smaller = project(item)
        if smaller is item:
            continue
        saved = json_bytes(item.model_dump(mode="json")) - json_bytes(smaller.model_dump(mode="json"))
        if saved > 0:
            savings.append((saved, index, smaller))
    for saved, index, smaller in sorted(savings, key=lambda row: -row[0]):
        items[index] = smaller
        excess -= saved
        if excess <= 0:
            break
    return excess
