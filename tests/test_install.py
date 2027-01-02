"""Host-side tests. No Docker daemon, account credentials or network required."""
import argparse
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deploy import install


def options(**values):
    args = dict(local=False, domain=None, proxy=None, language=None, port=None, demo=False, restore=None)
    return argparse.Namespace(**(args | values))


class InstallerTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(install, "ENV", Path(directory) / ".env"))
        self.enterContext(patch("sys.stdout", new_callable=io.StringIO))
        self.enterContext(patch("sys.stdin", io.StringIO()))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.busy = self.enterContext(patch.object(install, "busy", return_value=False))

    def test_english_prompts_for_chinese_blog(self):
        os.environ["LANG"] = "zh_CN.UTF-8"
        with patch("subprocess.check_output", return_value=b""), patch("sys.stdin.isatty", return_value=True), \
                patch("builtins.input", return_value="") as ask, patch.object(install, "start_site", return_value=True), \
                patch.object(sys, "argv", ["install"]):
            install.main()
        self.assertEqual(install.read_env()[1]["DJANGO_LANGUAGE_CODE"], "zh-hans")
        prompts = [call.args[0] for call in ask.call_args_list]
        self.assertIn("Blog domain", prompts[0])
        self.assertIn("Blog language", prompts[1])
        self.assertIn("Default language: zh-hans", sys.stdout.getvalue())

    def test_language(self):
        for locale, code in (("C.UTF-8", "zh-hans"), ("zh_CN.UTF-8", "zh-hans"),
                             ("zh_TW", "zh-tw"), ("zh_HK", "zh-hk"), ("ja_JP", "ja"), ("en_US", "en")):
            os.environ["LANG"] = locale
            self.assertEqual(install.language(), code)

    def test_manual_env(self):
        install.ENV.write_text("DB_PASSWORD=custom\n")
        with self.assertRaisesRegex(SystemExit, "manually configured"):
            install.read_env()
        self.assertEqual(install.ENV.read_text(), "DB_PASSWORD=custom\n")

    def test_switch(self):
        with patch("subprocess.check_output", return_value=b""):
            config = install.new_config()
        config.update(install.access(options(local=True), {}))
        install.write_env("", config)
        original, old = install.read_env()
        extra = "# keep\nEMAIL_HOST_PASSWORD='a=$b'\n"
        changes = install.access(options(proxy="博客.example", port="8123"), old)
        install.write_env(original + extra, changes)
        text, current = install.read_env()
        self.assertIn(extra, text)
        for key in ("DJANGO_SECRET_KEY", "DB_PASSWORD", "COMPOSE_PROJECT_NAME"):
            self.assertEqual(old[key], current[key])
        self.assertEqual(current["WEB_PORT"], "8123")
        self.assertEqual(current["DJANGO_LOCAL_HTTP"], "0")
        self.assertEqual(current["DJANGO_CSRF_TRUSTED_ORIGINS"], "https://" + install.hostname("博客.example"))
        self.assertNotEqual(current["COMPOSE_PROFILES"], "https")
        back = install.access(options(local=True), current)
        self.assertIn("http://localhost:8123", back["DJANGO_CSRF_TRUSTED_ORIGINS"])
        self.assertEqual(install.access(options(domain="blog.example"), old)["COMPOSE_PROFILES"], "https")

    def test_ports(self):
        self.busy.side_effect = lambda port: port in (80, 443)
        with self.assertRaisesRegex(SystemExit, "--proxy"):
            install.access(options(domain="blog.example"), {})
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value="y"):
            config = install.access(options(domain="blog.example"), {})
        self.assertEqual(config["COMPOSE_PROFILES"], "")
        with self.assertRaisesRegex(SystemExit, "in use"):
            install.access(options(local=True, port="443"), {})
        self.assertFalse(install.ENV.exists())

    def test_auto_port(self):
        self.busy.side_effect = lambda port: port in (8000, 8001)
        config = install.access(options(local=True), {})
        self.assertEqual(config["WEB_PORT"], "8002")
        self.assertIn("http://localhost:8002", config["DJANGO_CSRF_TRUSTED_ORIGINS"])

    def test_demo_order(self):
        commands = []
        with patch("sys.stdin.isatty", return_value=True), patch.object(install, "shell") as shell, \
                patch.object(install, "compose", side_effect=lambda *args: commands.append(args)):
            shell.side_effect = [subprocess.CompletedProcess([], 0, b"0 0 0"),
                                 subprocess.CompletedProcess([], 0, b"True"), None]
            self.assertTrue(install.setup_site(options(demo=True)))
        self.assertEqual([cmd[-1] for cmd in commands], ["createsuperuser", "create_demo"])
        self.assertIn("DJANGO_LANGUAGE_CODE=en", commands[0])

    def test_skipped_admin(self):
        with patch("sys.stdin.isatty", return_value=True), patch.object(install, "shell") as shell, \
                patch.object(install, "compose") as compose:
            shell.side_effect = [subprocess.CompletedProcess([], 0, b"0 0 0"),
                                 subprocess.CompletedProcess([], 0, b"False")]
            with self.assertRaisesRegex(SystemExit, "No administrator"):
                install.setup_site(options(demo=True))
            compose.assert_called_once()

    def test_reuse_admin(self):
        with patch.object(install, "shell") as shell, patch.object(install, "restore") as restore, \
                patch.object(install, "compose") as compose, patch("sys.stdin.isatty", return_value=True):
            shell.side_effect = [subprocess.CompletedProcess([], 0, b"0 0 0"),
                                 subprocess.CompletedProcess([], 0, b"True"), None]
            self.assertTrue(install.setup_site(options(restore=Path("old.zip"))))
            restore.assert_called_once_with(Path("old.zip"))
            compose.assert_not_called()

    def test_restore_guard(self):
        for status in (b"1 0 0", b"0 1 1"):
            with patch.object(install, "shell") as shell, patch.object(install, "restore") as restore:
                shell.return_value.stdout = status
                with self.assertRaisesRegex(SystemExit, "already has data"):
                    install.setup_site(options(restore=Path("old.zip")))
                restore.assert_not_called()
                self.assertEqual(shell.call_count, 1)

    def test_rollback(self):
        with patch("subprocess.check_output", return_value=b""):
            config = install.new_config()
        config.update(install.access(options(local=True), {}))
        install.write_env("", config)
        original = install.ENV.read_bytes()
        with patch.object(install, "running", return_value=True), \
                patch.object(sys, "argv", ["install", "--proxy", "blog.example"]), \
                patch.object(install, "start_site", side_effect=[subprocess.CalledProcessError(1, "docker"), True]) as start:
            with self.assertRaises(subprocess.CalledProcessError):
                install.main()
        self.assertEqual(install.ENV.read_bytes(), original)
        self.assertEqual(start.call_args.args[0], config)

    def test_failed_retry_keeps_uninitialized_site_offline(self):
        with patch("subprocess.check_output", return_value=b""):
            config = install.new_config()
        config.update(install.access(options(local=True), {}))
        install.write_env("", config)
        original = install.ENV.read_bytes()
        archive = install.ENV.with_name("broken.zip")
        archive.write_bytes(b"not a zip")
        with patch.object(sys, "argv", ["install", "--port", "8001", "--restore", str(archive)]), \
                patch.object(install, "compose") as compose, \
                patch.object(install, "start_site", side_effect=subprocess.CalledProcessError(1, "docker")) as start:
            compose.return_value.stdout = b""
            with self.assertRaises(subprocess.CalledProcessError):
                install.main()
        self.assertEqual(install.ENV.read_bytes(), original)
        start.assert_called_once()
        compose.assert_called_with("stop", "proxy")

    def test_summary(self):
        install.summary(dict(WEB_PORT="8012", DJANGO_ALLOWED_HOSTS="blog.example",
                             DJANGO_EMAIL_BACKEND=install.MAIL_OFF), False)
        output = sys.stdout.getvalue()
        for text in ("http://127.0.0.1:8012", "https://blog.example/admin/", "backup_blog",
                     "createsuperuser", "Email is off", "nginx -t", "X-Forwarded-Proto https", ".env"):
            self.assertIn(text, output)
