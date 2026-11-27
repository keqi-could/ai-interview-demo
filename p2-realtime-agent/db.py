# -*- coding: utf-8 -*-
"""MySQL 场次存储层。

设计：
- 场次完整数据存 payload JSON 列（结构演进不用改表），
  查询用的关键字段（state/position/total 等）冗余成真实列，列表页直接 SQL 取。
- 环境变量可覆盖连接参数，默认本机 root：AI_DB_HOST / AI_DB_PORT / AI_DB_USER / AI_DB_PASSWORD / AI_DB_NAME。
- MySQL 不可用时自动降级回 JSON 文件存储（demo 永不中断），恢复后自动续用。
"""
import json
import os

import pymysql

DB_CONFIG = {
    "host": os.environ.get("AI_DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("AI_DB_PORT", "3306")),
    "user": os.environ.get("AI_DB_USER", "root"),
    "password": os.environ.get("AI_DB_PASSWORD", "123456"),
    "charset": "utf8mb4",
    "autocommit": True,
}
DB_NAME = os.environ.get("AI_DB_NAME", "ai_interview")

_TABLE = """
CREATE TABLE IF NOT EXISTS sessions (
  id VARCHAR(32) PRIMARY KEY,
  position VARCHAR(128) NOT NULL DEFAULT '',
  state VARCHAR(16) NOT NULL DEFAULT 'created',
  total DECIMAL(5,1) NULL,
  agent_enabled TINYINT(1) NOT NULL DEFAULT 1,
  questions_source VARCHAR(32) NOT NULL DEFAULT 'default',
  has_resume TINYINT(1) NOT NULL DEFAULT 0,
  ended_by VARCHAR(16) NULL,
  ended_at VARCHAR(19) NULL,
  answered INT NOT NULL DEFAULT 0,
  question_count INT NOT NULL DEFAULT 0,
  created_at VARCHAR(19) NOT NULL DEFAULT '',
  updated_at VARCHAR(19) NOT NULL DEFAULT '',
  payload JSON NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""

db_ok = False  # 启动时探测，False 则全程走文件兜底


def _connect(db_in_name: bool = True):
    cfg = dict(DB_CONFIG)
    if db_in_name:
        cfg["database"] = DB_NAME
    return pymysql.connect(**cfg)


def init_db() -> str:
    """建库建表，返回状态描述。"""
    global db_ok
    try:
        conn = _connect(db_in_name=False)
        with conn.cursor() as c:
            c.execute(f"CREATE DATABASE IF NOT EXISTS {DB_NAME} "
                      "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        conn.close()
        conn = _connect()
        with conn.cursor() as c:
            c.execute(_TABLE)
        conn.close()
        db_ok = True
        return f"MySQL 就绪：{DB_CONFIG['host']}:{DB_CONFIG['port']}/{DB_NAME}"
    except Exception as e:  # noqa: BLE001
        db_ok = False
        return f"MySQL 不可用（{type(e).__name__}），自动降级 JSON 文件存储"


def save_session(s: dict):
    """写入/更新场次（upsert）。"""
    row = _row_from_session(s)
    conn = _connect()
    try:
        with conn.cursor() as c:
            c.execute(
                "INSERT INTO sessions (id, position, state, total, agent_enabled, questions_source,"
                " has_resume, ended_by, ended_at, answered, question_count, created_at, updated_at, payload)"
                " VALUES (%(id)s,%(position)s,%(state)s,%(total)s,%(agent_enabled)s,%(questions_source)s,"
                " %(has_resume)s,%(ended_by)s,%(ended_at)s,%(answered)s,%(question_count)s,"
                " %(created_at)s,%(updated_at)s,%(payload)s)"
                " ON DUPLICATE KEY UPDATE position=VALUES(position), state=VALUES(state),"
                " total=VALUES(total), agent_enabled=VALUES(agent_enabled),"
                " questions_source=VALUES(questions_source), has_resume=VALUES(has_resume),"
                " ended_by=VALUES(ended_by), ended_at=VALUES(ended_at), answered=VALUES(answered),"
                " question_count=VALUES(question_count), updated_at=VALUES(updated_at), payload=VALUES(payload)",
                row)
    finally:
        conn.close()


def load_session(sid: str):
    """按 id 取场次 dict，不存在返回 None。"""
    conn = _connect()
    try:
        with conn.cursor() as c:
            c.execute("SELECT payload FROM sessions WHERE id=%s", (sid,))
            r = c.fetchone()
    finally:
        conn.close()
    return json.loads(r[0]) if r else None


def delete_session(sid: str):
    conn = _connect()
    try:
        with conn.cursor() as c:
            c.execute("DELETE FROM sessions WHERE id=%s", (sid,))
    finally:
        conn.close()


def list_summaries():
    """列表页汇总，直接查冗余列，不动 payload。"""
    conn = _connect()
    try:
        with conn.cursor() as c:
            c.execute("SELECT id, position, state, total, agent_enabled, questions_source,"
                      " has_resume, ended_by, ended_at, answered, question_count, created_at"
                      " FROM sessions ORDER BY created_at DESC, id")
            rows = c.fetchall()
    finally:
        conn.close()
    keys = ["id", "position", "state", "total", "agent", "questions_source",
            "resume", "ended_by", "ended_at", "answered", "question_count", "created_at"]
    out = []
    for r in rows:
        d = dict(zip(keys, r))
        d["resume"] = bool(d["resume"])
        d["agent"] = bool(d["agent"])
        out.append(d)
    return out


def _row_from_session(s: dict) -> dict:
    return {
        "id": s["id"],
        "position": (s.get("position") or "")[:128],
        "state": s.get("state") or "created",
        "total": s.get("total"),
        "agent_enabled": 1 if s.get("agent_enabled") else 0,
        "questions_source": s.get("questions_source") or "default",
        "has_resume": 1 if s.get("resume") else 0,
        "ended_by": s.get("ended_by"),
        "ended_at": s.get("ended_at"),
        "answered": len(s.get("answers") or []),
        "question_count": len(s.get("questions") or []),
        "created_at": s.get("created_at") or "",
        "updated_at": s.get("updated_at") or "",
        "payload": json.dumps(s, ensure_ascii=False),
    }
