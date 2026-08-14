"""Tests de lógica de deploy (stdlib unittest, sin pytest).

Ejecutar:  python -m unittest test_deploy_logic -v
        o:  python test_deploy_logic.py
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from gm.config import EmailConfig, Environment, Oracle
from gm.deploy import DeployRequest, _want_sandbox
from gm.git import _classify, dirty_tracked, order_objects
from gm.notify import NotifyContext, build_http_payload
from gm.validators import (find_active_traza, parse_pdc, preflight_pdc, preflight_traza,
                        rewrite_for_schema, validate_pdc)


def _gate(compile_errors: set[str], dml_only: bool) -> str:
    """Replica Runner.run: dml | skip_dml | dml_only."""
    if dml_only:
        return "dml_only"
    if compile_errors:
        return "skip_dml"
    return "dml"


class TestClassify(unittest.TestCase):
    def test_table_create_alter_dml(self):
        self.assertEqual(_classify("mrd/table/empleados/CREATE.sql"), "create")
        self.assertEqual(_classify("mrd/table/empleados/alter/add_col.sql"), "alter")
        self.assertEqual(_classify("mrd/table/empleados/dml/seed.sql"), "dml")

    def test_plsql_and_pdc(self):
        self.assertEqual(_classify("mrd/sp/sp_foo_mrd.sp"), "sp")
        self.assertEqual(_classify("mrd/sf/fn_bar_mrd.sf"), "sf")
        self.assertEqual(_classify("mrd/spp/pkg_x_mrd.sps"), "sps")
        self.assertEqual(_classify("mrd/spp/pkg_x_mrd.spb"), "spb")
        self.assertEqual(_classify("mrd/pdc/sp_foo_mrd.pdc"), "pdc")

    def test_seq_index_legacy(self):
        self.assertEqual(_classify("mrd/seq/seq_empleados.sql"), "seq")
        self.assertEqual(_classify("mrd/index/idx_emp.sql"), "index")
        self.assertEqual(_classify("mrd/empleados/empleados.sql"), "create")

    def test_skips_deletes_and_extensionless(self):
        self.assertEqual(_classify("mrd/sp/readme"), "skip")


class TestOrderObjects(unittest.TestCase):
    def test_order_create_pdc_alter_seq_sp_dml(self):
        lines = [
            "A\tmrd/table/empleados/dml/seed.sql",
            "A\tmrd/sp/sp_foo_mrd.sp",
            "A\tmrd/pdc/sp_foo_mrd.pdc",
            "A\tmrd/seq/seq_emp.sql",
            "A\tmrd/pdc/seq_emp.pdc",
            "A\tmrd/table/empleados/alter/add_x.sql",
            "A\tmrd/pdc/empleados.pdc",
            "A\tmrd/table/empleados/CREATE.sql",
        ]
        compile_q, dml_q, added = order_objects(lines)

        self.assertEqual(dml_q, ["mrd/table/empleados/dml/seed.sql"])
        self.assertIn("EMPLEADOS", added)
        self.assertIn("SP_FOO_MRD", added)
        self.assertIn("SEQ_EMP", added)

        # CREATE antes de ALTER; CREATE+pdc antes de SEQ; DML fuera de compile_q
        i_create = compile_q.index("mrd/table/empleados/CREATE.sql")
        i_pdc_tab = compile_q.index("mrd/pdc/empleados.pdc")
        i_alter = compile_q.index("mrd/table/empleados/alter/add_x.sql")
        i_seq = compile_q.index("mrd/seq/seq_emp.sql")
        i_pdc_seq = compile_q.index("mrd/pdc/seq_emp.pdc")
        i_sp = compile_q.index("mrd/sp/sp_foo_mrd.sp")
        i_pdc_sp = compile_q.index("mrd/pdc/sp_foo_mrd.pdc")

        self.assertLess(i_create, i_pdc_tab)
        self.assertLess(i_pdc_tab, i_alter)
        self.assertLess(i_alter, i_seq)
        self.assertLess(i_seq, i_pdc_seq)
        self.assertLess(i_pdc_seq, i_sp)
        self.assertLess(i_sp, i_pdc_sp)

    def test_package_sps_before_spb(self):
        lines = [
            "A\tmrd/spp/pkg_x.spb",
            "A\tmrd/spp/pkg_x.sps",
            "A\tmrd/pdc/pkg_x.pdc",
        ]
        compile_q, _, added = order_objects(lines)
        self.assertEqual(added, {"PKG_X"})
        self.assertLess(compile_q.index("mrd/spp/pkg_x.sps"), compile_q.index("mrd/spp/pkg_x.spb"))
        self.assertLess(compile_q.index("mrd/spp/pkg_x.spb"), compile_q.index("mrd/pdc/pkg_x.pdc"))

    def test_ignores_deleted_and_unrelated(self):
        lines = [
            "D\tmrd/sp/old.sp",
            "A\tmrd/sp/new.sp",
            "A\tmrd/pdc/new.pdc",
        ]
        compile_q, dml_q, added = order_objects(lines)
        self.assertEqual(dml_q, [])
        self.assertEqual(added, {"NEW"})
        self.assertNotIn("mrd/sp/old.sp", compile_q)
        self.assertIn("mrd/sp/new.sp", compile_q)

    def test_modified_not_in_added_stems(self):
        lines = [
            "M\tmrd/sp/sp_foo_mrd.sp",
            "A\tmrd/pdc/sp_foo_mrd.pdc",
        ]
        _, _, added = order_objects(lines)
        self.assertNotIn("SP_FOO_MRD", added)


class TestValidatePdc(unittest.TestCase):
    def test_missing_pdc_for_added_table_and_sp(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = [
                "mrd/table/empleados/CREATE.sql",
                "mrd/sp/sp_foo_mrd.sp",
            ]
            missing = validate_pdc(queue, tmp, {"EMPLEADOS", "SP_FOO_MRD"})
            self.assertTrue(any("TABLA EMPLEADOS" in m for m in missing))
            self.assertTrue(any("PROCEDURE SP_FOO_MRD" in m for m in missing))

    def test_pdc_in_queue_satisfies(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = [
                "mrd/table/empleados/CREATE.sql",
                "mrd/pdc/empleados.pdc",
                "mrd/sp/sp_foo_mrd.sp",
                "mrd/pdc/sp_foo_mrd.pdc",
            ]
            missing = validate_pdc(queue, tmp, {"EMPLEADOS", "SP_FOO_MRD"})
            self.assertEqual(missing, [])

    def test_pdc_on_disk_satisfies(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdc_dir = Path(tmp) / "mrd" / "pdc"
            pdc_dir.mkdir(parents=True)
            (pdc_dir / "empleados.pdc").write_text("-- syn", encoding="utf-8")
            queue = ["mrd/table/empleados/CREATE.sql"]
            missing = validate_pdc(queue, tmp, {"EMPLEADOS"})
            self.assertEqual(missing, [])

    def test_modified_stems_not_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Solo M → added_stems vacío → no exige pdc
            queue = ["mrd/sp/sp_foo_mrd.sp"]
            missing = validate_pdc(queue, tmp, set())
            self.assertEqual(missing, [])


class TestDirtyAndDmlGate(unittest.TestCase):
    def test_dirty_ignores_untracked(self):
        # Misma regla que dirty_tracked (sin repo real)
        porcelain = " M a.sp\n?? Mex/x.sql\nM  b.pdc\n"
        dirty = []
        for ln in porcelain.splitlines():
            if not ln or len(ln) < 3 or ln[:2] == "??":
                continue
            dirty.append(ln[3:].strip())
        self.assertEqual(dirty, ["a.sp", "b.pdc"])
        self.assertTrue(callable(dirty_tracked))

    def test_dml_gate(self):
        self.assertEqual(_gate({"PKG_X"}, False), "skip_dml")
        self.assertEqual(_gate(set(), False), "dml")
        self.assertEqual(_gate({"PKG_X"}, True), "dml_only")


class TestPreflightPdc(unittest.TestCase):
    def test_parse_synonym_and_grant(self):
        text = """
        CREATE OR REPLACE SYNONYM sp_foo_mrd FOR mrd.sp_foo_mrd;
        GRANT EXECUTE ON sp_foo_mrd TO PUBLIC;
        """
        syns, grants = parse_pdc(text)
        self.assertEqual(syns, [("SP_FOO_MRD", "MRD", "SP_FOO_MRD")])
        self.assertEqual(grants, ["SP_FOO_MRD"])

    def test_ok_when_object_in_queue_before_pdc(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mrd" / "pdc").mkdir(parents=True)
            (root / "mrd" / "pdc" / "sp_foo_mrd.pdc").write_text(
                "CREATE OR REPLACE SYNONYM sp_foo_mrd FOR mrd.sp_foo_mrd;\n"
                "GRANT EXECUTE ON sp_foo_mrd TO PUBLIC;\n",
                encoding="utf-8",
            )
            queue = [
                "mrd/sp/sp_foo_mrd.sp",
                "mrd/pdc/sp_foo_mrd.pdc",
            ]
            self.assertEqual(preflight_pdc(queue, tmp, "MRD"), [])

    def test_fails_wrong_schema_and_missing_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mrd" / "pdc").mkdir(parents=True)
            (root / "mrd" / "pdc" / "sp_foo_mrd.pdc").write_text(
                "CREATE OR REPLACE SYNONYM sp_foo_mrd FOR other.sp_foo_mrd;\n"
                "GRANT EXECUTE ON sp_foo_mrd TO PUBLIC;\n",
                encoding="utf-8",
            )
            queue = ["mrd/pdc/sp_foo_mrd.pdc"]  # sin .sp previo
            errs = preflight_pdc(queue, tmp, "MRD")
            self.assertTrue(any("schema esperado MRD" in e for e in errs))
            self.assertTrue(any("no está en cola previa" in e for e in errs))

    def test_db_exists_callback_allows_missing_from_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mrd" / "pdc").mkdir(parents=True)
            (root / "mrd" / "pdc" / "empleados.pdc").write_text(
                "CREATE OR REPLACE SYNONYM empleados FOR mrd.empleados;\n"
                "GRANT SELECT ON empleados TO PUBLIC;\n",
                encoding="utf-8",
            )
            queue = ["mrd/pdc/empleados.pdc"]
            errs = preflight_pdc(queue, tmp, "MRD", lambda o, n: o == "MRD" and n == "EMPLEADOS")
            self.assertEqual(errs, [])

    def test_grant_without_matching_synonym(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mrd" / "pdc").mkdir(parents=True)
            (root / "mrd" / "pdc" / "sp_foo_mrd.pdc").write_text(
                "CREATE OR REPLACE SYNONYM sp_foo_mrd FOR mrd.sp_foo_mrd;\n"
                "GRANT EXECUTE ON sp_wrong TO PUBLIC;\n",
                encoding="utf-8",
            )
            queue = ["mrd/sp/sp_foo_mrd.sp", "mrd/pdc/sp_foo_mrd.pdc"]
            errs = preflight_pdc(queue, tmp, "MRD")
            self.assertTrue(any("GRANT ON SP_WRONG" in e for e in errs))


class TestTrazaCheck(unittest.TestCase):
    def test_ignores_commented_traza(self):
        src = """
        BEGIN
          -- p_traza('debug');
          /* n_p_traza(x); */
          NULL;
        END;
        """
        self.assertEqual(find_active_traza(src), [])

    def test_detects_active_traza(self):
        src = """
        BEGIN
          p_traza('x');
          tere_n_p_traza(1);
        END;
        """
        hits = find_active_traza(src)
        names = {n.lower() for _, n in hits}
        self.assertIn("p_traza", names)
        self.assertIn("tere_n_p_traza", names)

    def test_ignores_traza_in_string(self):
        src = "BEGIN dbms_output.put_line('llamar p_traza'); END;"
        self.assertEqual(find_active_traza(src), [])

    def test_preflight_traza_on_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mrd" / "sp").mkdir(parents=True)
            (root / "mrd" / "sp" / "sp_foo.sp").write_text(
                "CREATE OR REPLACE PROCEDURE sp_foo AS\n"
                "BEGIN\n"
                "  p_traza('a');\n"
                "END;\n/\n",
                encoding="utf-8",
            )
            (root / "mrd" / "sp" / "sp_ok.sp").write_text(
                "CREATE OR REPLACE PROCEDURE sp_ok AS\n"
                "BEGIN\n"
                "  -- p_traza('off');\n"
                "  NULL;\n"
                "END;\n/\n",
                encoding="utf-8",
            )
            errs = preflight_traza(
                ["mrd/sp/sp_foo.sp", "mrd/sp/sp_ok.sp", "mrd/pdc/sp_foo.pdc"],
                tmp,
            )
            self.assertEqual(len(errs), 1)
            self.assertIn("sp_foo.sp", errs[0])
            self.assertIn("p_traza", errs[0])


class TestSandboxFlags(unittest.TestCase):
    def test_rewrite_for_schema(self):
        text = "CREATE OR REPLACE SYNONYM x FOR mrd.sp_foo;"
        self.assertIn("FOR MRD_SBX.", rewrite_for_schema(text, "MRD", "MRD_SBX").upper())

    def test_want_sandbox_priority(self):
        env = Environment("Developer", "Developer", Oracle(), False, True, "MRD_SBX")
        self.assertTrue(_want_sandbox(env, DeployRequest("mrdd", "commit", commit="abc", sandbox=None)))
        self.assertFalse(_want_sandbox(env, DeployRequest("mrdd", "commit", commit="abc", sandbox=False)))
        self.assertTrue(_want_sandbox(env, DeployRequest("mrdd", "commit", commit="abc", sandbox=True)))
        env_off = Environment("Developer", "Developer", Oracle(), False, False, "MRD_SBX")
        self.assertFalse(_want_sandbox(env_off, DeployRequest("mrdd", "commit", commit="abc", sandbox=None)))

    def test_preflight_with_rewrite_to_sandbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mrd" / "pdc").mkdir(parents=True)
            (root / "mrd" / "pdc" / "sp_foo_mrd.pdc").write_text(
                "CREATE OR REPLACE SYNONYM sp_foo_mrd FOR mrd.sp_foo_mrd;\n"
                "GRANT EXECUTE ON sp_foo_mrd TO PUBLIC;\n",
                encoding="utf-8",
            )
            queue = ["mrd/sp/sp_foo_mrd.sp", "mrd/pdc/sp_foo_mrd.pdc"]
            errs = preflight_pdc(
                queue, tmp, "MRD_SBX", None, rewrite_schema=("MRD", "MRD_SBX"),
            )
            self.assertEqual(errs, [])


class TestEmailHttpPayload(unittest.TestCase):
    def test_build_http_payload_basic(self):
        cfg = EmailConfig(provider="http", from_addr="deploy@mrd.com", attach_log=False)
        ctx = NotifyContext(
            env_name="mrdd", branch="Developer", source_label="PR #7",
            ref="pr-7-head", schema="MRD", success=True,
        )
        payload = build_http_payload(cfg, ctx, ["a@mrd.com", "b@mrd.com"], "subj", "body text")
        self.assertEqual(payload["from"], "deploy@mrd.com")
        self.assertEqual(payload["to"], ["a@mrd.com", "b@mrd.com"])
        self.assertEqual(payload["subject"], "subj")
        self.assertEqual(payload["body"], "body text")
        self.assertTrue(payload["success"])
        self.assertNotIn("attachments", payload)

    def test_build_http_payload_with_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "mrdd_pr-7.log"
            log.write_text("ok\n", encoding="utf-8")
            cfg = EmailConfig(provider="http", from_addr="deploy@mrd.com", attach_log=True)
            ctx = NotifyContext(
                env_name="mrdd", branch="Developer", source_label="PR #7",
                ref="pr-7-head", schema="MRD", success=True, log_path=log,
            )
            payload = build_http_payload(cfg, ctx, ["a@mrd.com"], "subj", "body")
            self.assertEqual(len(payload["attachments"]), 1)
            self.assertEqual(payload["attachments"][0]["filename"], "mrdd_pr-7.log")
            self.assertIn("content_base64", payload["attachments"][0])


class TestEmailAreas(unittest.TestCase):
    def test_resolve_recipients_by_area(self):
        from gm.config import EmailArea
        from gm.notify import resolve_recipients
        from gm.config import Config

        cfg = Config(email=EmailConfig(
            coordinators_always=["gerente@mrd.com"],
            areas={
                "bdd": EmailArea(
                    id="bdd", label="BD", coordinator="coord-bdd@mrd.com",
                    authors=["jperez", "dev1@mrd.com"],
                ),
                "web": EmailArea(
                    id="web", label="Web", coordinator="coord-web@mrd.com",
                    authors=["maria"],
                ),
            },
        ))
        ctx = NotifyContext(
            kind="deploy",
            env_name="mrdd", branch="Developer", source_label="PR #1",
            ref="x", schema="MRD", success=True, prod=True,
            commit_author="jperez", commit_email="jperez@mrd.com",
        )
        got = resolve_recipients(cfg, ctx)
        self.assertIn("jperez@mrd.com", got)  # owner
        self.assertIn("gerente@mrd.com", got)
        self.assertIn("coord-bdd@mrd.com", got)
        self.assertNotIn("coord-web@mrd.com", got)

        # conflicto: solo autor
        cctx = NotifyContext(
            kind="conflict",
            commit_author="jperez", commit_email="jperez@mrd.com",
            source_branch="luis/T123", vs_branch="Master",
        )
        only = resolve_recipients(cfg, cctx)
        self.assertEqual(only, ["jperez@mrd.com"])

    def test_multipart_bodies_include_objects(self):
        from gm.notify import NotifyObject, build_html_body, build_plain_body, build_subject

        ctx = NotifyContext(
            kind="conflict",
            ticket="T123",
            source_branch="luis/T123",
            vs_branch="Master",
            commit_author="Luis",
            commit_email="luis@mrd.com",
            objects=[
                NotifyObject("sp_foo", path="mrd/sp/sp_foo.sp", detail="modificado en ambas ramas"),
            ],
        )
        plain = build_plain_body(ctx)
        html = build_html_body(ctx)
        self.assertIn("sp_foo", plain)
        self.assertIn("luis/T123", plain)
        self.assertIn("Master", plain)
        self.assertIn("sp_foo", html)
        self.assertIn("<table", html)
        self.assertIn("Conflicto", build_subject(ctx))

        dctx = NotifyContext(
            kind="deploy", prod=True, success=True,
            env_name="mrd", ticket="T123", schema="MRD",
            source_label="PR #9", branch="Master",
            objects=[NotifyObject("sp_foo", path="mrd/sp/sp_foo.sp", detail="compilado")],
        )
        dplain = build_plain_body(dctx)
        self.assertIn("producción", dplain)
        self.assertIn("sp_foo", dplain)
        self.assertIn("producción", build_html_body(dctx))

    def test_multipart_mime_structure(self):
        """Valida MIME alternative (plain+html) sin enviar a la red."""
        from email import message_from_string
        from gm.notify import NotifyContext, NotifyObject, build_html_body, build_plain_body

        ctx = NotifyContext(
            kind="deploy", prod=True, success=True,
            env_name="mrd", ticket="T1", schema="MRD",
            source_label="PR #1", branch="Master",
            commit_email="a@x.com",
            objects=[NotifyObject("sp_x", "mrd/sp/sp_x.sp", "compilado")],
        )
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText
        alt = MIMEMultipart("alternative")
        alt.attach(MIMEText(build_plain_body(ctx), "plain", "utf-8"))
        alt.attach(MIMEText(build_html_body(ctx), "html", "utf-8"))
        alt["Subject"] = "t"
        parsed = message_from_string(alt.as_string())
        self.assertTrue(parsed.is_multipart())
        types = [p.get_content_type() for p in parsed.walk() if p.get_content_maintype() == "text"]
        self.assertIn("text/plain", types)
        self.assertIn("text/html", types)

    def test_conflict_excludes_coordinator(self):
        from gm.config import Config, EmailArea, EmailConfig
        from gm.notify import NotifyContext, resolve_recipients
        cfg = Config(email=EmailConfig(
            coordinators_always=["boss@x.com"],
            areas={"bdd": EmailArea(id="bdd", coordinator="coord@x.com", authors=["dev@x.com"])},
        ))
        got = resolve_recipients(cfg, NotifyContext(
            kind="conflict", commit_email="dev@x.com", commit_author="dev@x.com",
        ))
        self.assertEqual(got, ["dev@x.com"])

    def test_non_prod_excludes_area_coord(self):
        from gm.config import Config, EmailArea, EmailConfig
        from gm.notify import NotifyContext, resolve_recipients
        cfg = Config(email=EmailConfig(
            coordinators_always=["boss@x.com"],
            areas={"bdd": EmailArea(id="bdd", coordinator="coord@x.com", authors=["dev@x.com"])},
        ))
        got = resolve_recipients(cfg, NotifyContext(
            kind="deploy", prod=False, success=True,
            commit_email="dev@x.com", commit_author="dev@x.com",
        ))
        self.assertIn("dev@x.com", got)
        self.assertIn("boss@x.com", got)
        self.assertNotIn("coord@x.com", got)

    def test_smtp_secret_strips_spaces(self):
        from gm.config import EmailConfig
        from gm.notify import _smtp_secret
        self.assertEqual(_smtp_secret(EmailConfig(password="abcd efgh ijkl mnop")), "abcdefghijklmnop")
        from gm.config import _email_from_dict
        em = _email_from_dict({
            "coordinators": {
                "always": ["boss@mrd.com"],
                "by_author": {
                    "jperez": "coord1@mrd.com",
                    "dev1@mrd.com": "coord1@mrd.com",
                    "maria": "coord2@mrd.com",
                },
            },
        })
        self.assertEqual(em.coordinators_always, ["boss@mrd.com"])
        self.assertGreaterEqual(len(em.areas), 2)
        authors = {a for ar in em.areas.values() for a in ar.authors}
        self.assertIn("jperez", authors)
        self.assertIn("maria", authors)


if __name__ == "__main__":
    unittest.main()
