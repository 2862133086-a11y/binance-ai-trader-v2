import os
import stat
import unittest
from pathlib import Path
from types import SimpleNamespace

from deploy import binance_console_caddy_route as route


BASE = """{
    root * /var/www/paperharbor
    paperharbor.duckdns.org {
        root * /var/www/paperharbor
        encode zstd gzip
        @blocked path /api /api/* /healthz
        handle @blocked {
            respond "Not Found" 404
        }
        @altcoinResearch path /research/altcoin-research.json
        handle @altcoinResearch {
            header Cache-Control "no-store"
            file_server
        }
        handle {
            try_files {path} /index.html
            file_server
        }
    }
}
"""


EXISTING_UNMANAGED = """paperharbor.duckdns.org {
    root * /var/www/paperharbor
    @consoleRoot path /console
    redir @consoleRoot /console/ 308
    handle_path /console/* {
        root * /var/www/binance-console/current
        try_files {path} /index.html
        file_server
    }
    handle {
        try_files {path} /index.html
        file_server
    }
}
"""



def patch_root_owned_config(testcase, config):
    from unittest.mock import patch

    real_lstat = os.lstat

    def fake_lstat(path, *args, **kwargs):
        if Path(path) == config:
            return SimpleNamespace(
                st_mode=stat.S_IFREG | 0o644,
                st_uid=0,
                st_gid=0,
                st_nlink=1,
            )
        if Path(path) == config.parent:
            return SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o755,
                st_uid=0,
                st_gid=0,
                st_nlink=2,
            )
        return real_lstat(path, *args, **kwargs)

    return patch.object(route.os, "lstat", side_effect=fake_lstat)


class ConsoleCaddyRouteTests(unittest.TestCase):
    def test_adds_only_console_route_before_default_handler(self):
        updated = route.render_config(BASE)
        self.assertIn(route.BEGIN, updated)
        self.assertIn(route.END, updated)
        self.assertLess(updated.index(route.BEGIN), updated.index("handle {"))
        self.assertIn("root * /var/www/binance-console/current", updated)
        self.assertIn("handle @blocked", updated)
        self.assertIn("@altcoinResearch path /research/altcoin-research.json", updated)

    def test_adopts_existing_exact_unmanaged_console_route(self):
        updated = route.render_config(EXISTING_UNMANAGED)
        self.assertEqual(updated.count("handle_path /console/*"), 1)
        self.assertIn(route.BEGIN, updated)
        self.assertIn(route.END, updated)
        self.assertIn("redir @consoleRoot /console/ 308", updated)

    def test_rewrites_managed_route_to_canonical_contract(self):
        first = route.render_config(BASE)
        changed = first.replace("root * /var/www/binance-console/current", "root * /tmp/unexpected")
        with self.assertRaises(route.RouteUpdateError):
            route.render_config(changed)

    def test_rejects_duplicate_site_blocks(self):
        with self.assertRaises(route.RouteUpdateError):
            route.render_config(BASE + "\n" + BASE)

    def test_rejects_duplicate_console_routes(self):
        duplicate = EXISTING_UNMANAGED.replace(
            "    handle {",
            "    handle_path /console/* {\n        root * /var/www/binance-console/current\n        try_files {path} /index.html\n        file_server\n    }\n    handle {",
        )
        with self.assertRaises(route.RouteUpdateError):
            route.render_config(duplicate)

    def test_rejects_console_handler_pointing_outside_fixed_release_root(self):
        unsafe = EXISTING_UNMANAGED.replace(
            "/var/www/binance-console/current", "/var/www/paperharbor"
        )
        with self.assertRaises(route.RouteUpdateError):
            route.render_config(unsafe)

    def test_rejects_missing_or_ambiguous_default_handler(self):
        unsafe = BASE.replace("        handle {\n            try_files {path} /index.html\n            file_server\n        }\n", "")
        with self.assertRaises(route.RouteUpdateError):
            route.render_config(unsafe)

    def test_brace_parser_ignores_braces_inside_quotes_and_comments(self):
        text = 'site.example {\n    respond "literal } brace"\n    # } comment\n    handle { respond ok }\n}\n'
        opening = text.index("{")
        self.assertEqual(text[route._matching_brace(text, opening)], "}")

    def test_rejects_unbalanced_braces(self):
        with self.assertRaises(route.RouteUpdateError):
            route._matching_brace("site.example {\n handle {\n", 13)

    def test_invalid_candidate_never_reloads_or_changes_live_file(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import subprocess

        with TemporaryDirectory() as temp:
            config = Path(temp) / "Caddyfile"
            config.write_text(BASE, encoding="utf-8")
            original = config.read_bytes()
            with patch.object(route.os, "geteuid", return_value=0), patch_root_owned_config(self, config), patch.object(route.os, "fchown"), patch.object(
                route, "_run", return_value=subprocess.CompletedProcess(args=[], returncode=1, stdout=b"", stderr=b"invalid")
            ) as run:
                with self.assertRaises(route.RouteUpdateError):
                    route.update(config)
            self.assertEqual(config.read_bytes(), original)
            self.assertEqual(run.call_count, 1)
            self.assertIn("validate", run.call_args.args[0])

    def test_reload_failure_restores_backup_and_reloads_previous_config(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import subprocess

        with TemporaryDirectory() as temp:
            config = Path(temp) / "Caddyfile"
            config.write_text(BASE, encoding="utf-8")
            original = config.read_bytes()

            def command(argv, **kwargs):
                if argv[1] == "validate":
                    return subprocess.CompletedProcess(args=argv, returncode=0, stdout=b"", stderr=b"")
                if argv[1:3] == ["reload", "caddy"]:
                    if not hasattr(command, "reloads"):
                        command.reloads = 0
                    command.reloads += 1
                    return subprocess.CompletedProcess(args=argv, returncode=1 if command.reloads == 1 else 0, stdout=b"", stderr=b"")
                if argv[1:4] == ["is-active", "--quiet", "caddy"]:
                    return subprocess.CompletedProcess(args=argv, returncode=0, stdout=b"", stderr=b"")
                raise AssertionError(argv)

            with patch.object(route.os, "geteuid", return_value=0), patch_root_owned_config(self, config), patch.object(route.os, "fchown"), patch.object(route, "_run", side_effect=command):
                with self.assertRaises(route.RouteUpdateError):
                    route.update(config)
            self.assertEqual(config.read_bytes(), original)
            self.assertEqual(command.reloads, 2)
            backups = list(Path(temp).glob("Caddyfile.pre-console-route.*.bak"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), original)

    def test_successful_update_validates_reloads_and_probes(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import subprocess

        with TemporaryDirectory() as temp:
            config = Path(temp) / "Caddyfile"
            config.write_text(BASE, encoding="utf-8")
            calls = []

            def command(argv, **kwargs):
                calls.append(argv)
                return subprocess.CompletedProcess(args=argv, returncode=0, stdout=b"", stderr=b"")

            with patch.object(route.os, "geteuid", return_value=0), patch_root_owned_config(self, config), patch.object(route.os, "fchown"), patch.object(route, "_run", side_effect=command), patch.object(route, "_probe") as probe:
                result = route.update(config)
            self.assertIn("BINANCE_CONSOLE_CADDY_ROUTE_SUCCESS", result)
            self.assertIn(route.BEGIN, config.read_text(encoding="utf-8"))
            self.assertEqual([call[1] for call in calls], ["validate", "reload", "is-active"])
            probe.assert_called_once()

    def test_rejects_console_route_after_default_spa_handler(self):
        route_block = "\n".join((
            "    @consoleRoot path /console",
            "    redir @consoleRoot /console/ 308",
            "    handle_path /console/* {",
            "        root * /var/www/binance-console/current",
            "        try_files {path} /index.html",
            "        file_server",
            "    }",
        )) + "\n"
        default_block = "\n".join((
            "    handle {",
            "        try_files {path} /index.html",
            "        file_server",
            "    }",
        )) + "\n"
        unsafe = EXISTING_UNMANAGED.replace(route_block, "")
        unsafe = unsafe.replace(default_block, default_block + route_block)
        with self.assertRaises(route.RouteUpdateError):
            route.render_config(unsafe)


    def test_probe_accepts_actual_research_console_html_and_checks_both_assets(self):
        from unittest.mock import patch
        import subprocess

        actual_index_html = Path("research-console/index.html").read_bytes()
        calls = []

        def command(argv, **kwargs):
            calls.append(argv)
            if argv[-1] == f"https://{route.DOMAIN}/console/":
                return subprocess.CompletedProcess(argv, 0, actual_index_html, b"")
            if argv[-1] in (f"https://{route.DOMAIN}/console/app.js", f"https://{route.DOMAIN}/console/styles.css"):
                return subprocess.CompletedProcess(argv, 0, b"asset-content", b"")
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        with patch.object(route, "_run", side_effect=command):
            route._probe()

        urls = [argv[-1] for argv in calls]
        self.assertEqual(urls, [
            f"https://{route.DOMAIN}/console/",
            f"https://{route.DOMAIN}/console/app.js",
            f"https://{route.DOMAIN}/console/styles.css",
            f"https://{route.DOMAIN}/",
            f"https://{route.DOMAIN}/research/altcoin-research.json",
        ])

    def test_probe_fails_closed_when_real_static_asset_reference_is_missing(self):
        from unittest.mock import patch
        import subprocess

        page = b"""<!doctype html><html><head>
<link rel="stylesheet" href="./styles.css">
<script type="module" src="./missing.js"></script>
</head></html>"""
        calls = []

        def command(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, page, b"")

        with patch.object(route, "_run", side_effect=command):
            with self.assertRaises(route.RouteUpdateError):
                route._probe()
        self.assertEqual(len(calls), 1)


    def test_probe_accepts_full_react_vite_console_bundle_assets(self):
        from unittest.mock import patch
        import subprocess

        page = b"""<!doctype html><html><head>
<link rel="stylesheet" crossorigin href="/console/assets/index-a1b2c3.css">
<script type="module" crossorigin src="/console/assets/index-d4e5f6.js"></script>
</head><body><div id="root"></div></body></html>"""
        calls = []

        def command(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, page if argv[-1].endswith("/console/") else b"bundle-content", b"")

        with patch.object(route, "_run", side_effect=command):
            route._probe()

        urls = [argv[-1] for argv in calls]
        self.assertEqual(urls[:3], [
            f"https://{route.DOMAIN}/console/",
            f"https://{route.DOMAIN}/console/assets/index-d4e5f6.js",
            f"https://{route.DOMAIN}/console/assets/index-a1b2c3.css",
        ])

    def test_probe_rejects_external_or_traversal_console_assets(self):
        from unittest.mock import patch
        import subprocess

        page = b"""<link rel="stylesheet" href="https://evil.example/app.css">
<script type="module" src="/console/assets/../../evil.js"></script>"""
        calls = []

        def command(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, page, b"")

        with patch.object(route, "_run", side_effect=command):
            with self.assertRaises(route.RouteUpdateError):
                route._probe()
        self.assertEqual(len(calls), 1)



if __name__ == "__main__":
    unittest.main()
