import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vncdotool.secret import SecretError, Secrets, parse_declaration

VALUE = "hunter2"


def python(code: str) -> str:
    return shlex.join([sys.executable, "-c", code])


class TestSources(unittest.TestCase):
    def read(self, source: str) -> str:
        return Secrets({"LOGIN": source}).value("LOGIN")

    def test_file_strips_one_trailing_newline(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "login"
            path.write_text(VALUE + "\n\n")
            self.assertEqual(self.read(f"file:{path}"), VALUE + "\n")

    def test_cmd_reads_stdout_without_a_shell(self) -> None:
        self.assertEqual(self.read("cmd:" + python(f"print({VALUE!r}); print('$HOME', end='')")), VALUE + "\n$HOME")

    def test_cmd_gets_no_stdin(self) -> None:
        self.assertEqual(self.read("cmd:" + python("import sys; print(repr(sys.stdin.read()))")), "''")

    def test_keychain_asks_the_credential_store(self) -> None:
        keyring = mock.Mock(**{"get_password.return_value": VALUE})
        with mock.patch.dict("sys.modules", {"keyring": keyring}):
            self.assertEqual(self.read("keychain:vnc/lab"), VALUE)
        keyring.get_password.assert_called_once_with("vnc", "lab")

    def test_keychain_service_may_hold_a_slash(self) -> None:
        keyring = mock.Mock(**{"get_password.return_value": VALUE})
        with mock.patch.dict("sys.modules", {"keyring": keyring}):
            self.read("keychain:https://lab/admin")
        keyring.get_password.assert_called_once_with("https://lab", "admin")

    def test_a_value_is_read_once(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "login"
            path.write_text(VALUE)
            secrets = Secrets({"LOGIN": f"file:{path}"})
            secrets.value("LOGIN")
        self.assertEqual(secrets.value("LOGIN"), VALUE)


FAILING_SOURCES: dict[str, str] = {
    "unset_variable": "env:NO_SUCH_SECRET_615",
    "missing_file": "file:/nonexistent/615/login",
    "command_exits_non_zero": "cmd:" + python(f"print({VALUE!r}); raise SystemExit(3)"),
    "command_not_found": "cmd:no-such-command-615",
    "keychain_without_an_account": "keychain:vnc",
}


class RefusesAFailingSource:
    source: str

    def test_names_the_secret_and_source_but_never_a_value(self) -> None:
        with self.assertRaises(SecretError) as raised:
            Secrets({"LOGIN": self.source}).value("LOGIN")
        message = str(raised.exception)
        self.assertTrue(message.startswith(f"secret LOGIN from {self.source}: "), message)
        self.assertNotIn(VALUE, message.removeprefix(f"secret LOGIN from {self.source}: "))


class TestKeychain(unittest.TestCase):
    def test_without_the_extra_says_how_to_install_it(self) -> None:
        with mock.patch.dict("sys.modules", {"keyring": None}), self.assertRaisesRegex(SecretError, r"vncdotool\[keyring\]"):
            Secrets({"LOGIN": "keychain:vnc/lab"}).value("LOGIN")

    def test_a_missing_entry_is_refused(self) -> None:
        keyring = mock.Mock(**{"get_password.return_value": None})
        with mock.patch.dict("sys.modules", {"keyring": keyring}), self.assertRaisesRegex(SecretError, "no entry"):
            Secrets({"LOGIN": "keychain:vnc/lab"}).value("LOGIN")


class TestDeclaring(unittest.TestCase):
    def test_an_undeclared_name_names_no_declared_secret(self) -> None:
        secrets = Secrets.declared(["DB=cmd:true"], {"VNCDOTOOL_SECRET_LOGIN": VALUE})
        with self.assertRaises(SecretError) as raised:
            secrets.value("ADMIN")
        self.assertEqual(
            str(raised.exception),
            "no secret 'ADMIN' was declared at launch: set VNCDOTOOL_SECRET_ADMIN or pass --secret ADMIN=SOURCE",
        )

    def test_the_environment_declares_a_secret_by_its_value(self) -> None:
        self.assertEqual(Secrets.declared([], {"VNCDOTOOL_SECRET_CI_LOGIN": VALUE}).value("CI_LOGIN"), VALUE)

    def test_env_reads_the_prefixed_variable(self) -> None:
        secrets = Secrets.declared(["LOGIN=env:CI_LOGIN"], {})
        with mock.patch.dict("os.environ", {"VNCDOTOOL_SECRET_CI_LOGIN": VALUE, "CI_LOGIN": "unprefixed"}):
            self.assertEqual(secrets.value("LOGIN"), VALUE)

    def test_a_flag_beats_the_environment(self) -> None:
        secrets = Secrets.declared(["LOGIN=cmd:" + python("print('from-flag')")], {"VNCDOTOOL_SECRET_LOGIN": VALUE})
        self.assertEqual(secrets.value("LOGIN"), "from-flag")

    def test_a_declaration_keeps_everything_after_the_first_equals(self) -> None:
        self.assertEqual(parse_declaration("LOGIN=cmd:op read op://vault/item?a=b"),
                         ("LOGIN", "cmd:op read op://vault/item?a=b"))


REFUSED_DECLARATIONS: dict[str, str] = {
    "no_equals": "LOGIN",
    "empty_name": "=file:x",
    "name_with_a_dash": "MY-LOGIN=file:x",
    "unknown_source": "LOGIN=vault:x",
    "env_not_a_name": "LOGIN=env:CI-LOGIN",
    "bare_value": "LOGIN=hunter2",
    "empty_source": "LOGIN=file:",
}


class RefusesADeclaration:
    text: str

    def test_raises(self) -> None:
        with self.assertRaises(SecretError):
            parse_declaration(self.text)


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None) -> unittest.TestSuite:
    for name, source in FAILING_SOURCES.items():
        case = type(f"TestRefusesSource_{name}", (RefusesAFailingSource, unittest.TestCase), {"source": source})
        tests.addTests(loader.loadTestsFromTestCase(case))
    for name, text in REFUSED_DECLARATIONS.items():
        case = type(f"TestRefusesDeclaration_{name}", (RefusesADeclaration, unittest.TestCase), {"text": text})
        tests.addTests(loader.loadTestsFromTestCase(case))
    return tests


if __name__ == "__main__":
    unittest.main()
