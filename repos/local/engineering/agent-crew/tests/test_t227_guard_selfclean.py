#!/usr/bin/env python3
"""T227：guard 日志滑动窗口 + 状态 TTL + self-check + 外部 watchdog。

覆盖：
- >阈值 → 保留尾部约 keep、无 .1/.gz 备份、清理后可继续追加；
- 行首对齐与多字节中文安全；
- 并发追加与轮转不损坏/不丢尾部；
- TTL 只删过期状态，活跃状态保留；ctxalert.archive 按行数裁剪；
- --self-check 退出码可判定；watchdog self-check 失败能拉起。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from pathlib import Path

import _support  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_crew_guard import GuardTestBase, cg  # noqa: E402

MB = 1024 * 1024


def write_lines(path: Path, *, target_bytes: int, line: bytes) -> int:
    written = 0
    with path.open("wb") as handle:
        while written < target_bytes:
            handle.write(line)
            written += len(line)
    return written


class GuardOpsDocsTest(unittest.TestCase):
    def test_cheatsheet_keeps_guard_ops_minimum(self):
        text = (_support.SKILL_ROOT / "references" / "herdr-cheatsheet.md"
                ).read_text(encoding="utf-8")
        for keyword in ("guard.logMaxMB", "guard.logKeepMB",
                        "guard.stateTtlHours", "guard.ctxAlertArchiveMaxLines",
                        "KillMode=process"):
            self.assertIn(keyword, text, f"cheatsheet 缺 guard 运维口径：{keyword}")


class RotateLogTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "guard.log"

    def test_rotate_keeps_tail_aligned_and_chinese_safe(self):
        line = ("中文日志行：上下文正常，继续值守。" + "x" * 80 + "\n").encode()
        write_lines(self.path, target_bytes=3 * MB, line=line)
        before = self.path.stat().st_size
        info = cg.rotate_log_locked(
            self.path, 2 * MB, 512 * 1024, stamp="2026-12-11T00:00:00Z")
        self.assertIsNotNone(info)
        self.assertEqual(before, info["before"])
        data = self.path.read_bytes()
        # 新文件 = 清理记录一行 + 尾部 ≤ keep + 一条完整行余量。
        self.assertLessEqual(len(data), 512 * 1024 + 4096)
        self.assertGreaterEqual(len(data), 512 * 1024 - 4096)
        text = data.decode("utf-8")  # 中文边界不得切坏
        self.assertIn("日志轮转", text.splitlines()[0])
        body = text.splitlines()[1:]
        self.assertTrue(body)
        self.assertTrue(body[0].startswith("中文日志行："))
        self.assertTrue(text.endswith("\n"))
        # 不生成任何备份。
        backups = [p.name for p in self.dir.iterdir()
                   if p.name != "guard.log"]
        self.assertEqual([], backups)
        # 清理后仍可继续追加。
        with self.path.open("ab") as handle:
            handle.write("清理后新行\n".encode())
        self.assertTrue(self.path.read_text(encoding="utf-8").endswith(
            "清理后新行\n"))

    def test_default_threshold_50mb_keeps_about_10mb(self):
        line = ("2026-12-11T00:00:00Z " + "y" * 1015 + "\n").encode()
        write_lines(self.path, target_bytes=51 * MB, line=line)
        info = cg.rotate_log_locked(
            self.path, 50 * MB, 10 * MB, stamp="2026-12-11T00:00:00Z")
        self.assertIsNotNone(info)
        self.assertGreater(info["before"], 50 * MB)
        size = self.path.stat().st_size
        self.assertGreaterEqual(size, 10 * MB - 4096)
        self.assertLessEqual(size, 10 * MB + 4096)
        self.assertFalse((self.dir / "guard.log.1").exists())
        self.assertFalse(list(self.dir.glob("*.gz")))

    def test_below_threshold_untouched(self):
        write_lines(self.path, target_bytes=1024, line=b"ok\n")
        before = self.path.stat().st_size
        self.assertIsNone(cg.rotate_log_locked(
            self.path, MB, 256 * 1024, stamp="t"))
        self.assertEqual(before, self.path.stat().st_size)


class RuntimeStateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.now = 10_000_000.0

    def touch(self, name: str, age: float, text: str = "x") -> Path:
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        os.utime(path, (self.now - age, self.now - age))
        return path

    def test_ttl_keeps_active_and_removes_stale(self):
        old = self.touch("guard.ctxfail-p1.txt", 7200)
        fresh = self.touch("guard.ctxfail-p2.txt", 60)
        self.touch(cg.guard_wake_digest.DIGEST_FILE, 60)
        (self.dir / cg.DEGRADED_NOTIFY_FILE).write_text(json.dumps({
            "old": self.now - 7200, "new": self.now - 60,
            "bad": "not-a-number"}), encoding="utf-8")
        archive = self.dir / cg.CTX_ALERT_ARCHIVE_FILE
        archive.write_text("".join(f'{{"n": {i}}}\n' for i in range(10)),
                           encoding="utf-8")
        result = cg.prune_runtime_state(
            self.dir, self.now, ttl_seconds=3600, archive_max_lines=5)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        self.assertTrue((self.dir / cg.guard_wake_digest.DIGEST_FILE).exists())
        kept = json.loads((self.dir / cg.DEGRADED_NOTIFY_FILE).read_text(
            encoding="utf-8"))
        self.assertEqual({"new": self.now - 60}, kept)
        lines = archive.read_text(encoding="utf-8").splitlines()
        self.assertEqual(5, len(lines))
        self.assertEqual('{"n": 9}', lines[-1])
        self.assertTrue(result["removed"])
        self.assertTrue(result["trimmed"])

    def test_ignores_unknown_files(self):
        other = self.touch("keep-me.txt", 999999)
        cg.prune_runtime_state(self.dir, self.now, 3600, 100)
        self.assertTrue(other.exists())


class SelfCheckTest(GuardTestBase):
    def test_lock_state_decides_alive(self):
        self.crew.mkdir(parents=True, exist_ok=True)
        alive, detail, _pid = cg.guard_self_check(self.crew)
        self.assertFalse(alive)
        self.assertIn("缺失", detail)
        lock = cg.acquire_lock(self.crew)
        try:
            self.assertIsNotNone(lock)
            alive, _detail, pid = cg.guard_self_check(self.crew)
            self.assertTrue(alive)
            self.assertEqual(os.getpid(), pid)
        finally:
            lock.close()
        alive, _detail, _pid = cg.guard_self_check(self.crew)
        self.assertFalse(alive)

    def test_cli_exit_code(self):
        self.crew.mkdir(parents=True, exist_ok=True)
        cmd = [*_support.script_argv("crew-guard.py"), "--root", str(self.root),
               "--crew-dir", str(self.crew), "--self-check"]
        self.root.mkdir(parents=True, exist_ok=True)
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        self.assertEqual(1, done.returncode)
        self.assertIn("not-running", done.stdout)
        lock = cg.acquire_lock(self.crew)
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            self.assertEqual(0, done.returncode)
            self.assertIn("alive", done.stdout)
        finally:
            lock.close()

    def test_concurrent_append_and_rotate(self):
        self.crew.mkdir(parents=True, exist_ok=True)
        guard = self.make_guard()
        guard.log_fn = None  # 本用例验证真实文件写入/轮转
        # P2-2：预置超过阈值（1MB）的日志，确保并发期间真正触发轮转。
        write_lines(self.crew / "guard.log", target_bytes=1200 * 1024,
                    line=("预置日志行 " + "z" * 100 + "\n").encode())
        stop = threading.Event()
        errors: list[Exception] = []

        def writer(idx: int) -> None:
            try:
                for n in range(300):
                    guard.log(f"writer-{idx} line-{n} 中文")
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        def rotator() -> None:
            try:
                while not stop.is_set():
                    guard._maybe_rotate_log({"logMaxMB": 1, "logKeepMB": 1})
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        rot = threading.Thread(target=rotator)
        writers = [threading.Thread(target=writer, args=(i,)) for i in range(2)]
        rot.start()
        for thread in writers:
            thread.start()
        for thread in writers:
            thread.join()
        stop.set()
        rot.join()
        self.assertEqual([], errors)
        text = (self.crew / "guard.log").read_text(encoding="utf-8")
        for line in text.splitlines():
            self.assertTrue(line.strip())
        self.assertIn("日志轮转", text, "预置 1.2MB 应触发轮转")
        self.assertIn("writer-0 line-299", text)
        self.assertIn("writer-1 line-299", text)


class HelmTabProtectionTest(unittest.TestCase):
    """沿用 reaper 的总舵 tab 强保护：现役/无法判定时不得误杀。"""

    def setUp(self):
        from crew_cli.reaper import reconcile as rr
        from crew_cli.reaper.helm import CurrentHelm
        self.rr = rr
        self.CurrentHelm = CurrentHelm

    def reconcile(self, current, unknown):
        tab = {"tab_id": "t1", "label": "总舵", "workspace_id": "w1"}
        report = self.rr.Report(current=current)
        actions = []
        candidates, protected = self.rr._reconcile_helm_tabs(
            report, [tab], {"t1": tab}, {"t1": []}, {}, current, unknown,
            "w1", (), ("总舵",), lambda _pane: True, actions, set())
        return candidates, protected, actions

    def test_current_helm_tab_never_closed(self):
        current = self.CurrentHelm(agent="helm-1", tab="t1")
        candidates, protected, actions = self.reconcile(current, False)
        self.assertEqual({}, candidates)
        self.assertIn("t1", protected)
        self.assertEqual([], actions)

    def test_unknown_current_reports_only(self):
        current = self.CurrentHelm(reason="registry 无 role=helm")
        candidates, _protected, actions = self.reconcile(current, True)
        self.assertEqual({}, candidates)
        self.assertEqual([], actions)


class WatchdogScriptTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.script = (_support.SKILL_ROOT / "crew_cli" / "guard" / "watchdog.py")
        self.calls = self.base / "calls.txt"

    def test_syntax(self):
        done = subprocess.run(
            [sys.executable, "-m", "py_compile", str(self.script)],
            capture_output=True, text=True)
        self.assertEqual(0, done.returncode, done.stderr)

    def test_missing_root_arg_exits_2_without_hang(self):
        for args in (["--root"], ["--root="], ["--bogus"]):
            done = subprocess.run(
                [*_support.script_argv("crew-guard-watchdog.sh"), *args],
                capture_output=True, text=True, timeout=10)
            self.assertEqual(2, done.returncode, (args, done.stderr))
            self.assertIn("用法", done.stderr)

    def test_dry_run_when_not_running(self):
        root = self.base / "repo"
        root.mkdir()
        done = subprocess.run(
            [*_support.script_argv("crew-guard-watchdog.sh"), "--root", str(root), "--dry-run"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertIn("would start", done.stdout)

    def test_starts_guard_after_failed_self_check(self):
        root = self.base / "repo"
        root.mkdir()
        fake = self.base / "fake-python"
        fake.write_text(textwrap.dedent(f"""\
            #!/usr/bin/env bash
            echo "$@" >> "{self.calls}"
            case "$*" in
              *--self-check*) exit 1 ;;
              *) sleep 2; exit 0 ;;
            esac
            """), encoding="utf-8")
        fake.chmod(0o755)
        out_log = self.base / "watchdog.log"
        done = subprocess.run(
            [*_support.script_argv("crew-guard-watchdog.sh"), "--root", str(root)],
            capture_output=True, text=True, timeout=30,
            env={**os.environ, "CREW_GUARD_PYTHON": str(fake),
                 "CREW_GUARD_WATCHDOG_LOG": str(out_log)})
        self.assertEqual(0, done.returncode, done.stderr)
        calls = self.calls.read_text(encoding="utf-8").splitlines()
        self.assertTrue(any("--self-check" in call for call in calls))
        started = [call for call in calls if "--self-check" not in call]
        self.assertEqual(1, len(started))
        self.assertIn("--root", started[0])
        self.assertIn("已拉起", out_log.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
