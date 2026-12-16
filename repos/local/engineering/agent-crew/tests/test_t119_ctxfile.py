#!/usr/bin/env python3
"""T119：statusline 结构化 ctx 快照（写盘 + 读取）。

覆盖工单：
1. statusline 渲染时原子写 `<git-common-dir>/crew/ctx/<session>.json`，
   含 session_id/current_usage/context_window_size/used_percentage/ts。
2. 无 ctx 信号（全零/未上报）不覆盖已有快照；写入失败不影响渲染。
3. Python 侧 read_ctx_file：schema 非法/过期/无匹配返回 None 交由调用方回退。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_SCRIPTS))
from crew_cli.core import util as crew_util  # noqa: E402

# tests → scripts → agent-crew → engineering → local → repos → worktree 根
STATUSLINE = _SCRIPTS.parents[3] / "scripts" / "statusline.js"


class StatuslineCtxFileTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)

    def run_statusline(self, payload: dict, cwd: Path | None = None,
                       extra_env: dict | None = None) -> subprocess.CompletedProcess:
        env = {**os.environ, "NO_COLOR": "1"}
        env.pop("HERDR_PANE_ID", None)
        env.update(extra_env or {})
        return subprocess.run(
            ["node", str(STATUSLINE)],
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True, text=True, env=env,
            cwd=str(cwd or self.repo), check=False, timeout=30,
        )

    def ctx_files(self) -> list[Path]:
        folder = self.repo / ".crew" / "runtime" / "ctx"
        return sorted(folder.glob("*.json")) if folder.is_dir() else []

    def payload(self, **ctx) -> dict:
        context = {"context_window_size": 1000000,
                   "used_percentage": 42,
                   "current_usage": {"input_tokens": 100,
                                     "cache_creation_input_tokens": 200,
                                     "cache_read_input_tokens": 300}}
        context.update(ctx)
        return {"session_id": "sess-1", "cwd": str(self.repo),
                "workspace": {"current_dir": str(self.repo)},
                "context_window": context}

    def test_renders_and_writes_snapshot(self):
        proc = self.run_statusline(self.payload(), extra_env={"HERDR_PANE_ID": "w:p1"})
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("ctx", proc.stdout)
        files = self.ctx_files()
        self.assertEqual(1, len(files))
        self.assertEqual("sess-1.json", files[0].name)
        data = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual("sess-1", data["session_id"])
        self.assertEqual("w:p1", data["pane"])
        self.assertEqual(1000000, data["context_window_size"])
        self.assertEqual(42, data["used_percentage"])
        self.assertEqual(300, data["current_usage"]["cache_read_input_tokens"])
        self.assertTrue(data["ts"].endswith("Z"))
        self.assertEqual(0o600, files[0].stat().st_mode & 0o777)
        self.assertEqual([], list(files[0].parent.glob("*.tmp")))

    def test_no_signal_does_not_overwrite_snapshot(self):
        proc = self.run_statusline(self.payload())
        self.assertEqual(0, proc.returncode, proc.stderr)
        before = self.ctx_files()[0].read_text(encoding="utf-8")
        proc = self.run_statusline(self.payload(
            used_percentage=0,
            current_usage={"input_tokens": 0, "cache_creation_input_tokens": 0,
                           "cache_read_input_tokens": 0}))
        self.assertEqual(0, proc.returncode, proc.stderr)
        after = self.ctx_files()[0].read_text(encoding="utf-8")
        self.assertEqual(before, after)

    def test_non_git_dir_still_renders(self):
        outside = self.base / "plain"
        outside.mkdir()
        payload = {"session_id": "s2", "cwd": str(outside),
                   "workspace": {"current_dir": str(outside)},
                   "context_window": {"context_window_size": 1000,
                                      "used_percentage": 10}}
        proc = self.run_statusline(payload, cwd=outside)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertTrue(proc.stdout.strip())
        self.assertEqual([], list(outside.glob("**/crew/ctx/*.json")))


class ReadCtxFileTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crew = Path(self._tmp.name)
        self.now = time.time()

    def write(self, name: str, payload: dict) -> None:
        folder = self.crew / "ctx"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def test_pane_match_and_latest_ts_wins(self):
        self.write("a.json", {"pane": "w:p1", "used_percentage": 20,
                              "ts": "2026-11-29T10:00:00Z"})
        self.write("b.json", {"pane": "w:p1", "used_percentage": 50,
                              "ts": "2026-11-29T10:05:00Z"})
        ctx_k, note = crew_util.read_ctx_file(
            self.crew, pane="w:p1",
            now=crew_util.parse_iso_epoch("2026-11-29T10:06:00Z"))
        self.assertEqual(500.0, ctx_k)
        self.assertIn("b.json", note)

    def test_missing_dir_and_no_match(self):
        ctx_k, note = crew_util.read_ctx_file(self.crew, pane="w:p1", now=self.now)
        self.assertIsNone(ctx_k)
        self.assertIn("目录不存在", note)
        self.write("a.json", {"pane": "w:p2", "used_percentage": 20,
                              "ts": time.strftime(
                                  "%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now))})
        ctx_k, note = crew_util.read_ctx_file(self.crew, pane="w:p1", now=self.now)
        self.assertIsNone(ctx_k)
        self.assertIn("无匹配", note)

    def test_expired_and_broken_are_ignored(self):
        self.write("old.json", {"pane": "w:p1", "used_percentage": 20,
                                "ts": time.strftime(
                                    "%Y-%m-%dT%H:%M:%SZ",
                                    time.gmtime(self.now - 3600))})
        (self.crew / "ctx" / "bad.json").write_text("{oops", encoding="utf-8")
        ctx_k, note = crew_util.read_ctx_file(self.crew, pane="w:p1", now=self.now)
        self.assertIsNone(ctx_k)
        self.assertIn("过期", note)
        self.assertIn("忽略", note)

    def test_stale_target_ignores_other_session_same_cwd(self):
        """P1-1：目标快照过期时不采用同 cwd 其它会话的新鲜快照。"""
        old_ts = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 3600))
        fresh_ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now))
        self.write("helm.json", {"session_id": "helm-s", "pane": "w:p1",
                                 "cwd": "/work/tree-a", "used_percentage": 46,
                                 "ts": old_ts})
        self.write("other.json", {"session_id": "other-s", "pane": "w:p2",
                                  "cwd": "/work/tree-a", "used_percentage": 12,
                                  "ts": fresh_ts})
        ctx_k, note = crew_util.read_ctx_file(
            self.crew, pane="w:p1", cwd="/work/tree-a", session="helm-s",
            now=self.now)
        self.assertIsNone(ctx_k)
        self.assertIn("同 cwd 其它会话", note)

    def test_same_pane_old_session_is_not_used(self):
        """P1-2：会话重启后同 pane 的旧会话快照不得当当前会话读数。"""
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now))
        self.write("old.json", {"session_id": "old-s", "pane": "w:p1",
                                "cwd": "/work/tree-a", "used_percentage": 60,
                                "ts": ts})
        ctx_k, note = crew_util.read_ctx_file(
            self.crew, pane="w:p1", cwd="/work/tree-a", session="new-s",
            now=self.now)
        self.assertIsNone(ctx_k)
        self.assertIn("session 旧", note)

    def test_same_pane_empty_session_is_used(self):
        """无 session 字段的旧记录仍可按 pane 采用（兼容）。"""
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now))
        self.write("legacy.json", {"pane": "w:p1", "cwd": "/work/tree-a",
                                   "used_percentage": 30, "ts": ts})
        ctx_k, _note = crew_util.read_ctx_file(
            self.crew, pane="w:p1", session="new-s", now=self.now)
        self.assertEqual(300.0, ctx_k)

    def test_session_match_wins_over_pane(self):
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now))
        self.write("helm.json", {"session_id": "helm-s", "pane": "w:p9",
                                 "cwd": "/work/tree-a", "used_percentage": 46,
                                 "ts": ts})
        ctx_k, note = crew_util.read_ctx_file(
            self.crew, pane="w:p1", cwd="/work/tree-a", session="helm-s",
            now=self.now)
        self.assertEqual(460.0, ctx_k)
        self.assertIn("helm.json", note)

    def test_empty_pane_cwd_candidates_must_be_unique(self):
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now))
        for name, pct in (("a.json", 20), ("b.json", 30)):
            self.write(name, {"session_id": name, "pane": "", "cwd": "/work/tree-a",
                              "used_percentage": pct, "ts": ts})
        ctx_k, note = crew_util.read_ctx_file(
            self.crew, pane="w:p1", cwd="/work/tree-a", now=self.now)
        self.assertIsNone(ctx_k)
        self.assertIn("不唯一", note)

    def test_current_usage_is_used_when_percentage_missing(self):
        self.write("a.json", {
            "pane": "w:p1",
            "context_window_size": 1000,
            "current_usage": {"input_tokens": 100,
                              "cache_creation_input_tokens": 50,
                              "cache_read_input_tokens": 50},
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now))})
        ctx_k, _note = crew_util.read_ctx_file(self.crew, pane="w:p1", now=self.now)
        self.assertEqual(200.0, ctx_k)


if __name__ == "__main__":
    unittest.main()
