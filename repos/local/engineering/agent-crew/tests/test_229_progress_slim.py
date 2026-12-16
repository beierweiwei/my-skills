#!/usr/bin/env python3
"""T229：progress rotate 单条瘦身 + 按月归档。

覆盖：
A. 保留集单条超上限（默认 2KB）→ 截断为摘要（首行时间戳保留），被截全文进归档；
   live 该条目块 ≤ 上限，归档含被截掉的全文（无数据丢失）。
B. 归档按轮转月份分片 `_archive/progress-YYYYMM.md`，同月多次轮转追加不覆盖；
   内容可按唯一标记检索。
C. 幂等：二次 rotate 零写入（`暂无轮转`/`无需轮转`），不重复归档。
D. `total <= keep` 但存在超长保留条目时仍瘦身（不再直接跳过）。
E. 小条目逐字节不动；条目数与相对顺序不变。
F. `--entry-max-bytes` 生效且下限校验；交接/digest 读取面不读归档。
fixture 全部为中性占位内容，不含业务词。
"""

from __future__ import annotations

import builtins
import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

_SPEC_PATH = Path(__file__).resolve().parent.parent / "plan-status.py"
_spec = _support.spec_from_file_location("plan_status_t229_slim", _SPEC_PATH)
ps = importlib.util.module_from_spec(_spec)
sys.modules["plan_status_t229_slim"] = ps  # dataclass 注解解析需要模块已注册
_spec.loader.exec_module(ps)

TAIL = "TAIL-MARKER-229-唯一尾部"


def big_entry(day: str = "2026-12-10", size: int = 12000, tag: str = "BIG") -> str:
    """单行超长条目（首行 `- YYYY-MM-DD`，尾部带唯一标记）。"""
    head = f"- {day} 09:00 大条目开头-{tag}-"
    filler = "内容填充ABC" * ((size // 12) + 1)
    return head + filler + TAIL + "-" + tag


def progress_body(entries: list[str]) -> str:
    return "# Progress（编排台账）\n\n> 合成夹具。\n\n## 自动驾驶里程\n\n" + "\n".join(
        entries) + "\n\n> 尾部落款原样保留\n"


def make_repo(tmp: Path, progress: str) -> Path:
    root = tmp / "repo"
    portfolio = root / ".planning/portfolio"
    portfolio.mkdir(parents=True)
    (portfolio / "progress.md").write_text(progress, encoding="utf-8")
    return root


def snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.name != ".plan-rotate.lock"
    }


def block_bytes(text: str, day: str) -> tuple[int, list[str]] | None:
    """返回 live 中指定日期条目块的 (字节数, 行列表)。"""
    lines = text.splitlines()
    blocks, _ = ps._entry_blocks(lines)
    for start, end in blocks:
        if lines[start].startswith(f"- {day}"):
            return (sum(len((line + "\n").encode("utf-8"))
                        for line in lines[start:end]), lines[start:end])
    return None


class _TmpRepoTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _run(self, root: Path, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ps.main(["--root", str(root), "--rotate", *args])
        return rc, out.getvalue(), err.getvalue()

    def _progress(self, root: Path) -> str:
        return (root / ".planning/portfolio/progress.md").read_text(encoding="utf-8")

    def _archives(self, root: Path) -> list[Path]:
        d = root / ".planning/_archive"
        return sorted(d.glob("progress-*.md")) if d.is_dir() else []

    def _archive_text(self, root: Path) -> str:
        archives = self._archives(root)
        self.assertEqual(len(archives), 1)
        return archives[0].read_text(encoding="utf-8")


class TrimKeptEntryTest(_TmpRepoTest):
    def _repo(self) -> Path:
        return make_repo(self.tmp, progress_body([
            "- 2026-12-08 08:00 旧条目甲",
            "- 2026-12-09 08:00 旧条目乙",
            big_entry("2026-12-10"),
        ]))

    def test_big_kept_entry_trimmed_and_full_text_archived(self):
        repo = self._repo()
        rc, out, err = self._run(repo, "--keep", "1", "--apply")
        self.assertEqual(rc, 0, err)
        live = self._progress(repo)

        # 保留的最新大条目被压到 ≤2KB；首行时间戳仍在，指针行存在
        got = block_bytes(live, "2026-12-10")
        self.assertIsNotNone(got, live)
        size, lines = got
        self.assertLessEqual(size, ps.ROTATE_ENTRY_MAX_BYTES)
        self.assertTrue(lines[0].startswith("- 2026-12-10"))
        self.assertTrue(any(ps.ROTATE_TRIM_MARK in line for line in lines))
        # 被截掉的唯一尾部只应在归档里（无数据丢失）
        self.assertNotIn(TAIL, live)
        archive = self._archive_text(repo)
        self.assertIn(TAIL, archive)
        self.assertIn("2026-12-08 08:00 旧条目甲", archive)
        self.assertIn("2026-12-09 08:00 旧条目乙", archive)
        # 摘要与指针在 stdout 可读
        self.assertIn("保留条目瘦身", out)
        self.assertIn("progress-", out)

    def test_monthly_shard_name(self):
        repo = self._repo()
        self.assertEqual(self._run(repo, "--keep", "1", "--apply")[0], 0)
        expected = f"progress-{datetime.now():%Y%m}.md"
        self.assertEqual(self._archives(repo)[0].name, expected)

    def test_second_rotate_idempotent_zero_write(self):
        repo = self._repo()
        self.assertEqual(self._run(repo, "--keep", "1", "--apply")[0], 0)
        before = snapshot(repo)
        rc, out, err = self._run(repo, "--keep", "1", "--apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("无需轮转", out)
        self.assertEqual(snapshot(repo), before)

    def test_entry_count_and_order_preserved(self):
        repo = self._repo()
        self.assertEqual(self._run(repo, "--keep", "3", "--apply")[0], 0)
        live = self._progress(repo)
        blocks, _ = ps._entry_blocks(live.splitlines())
        self.assertEqual(len(blocks), 3)
        # 大条目在文件内的相对位置不变（原第 3 条，仍在末尾）
        self.assertTrue(live.splitlines()[blocks[-1][0]].startswith("- 2026-12-10"))


class TrimOnlyWhenTotalEqualsKeepTest(_TmpRepoTest):
    def test_trim_without_removed_entries(self):
        repo = make_repo(self.tmp, progress_body([big_entry("2026-12-10")]))
        rc, out, err = self._run(repo, "--keep", "1", "--apply")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("无需轮转", out)
        live = self._progress(repo)
        got = block_bytes(live, "2026-12-10")
        self.assertIsNotNone(got)
        self.assertLessEqual(got[0], ps.ROTATE_ENTRY_MAX_BYTES)
        self.assertIn(ps.ROTATE_TRIM_MARK, live)
        self.assertIn(TAIL, self._archive_text(repo))
        # 二次运行幂等
        before = snapshot(repo)
        rc, out, err = self._run(repo, "--keep", "1", "--apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("无需轮转", out)
        self.assertEqual(snapshot(repo), before)


class SmallEntryUntouchedTest(_TmpRepoTest):
    def test_small_entries_byte_identical_and_no_trim_marker(self):
        body = progress_body([
            "- 2026-12-08 08:00 小甲",
            "- 2026-12-09 08:00 小乙",
            "- 2026-12-10 08:00 小丙",
        ])
        repo = make_repo(self.tmp, body)
        rc, out, err = self._run(repo, "--keep", "3", "--apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("无需轮转", out)
        self.assertEqual(self._progress(repo), body)
        self.assertEqual(self._archives(repo), [])


class ProtectedBigEntryTest(_TmpRepoTest):
    """P1-1：受保护大条目不得截断——标记若被截掉，二次 rotate 会误归档。"""

    def test_protected_big_entry_never_trimmed_or_archived(self):
        # 标记放在超长条目尾部：朴素截断会丢掉它
        big = big_entry("2026-12-10", tag="PROT") + " 待 Captain"
        repo = make_repo(self.tmp, progress_body([
            "- 2026-12-08 08:00 旧条目甲",
            big,
        ]))
        rc, out, err = self._run(repo, "--keep", "1", "--apply")
        self.assertEqual(rc, 0, err)
        live = self._progress(repo)
        got = block_bytes(live, "2026-12-10")
        self.assertIsNotNone(got)
        self.assertGreater(got[0], ps.ROTATE_ENTRY_MAX_BYTES)  # 未截断
        self.assertIn("待 Captain", live)
        self.assertNotIn(ps.ROTATE_TRIM_MARK, live)
        archive = self._archive_text(repo)
        self.assertIn("旧条目甲", archive)
        self.assertNotIn(f"{TAIL}-PROT", archive)  # 受保护条目全文不入归档
        # 二次 rotate：仍受保护、零写入、不归档
        before = snapshot(repo)
        rc, out, err = self._run(repo, "--keep", "1", "--apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("无需轮转", out)
        self.assertEqual(snapshot(repo), before)
        self.assertIn("待 Captain", self._progress(repo))

    def test_protected_full_while_unprotected_big_trimmed(self):
        big_prot = big_entry("2026-12-10", tag="PROT") + " 待 Captain"
        big_plain = big_entry("2026-12-09", tag="PLAIN")
        repo = make_repo(self.tmp, progress_body([
            "- 2026-12-08 08:00 旧条目",
            big_plain,
            big_prot,
        ]))
        rc, _out, err = self._run(repo, "--keep", "2", "--apply")
        self.assertEqual(rc, 0, err)
        live = self._progress(repo)
        prot = block_bytes(live, "2026-12-10")
        plain = block_bytes(live, "2026-12-09")
        self.assertIsNotNone(prot)
        self.assertIsNotNone(plain)
        self.assertGreater(prot[0], ps.ROTATE_ENTRY_MAX_BYTES)   # 受保护：不截断
        self.assertLessEqual(plain[0], ps.ROTATE_ENTRY_MAX_BYTES)  # 普通：截断
        self.assertIn("待 Captain", live)
        archive = self._archive_text(repo)
        self.assertIn(f"{TAIL}-PLAIN", archive)
        self.assertNotIn(f"{TAIL}-PROT", archive)


class MultipleBigEntriesTest(_TmpRepoTest):
    def test_all_kept_big_entries_trimmed_together(self):
        repo = make_repo(self.tmp, progress_body([
            big_entry("2026-12-08", tag="A"),
            big_entry("2026-12-09", tag="B"),
            big_entry("2026-12-10", tag="C"),
        ]))
        rc, out, err = self._run(repo, "--keep", "3", "--apply")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("无需轮转", out)
        live = self._progress(repo)
        for day, tag in (("2026-12-08", "A"), ("2026-12-09", "B"), ("2026-12-10", "C")):
            got = block_bytes(live, day)
            self.assertIsNotNone(got)
            self.assertLessEqual(got[0], ps.ROTATE_ENTRY_MAX_BYTES)
        self.assertEqual(len(ps._entry_blocks(live.splitlines())[0]), 3)
        archive = self._archive_text(repo)
        for tag in ("A", "B", "C"):
            self.assertIn(f"{TAIL}-{tag}", archive)


class EntryMaxBytesCliTest(_TmpRepoTest):
    def test_custom_limit_respected(self):
        repo = make_repo(self.tmp, progress_body([
            "- 2026-12-08 08:00 旧条目甲",
            big_entry("2026-12-10", size=6000),
        ]))
        rc, _out, err = self._run(repo, "--keep", "1", "--entry-max-bytes", "1024", "--apply")
        self.assertEqual(rc, 0, err)
        got = block_bytes(self._progress(repo), "2026-12-10")
        self.assertIsNotNone(got)
        self.assertLessEqual(got[0], 1024)

    def test_minimum_512_success_path(self):
        repo = make_repo(self.tmp, progress_body([
            "- 2026-12-08 08:00 旧条目甲",
            big_entry("2026-12-10", size=4000),
        ]))
        rc, _out, err = self._run(
            repo, "--keep", "1", "--entry-max-bytes", "512", "--apply")
        self.assertEqual(rc, 0, err)
        got = block_bytes(self._progress(repo), "2026-12-10")
        self.assertIsNotNone(got)
        self.assertLessEqual(got[0], 512)
        self.assertTrue(got[1][0].startswith("- 2026-12-10"))
        self.assertTrue(any(ps.ROTATE_TRIM_MARK in line for line in got[1]))
        self.assertIn(TAIL, self._archive_text(repo))

    def test_below_minimum_rejected(self):
        repo = make_repo(self.tmp, progress_body([big_entry("2026-12-10")]))
        before = snapshot(repo)
        rc, _out, err = self._run(repo, "--keep", "1", "--entry-max-bytes", "100", "--apply")
        self.assertEqual(rc, 1)
        self.assertIn("entry-max-bytes", err)
        self.assertEqual(snapshot(repo), before)


class ReadSurfaceSkipsArchiveTest(_TmpRepoTest):
    def test_handover_and_digest_never_open_archive(self):
        repo = make_repo(self.tmp, progress_body([
            "- 2026-12-08 08:00 旧条目甲",
            big_entry("2026-12-10"),
        ]))
        self.assertEqual(self._run(repo, "--keep", "1", "--apply")[0], 0)
        self.assertTrue(self._archives(repo))

        real_open = builtins.open
        real_read_text = Path.read_text

        def is_archive(path) -> bool:
            text = str(path)
            return "_archive" in text and "progress-" in text

        def guarded_open(file, *args, **kwargs):
            if is_archive(file):
                raise AssertionError(f"交接读取面不得打开归档：{file}")
            return real_open(file, *args, **kwargs)

        def guarded_read_text(self, *args, **kwargs):
            if is_archive(self):
                raise AssertionError(f"交接读取面不得读取归档：{self}")
            return real_read_text(self, *args, **kwargs)

        out = io.StringIO()
        with mock.patch("builtins.open", side_effect=guarded_open), \
                mock.patch.object(Path, "read_text", guarded_read_text), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc1 = ps.main(["--root", str(repo), "--handover"])
            rc2 = ps.main(["--root", str(repo), "--digest", "--boot"])
        self.assertEqual(rc1, 0)
        self.assertEqual(rc2, 0)
        self.assertNotIn(TAIL, out.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
