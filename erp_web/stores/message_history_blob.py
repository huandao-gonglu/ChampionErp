"""只在 SQLite BLOB 边界无损压缩消息，原生 JSON 可直接读取。"""

import gzip
import zlib


class InvalidMessageHistoryBlob(ValueError):
    """压缩的消息历史损坏。"""


def pack_message_history(data: bytes) -> bytes:
    if len(data) < 4096:
        return data
    compressed = gzip.compress(data, compresslevel=1, mtime=0)
    return compressed if len(compressed) < len(data) else data


def unpack_message_history(data: bytes | bytearray | memoryview) -> bytes:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise InvalidMessageHistoryBlob("消息历史必须是 SQLite BLOB。")
    data = bytes(data)
    if not data.startswith(b"\x1f\x8b"):
        return data
    try:
        return gzip.decompress(data)
    except (OSError, EOFError, zlib.error) as exc:
        raise InvalidMessageHistoryBlob("无法解压已保存的消息历史。") from exc
