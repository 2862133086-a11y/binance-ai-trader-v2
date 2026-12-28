import unittest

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


if __name__ == "__main__":
    unittest.main()
