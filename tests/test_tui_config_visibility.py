"""TUI Config: bloques SMTP/HTTP/PR deben expandirse al mostrarse (no height≈1).

Ejecutar:  python -m unittest test_tui_config_visibility -v
"""

from __future__ import annotations

import asyncio
import unittest

from gm.config import Store
from gm.tui import GitManagerTui


def _size(app, wid: str):
    w = app.query_one(wid)
    return w.display, (w.region.size if w.region else None)


class TestConfigVisibility(unittest.TestCase):
    def test_smtp_http_pr_blocks_expand(self) -> None:
        async def run() -> None:
            app = GitManagerTui(Store())
            async with app.run_test(size=(160, 80)) as pilot:
                await pilot.pause()
                app.query_one("TabbedContent").active = "tab-config"
                await pilot.pause()

                # SMTP visible by default with real height
                disp, size = _size(app, "#cfg-smtp-block")
                self.assertTrue(disp)
                self.assertIsNotNone(size)
                self.assertGreaterEqual(size.height, 8, f"smtp-block too short: {size}")
                self.assertTrue(_size(app, "#cfg-email-host")[0])

                # PR auth checkbox reveals user/token with height
                app.query_one("#cfg-pr-auth").value = True
                app._sync_cfg_visibility()
                await pilot.pause()
                disp, size = _size(app, "#cfg-pr-auth-block")
                self.assertTrue(disp)
                self.assertGreaterEqual(size.height, 6, f"pr-auth-block too short: {size}")
                self.assertTrue(_size(app, "#cfg-pr-user")[0])
                self.assertTrue(_size(app, "#cfg-pr-token")[0])

                # Switch to HTTP → endpoint visible, smtp hidden
                app.query_one("#cfg-email-provider").value = "http"
                app._sync_cfg_visibility()
                await pilot.pause()
                self.assertFalse(_size(app, "#cfg-smtp-block")[0])
                disp, size = _size(app, "#cfg-http-block")
                self.assertTrue(disp)
                self.assertGreaterEqual(size.height, 5, f"http-block too short: {size}")
                self.assertTrue(_size(app, "#cfg-email-endpoint")[0])

                # Back to SMTP
                app.query_one("#cfg-email-provider").value = "smtp"
                app._sync_cfg_visibility()
                await pilot.pause()
                self.assertTrue(_size(app, "#cfg-smtp-block")[0])
                self.assertFalse(_size(app, "#cfg-http-block")[0])

                # SMTP auth fields
                app.query_one("#cfg-email-auth").value = True
                app._sync_cfg_visibility()
                await pilot.pause()
                disp, size = _size(app, "#cfg-email-auth-block")
                self.assertTrue(disp)
                self.assertGreaterEqual(size.height, 6, f"email-auth-block too short: {size}")

                # toggle PR auth must not force scroll to bottom
                scroll = app.query_one("#tab-config VerticalScroll")
                scroll.scroll_to(y=0, animate=False)
                await pilot.pause()
                y0 = scroll.scroll_y
                app.query_one("#cfg-pr-auth").value = False
                app._sync_cfg_visibility()
                await pilot.pause()
                app.query_one("#cfg-pr-auth").value = True
                app._sync_cfg_visibility()
                await pilot.pause()
                self.assertLessEqual(
                    abs(scroll.scroll_y - y0), 3,
                    f"scroll jumped from {y0} to {scroll.scroll_y}",
                )

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
