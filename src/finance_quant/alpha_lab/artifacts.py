"""Durable, versioned model records and candidate archives."""

import json
import re
import sqlite3
from pathlib import Path
from tempfile import NamedTemporaryFile

from finance_quant.checksums import file_sha256

CANDIDATE_SORT = {
    "sharpe": "selection_sharpe DESC",
    "volatility": "selection_volatility ASC",
    "drawdown": "selection_drawdown DESC",
    "net": "selection_net DESC",
}
TRAIN_SELECTION = "train-only-v1"
SCORING_VERSION = "shared-daily-panel-v1"


def artifact_root(runs_root):
    return Path(runs_root) / "alpha-lab"


def folder(runs_root, identifier):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", identifier):
        raise FileNotFoundError(identifier)
    return artifact_root(runs_root) / identifier


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as target:
        temporary = Path(target.name)
        try:
            json.dump(document, target, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except Exception:
            target.close()
            temporary.unlink(missing_ok=True)
            raise
    temporary.replace(path)


def create_archive(path):
    connection = sqlite3.connect(path)
    connection.executescript("""
    CREATE TABLE IF NOT EXISTS candidates (
      formula_id TEXT PRIMARY KEY, expression TEXT NOT NULL, first_batch INTEGER,
      sample_count INTEGER NOT NULL, training_net REAL, training_rank_ic REAL,
      validation_net REAL, validation_rank_ic REAL, turnover REAL, sharpe REAL,
      volatility REAL, drawdown REAL, average_invested REAL, selected_goal TEXT,
      selection_net REAL, selection_sharpe REAL, selection_volatility REAL, selection_drawdown REAL,
      selection_order INTEGER, training_rank_ic_days INTEGER, training_rank_ic_observations INTEGER
    ) WITHOUT ROWID;
    """)

    return connection


def candidates(path, *, goal="net", offset=0, limit=30, selected=False, search=""):
    archive = path / "candidates.sqlite3"
    with sqlite3.connect(archive.as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        order = "selection_order" if selected else CANDIDATE_SORT[goal]
        condition = "selected_goal IS NOT NULL" if selected else f"selection_{goal} IS NOT NULL"
        condition += " AND instr(lower(expression), lower(?)) > 0" if search else ""
        params = (search,) if search else ()
        total = db.execute(f"SELECT count(*) FROM candidates WHERE {condition}", params).fetchone()[0]

        rows = db.execute(
            f"SELECT * FROM candidates WHERE {condition} ORDER BY {order}, selection_net DESC, formula_id LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        return {"items": [dict(row) for row in rows], "total": total}


def candidate_rows(path, identifiers):
    archive = path / "candidates.sqlite3"
    with sqlite3.connect(archive.as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        output = []
        for identifier in identifiers:
            row = db.execute("SELECT * FROM candidates WHERE formula_id=?", (identifier,)).fetchone()
            if row is None or row["selection_net"] is None:
                raise ValueError("未找到对应的训练候选")
            output.append(dict(row))
        return output


def checkpoint(path, record):
    target = path / "checkpoint.pt"
    digest = record.get("checkpoint_sha256")
    if not digest or file_sha256(target) != digest:
        raise ValueError("检查点缺失或与已保存摘要不一致")
    return target
