from __future__ import annotations

import os
import re
import shlex
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path

ENV_PREFIX = "VNCDOTOOL_SECRET_"
SOURCES = ("env", "file", "keychain", "cmd")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


class SecretError(ValueError):
    pass


def parse_declaration(text: str) -> tuple[str, str]:
    name, equals, source = text.partition("=")
    if not equals or not NAME.match(name):
        raise SecretError(
            "--secret takes NAME=SOURCE, a NAME of letters, digits and _, not starting with a digit"
        )
    scheme, _, rest = source.partition(":")
    service, _, account = rest.rpartition("/")
    if scheme not in SOURCES or not rest or (scheme == "keychain" and not (service and account)):
        raise SecretError(
            "--secret takes NAME=SOURCE, a SOURCE of env:VAR, file:PATH, keychain:SERVICE/ACCOUNT or cmd:COMMAND"
        )
    if scheme == "env" and not NAME.match(rest):
        raise SecretError(
            f"--secret {name}: env:VAR reads {ENV_PREFIX}VAR, a VAR of letters, digits and _, not starting with a digit"
        )
    return name, source


def read_source(source: str) -> str:
    scheme, _, rest = source.partition(":")
    if scheme == "env":
        variable = ENV_PREFIX + rest
        if variable not in os.environ:
            raise SecretError(f"{variable} is not set")
        return os.environ[variable]
    if scheme == "file":
        try:
            return Path(rest).expanduser().read_text(encoding="utf-8").removesuffix("\n")
        except OSError as exc:
            raise SecretError(exc.strerror or type(exc).__name__) from None
        except UnicodeDecodeError:
            raise SecretError("the value is not UTF-8 text") from None
    if scheme == "keychain":
        return read_keychain(rest)
    return read_command(rest)


def read_keychain(entry: str) -> str:
    service, _, account = entry.rpartition("/")
    try:
        import keyring
    except ImportError:
        raise SecretError(
            "keychain needs the keyring package: pip install 'vncdotool[keyring]'"
        ) from None
    try:
        value = keyring.get_password(service, account)
    except Exception as exc:
        raise SecretError(f"the credential store failed: {type(exc).__name__}") from None
    if value is None:
        raise SecretError(
            f"the credential store has no entry for service {service!r}, account {account!r}"
        )
    return value


def read_command(command: str) -> str:
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise SecretError(f"cannot split the command: {exc}") from None
    if not argv:
        raise SecretError("the command is empty")
    try:
        done = subprocess.run(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, encoding="utf-8"
        )
    except OSError as exc:
        raise SecretError(f"cannot run {argv[0]}: {exc.strerror or type(exc).__name__}") from None
    except UnicodeDecodeError:
        raise SecretError("the value is not UTF-8 text") from None
    if done.returncode != 0:
        raise SecretError(f"{argv[0]} exited {done.returncode}")
    return done.stdout.removesuffix("\n")


class Secrets:
    def __init__(
        self, sources: Mapping[str, str] | None = None, values: Mapping[str, str] | None = None
    ) -> None:
        self.sources = dict(sources or {})
        self.values = dict(values or {})

    @classmethod
    def declared(
        cls, declarations: Iterable[str], environ: Mapping[str, str] | None = None
    ) -> Secrets:
        environ = os.environ if environ is None else environ
        values = {
            name[len(ENV_PREFIX) :]: value
            for name, value in environ.items()
            if name.startswith(ENV_PREFIX) and NAME.match(name[len(ENV_PREFIX) :])
        }
        sources = dict(parse_declaration(text) for text in declarations)
        for name in sources:
            values.pop(name, None)
        return cls(sources, values)

    def value(self, name: str) -> str:
        if name not in self.values:
            if name not in self.sources:
                raise SecretError(
                    f"no secret {name!r} was declared at launch: set {ENV_PREFIX}{name} or pass --secret {name}=SOURCE"
                )
            try:
                self.values[name] = read_source(self.sources[name])
            except SecretError as exc:
                raise SecretError(f"secret {name} from {self.sources[name]}: {exc}") from None
        return self.values[name]
