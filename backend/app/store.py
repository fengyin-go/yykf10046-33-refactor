"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class Store:
    """业务模块记录与内部台账的持久化。

    业务模块记录放在 modules 表，模块清单与概览统计只读它；
    统一版本解析回执、对照运行等内部台账放在 internal_buckets 表，
    不进入模块清单，也不参与概览统计。
    """

    INTERNAL_BUCKETS = ("resolution", "comparison_run")

    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS internal_buckets "
                "(name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO internal_buckets VALUES (?,?)",
                [(name, "[]") for name in self.INTERNAL_BUCKETS],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def _table(self, name):
        return "internal_buckets" if name in self.INTERNAL_BUCKETS else "modules"

    @contextmanager
    def transact(self, *names):
        """一次写事务覆盖多个记录集：校验期间持有的快照在提交前保持一致。

        只有事务开头点名的记录集会被写回；事务内读其他模块仍是即时读，
        与单模块 edit 的原有语义一致。
        """
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            cache = {}
            for name in dict.fromkeys(names):
                cache[name] = self.read(db, name)
            token = self.active.set((db, cache))
            try:
                yield cache
                for name, records in cache.items():
                    db.execute(
                        f"UPDATE {self._table(name)} SET records=? WHERE name=?",
                        (json.dumps(records, ensure_ascii=False), name),
                    )
            finally:
                self.active.reset(token)

    @contextmanager
    def edit(self, module):
        with self.transact(module):
            yield

    def read(self, db, module):
        row = db.execute(
            f"SELECT records FROM {self._table(module)} WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, cache = active
            # 只有事务点名的记录集持有快照；其余模块即时读，改动不落账。
            if module in cache:
                return cache[module]
            return self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
