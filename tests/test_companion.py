"""Tests Companion (versionado, stems, naming, cleanup). Ejecutar: python -m unittest test_companion -v"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gm.companion import (
    bump_version_in_text,
    cleanup_candidates,
    dev_branch,
    feature_branch,
    integrate_name,
    object_stem_from_path,
    overlapping_stems,
    parse_version,
    promote_name,
    stems_from_paths,
    suggest_next_version,
    ticket_key,
    ticket_slug,
)
from gm.config import Config, WorkflowConfig


class TestTicketKey(unittest.TestCase):
    def test_key_only(self):
        self.assertEqual(ticket_key("PROJ-123"), "PROJ-123")
        self.assertEqual(ticket_key("luis/PROJ-123"), "PROJ-123")
        self.assertEqual(ticket_key("PROJ-123-dev"), "PROJ-123")

    def test_slug_alias(self):
        self.assertEqual(ticket_slug("ABC-1"), "ABC-1")

    def test_branch_names(self):
        wf = WorkflowConfig(ticket_user="luis")
        self.assertEqual(feature_branch(wf, "PROJ-12"), "luis/PROJ-12")
        self.assertEqual(dev_branch(wf, "PROJ-12"), "luis/PROJ-12-dev")
        self.assertEqual(promote_name(wf, "PROJ-12"), "luis/PROJ-12")
        self.assertEqual(integrate_name(wf, "PROJ-12"), "luis/PROJ-12-dev")

    def test_requires_user(self):
        wf = WorkflowConfig(ticket_user="")
        with self.assertRaises(Exception):
            feature_branch(wf, "X-1")


class TestVersion(unittest.TestCase):
    def test_parse_and_suggest(self):
        self.assertEqual(parse_version("-- Version: 2"), "2")
        self.assertEqual(parse_version("-- versión = v3.1"), "3.1")
        self.assertEqual(parse_version("no version here"), None)
        self.assertEqual(suggest_next_version("2"), "3")
        self.assertEqual(suggest_next_version("1.9"), "1.10")
        self.assertEqual(suggest_next_version(None), "1")

    def test_bump(self):
        src = "CREATE OR REPLACE PACKAGE pkg AS\n-- Version: 2\nEND;\n"
        out, ok = bump_version_in_text(src, "3")
        self.assertTrue(ok)
        self.assertIn("3", out)
        self.assertNotIn("Version: 2", out)


class TestStems(unittest.TestCase):
    def test_object_stem(self):
        self.assertEqual(object_stem_from_path("mrd/spp/pkg_foo_mrd.sps"), "PKG_FOO_MRD")
        self.assertEqual(object_stem_from_path("mrd/sp/sp_bar_mrd.sp"), "SP_BAR_MRD")
        self.assertEqual(object_stem_from_path("mrd/table/empleados/CREATE.sql"), "EMPLEADOS")
        self.assertIsNone(object_stem_from_path("mrd/pdc/sp_bar_mrd.pdc"))
        self.assertIsNone(object_stem_from_path("mrd/table/empleados/dml/seed.sql"))

    def test_overlap(self):
        a = stems_from_paths(["mrd/spp/pkg_x_mrd.sps", "mrd/sp/sp_a_mrd.sp"])
        b = stems_from_paths(["mrd/spp/pkg_x_mrd.spb", "mrd/sf/fn_b_mrd.sf"])
        self.assertEqual(overlapping_stems(a, b), {"PKG_X_MRD"})


class TestCleanupCandidates(unittest.TestCase):
    def test_feature_in_master(self):
        cfg = Config(workflow=WorkflowConfig(ticket_user="luis", master_branch="Master",
                                             developer_branch="Developer"))
        with mock.patch("gm.companion._master_ref", return_value="Master"), \
             mock.patch("gm.companion._fetch"), \
             mock.patch("gm.companion._resolve_ref", return_value="Developer"), \
             mock.patch("gm.companion._ref_exists", side_effect=lambda r, ref: ref in (
                 "luis/T1", "luis/T1-dev", "Master", "Developer")), \
             mock.patch("gm.companion._git") as g, \
             mock.patch("gm.companion._is_ancestor") as anc:
            def _git(repo, *args, check=True):
                cmd = " ".join(args)
                if "show-current" in cmd:
                    return "main"
                if args[:1] == ("rev-parse",) or (len(args) >= 1 and args[0] == "rev-parse"):
                    return "abc123\n"
                return ""
            g.side_effect = _git
            # feature tip in Master; -dev tip in Developer
            anc.side_effect = lambda repo, tip, branch: branch in ("Master", "Developer")
            cands = cleanup_candidates(cfg, ticket="T1")
            names = {c[0] for c in cands}
            self.assertIn("luis/T1", names)
            self.assertIn("luis/T1-dev", names)


class TestObjectTrack(unittest.TestCase):
    def test_record_and_read(self):
        from gm.audit import ObjectTrackEntry, read_object_track, record_object_track
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "object_track.jsonl"
            record_object_track(ObjectTrackEntry(
                ticket_user="luis", ticket_key="T1", branch="luis/T1",
                stem="PKG_X", event="touched", path="mrd/spp/pkg_x.sps",
            ), path=p)
            rows = read_object_track(p)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["event"], "touched")
            self.assertEqual(rows[0]["stem"], "PKG_X")


if __name__ == "__main__":
    unittest.main()
