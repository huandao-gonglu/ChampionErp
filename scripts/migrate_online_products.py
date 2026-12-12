"""停服后备份并升级完整的 v15 业务库到 v18。"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.migrate_research_v18 import migrate as migrate_databases


def migrate(database: Path) -> Path:
    directory = migrate_databases(database.parent, database=database, expected_version=15)
    return directory / database.name


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    args = parser.parse_args()
    print(f"原数据完整备份：{migrate(args.database)}")
