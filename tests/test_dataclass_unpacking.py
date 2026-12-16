r"""Unit tests for recursive `@dataclass` unpacking, collision auto-prefixing, `Arg(group=...)` inheritance, and fused `@dataclass` `Command`s."""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

import pytest

from clio.agent import AgentResult
from clio.arg import Arg
from clio.cli import Cli
from clio.color import Colors
from clio.command import Command
from clio.help import HelpFormatter


@dataclass(frozen=True, slots=True)
class PointLeaf:
    x: int
    y: int

    @classmethod
    def parse(cls, raw: str) -> PointLeaf:
        a, b = raw.split(":", 1)
        return cls(int(a), int(b))


@dataclass(frozen=True, slots=True)
class LeafAuth:
    token: str = "dev-token"
    scopes: list[str] = field(default_factory=lambda: ["read"])


@dataclass(frozen=True, slots=True)
class MidNetwork:
    host: str = "127.0.0.1"
    auth: LeafAuth = field(default_factory=LeafAuth)
    anchor: Annotated[PointLeaf, Arg(parser=PointLeaf.parse)] = field(default_factory=lambda: PointLeaf(0, 0))


@dataclass(frozen=True, slots=True)
class OuterService:
    service_name: str
    net: MidNetwork = field(default_factory=MidNetwork)

    def __call__(self, dry_check: bool = False) -> dict[str, Any]:
        return {
            "service_name": self.service_name,
            "host": self.net.host,
            "token": self.net.auth.token,
            "scopes": self.net.auth.scopes,
            "anchor": self.net.anchor,
            "dry_check": dry_check,
        }

    def inspect_net(self, tag: str = "v1") -> tuple[str, str, str, str]:
        return (self.service_name, self.net.host, self.net.auth.token, tag)


def test_recursive_three_level_nested_dataclass_unpacking_and_defaults(
    capsys: pytest.CaptureFixture[str],
) -> None:
    custom_default = OuterService(
        service_name="edge",
        net=MidNetwork(host="10.0.0.5", auth=LeafAuth(token="preset-tok")),
    )

    def run_fn(svc: OuterService = custom_default) -> OuterService:
        """Run with recursively nested default_instance."""
        return svc

    fn_cli = Cli(prog="recfn", command=run_fn, enable_agent_flags=True)
    # Parameter dataclass required fields without defaults become required `--flags`,
    # while here `custom_default` provides defaults for every level recursively.
    assert fn_cli.run([]) == custom_default
    updated = fn_cli.run(["--host", "10.0.0.9", "--token", "live-tok", "--anchor", "3:4"])
    assert updated.service_name == "edge" and updated.net.host == "10.0.0.9"
    assert updated.net.auth.token == "live-tok" and updated.net.anchor == PointLeaf(3, 4)

    dc_cli = Cli(prog="recdc", command=OuterService, enable_agent_flags=True)
    res = dc_cli.run(["api", "--host", "prod.internal", "--token", "sec", "--scopes", "r", "w", "--dry-check"])
    assert res == {
        "service_name": "api",
        "host": "prod.internal",
        "token": "sec",
        "scopes": ["r", "w"],
        "anchor": PointLeaf(0, 0),
        "dry_check": True,
    }
    dry = dc_cli.run(["api", "--host", "dry.local", "--dry-run"])
    assert isinstance(dry, AgentResult) and dry.arguments is not None
    assert dry.arguments["net"] == MidNetwork(host="dry.local")
    capsys.readouterr()

    bm_cli = Cli(prog="recbm", command=Command.from_method(OuterService, "inspect_net"))
    assert bm_cli.run(["billing", "--host", "db.local", "--token", "t9", "--tag", "v2"]) == (
        "billing",
        "db.local",
        "t9",
        "v2",
    )


def test_optional_none_dataclass_lazy_hydration_and_conditional_required(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)

    @dataclass(frozen=True, slots=True)
    class TlsConfig:
        cert: Annotated[Path, Arg(env="TEST_TLS_CERT")]
        key: Path
        verify: bool = True

    @dataclass(frozen=True, slots=True)
    class ServerSpec:
        host: str = "localhost"
        tls: TlsConfig | None = None

        def __call__(self) -> tuple[str, TlsConfig | None]:
            return (self.host, self.tls)

    def connect(target: str, tls: TlsConfig | None = None) -> tuple[str, TlsConfig | None]:
        """Connect to target with optional TLS configuration."""
        return (target, tls)

    cli = Cli(prog="conn", commands=[connect, ServerSpec], enable_agent_flags=True)

    assert cli.run(["connect", "db.local"]) == ("db.local", None)
    assert cli.run(["serverspec", "--host", "0.0.0.0"]) == ("0.0.0.0", None)
    assert cli.run(["connect", "db.local", "--cert", "a.pem", "--key", "b.pem"]) == (
        "db.local",
        TlsConfig(cert=Path("a.pem"), key=Path("b.pem"), verify=True),
    )
    assert cli.run(["serverspec", "--cert", "c.pem", "--key", "k.pem", "--no-verify"]) == (
        "localhost",
        TlsConfig(cert=Path("c.pem"), key=Path("k.pem"), verify=False),
    )

    with pytest.raises(SystemExit) as err_one:
        cli.run(["connect", "db.local", "--cert", "a.pem", "--json"])
    assert err_one.value.code == 2 and "--key" in json.loads(capsys.readouterr().out)["error"]["message"]

    with pytest.raises(SystemExit) as err_two:
        cli.run(["connect", "db.local", "--no-verify"])
    err_txt = capsys.readouterr().err
    assert err_two.value.code == 2 and "--cert" in err_txt and "--key" in err_txt

    monkeypatch.setenv("TEST_TLS_CERT", "env.pem")
    assert cli.run(["connect", "db.local", "--key", "k.pem"]) == (
        "db.local",
        TlsConfig(cert=Path("env.pem"), key=Path("k.pem"), verify=True),
    )
    with pytest.raises(SystemExit) as err_env:
        cli.run(["connect", "db.local", "--json"])
    assert err_env.value.code == 2 and "--key" in json.loads(capsys.readouterr().out)["error"]["message"]

    with pytest.raises(SystemExit) as help_exc:
        cli.run(["connect", "--help"])
    assert help_exc.value.code == 0
    capsys.readouterr()


def test_collision_auto_prefix_explicit_prefix_short_drop_and_env_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)

    @dataclass(frozen=True, slots=True)
    class DbCfg:
        host: str
        port: Annotated[int, Arg(short="-p", env="PORT")] = 5432
        pool_size: int = 8

    @dataclass(frozen=True, slots=True)
    class CacheCfg:
        host: str
        port: Annotated[int, Arg(short="-p", env="PORT")] = 6379
        ttl: int = 60

    @dataclass(frozen=True, slots=True)
    class RetryCfg:
        timeout: float = 5.0
        retries: int = 3

    def migrate(
        src: DbCfg,
        dst: CacheCfg,
        retry: RetryCfg = RetryCfg(),
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        """Migrate data between database and cache."""
        return {"src": src, "dst": dst, "retry": retry, "timeout": timeout}

    cli = Cli(prog="mig", command=migrate)
    assert cli.root_command is not None
    specs = {s.name: s for s in cli.root_command.get_parameter_specs()}

    expected = {
        "src_host",
        "dst_host",
        "src_port",
        "dst_port",
        "pool_size",
        "ttl",
        "timeout",
        "retry_timeout",
        "retries",
    }
    assert expected <= set(specs)
    assert not specs["src_host"].is_positional and specs["src_host"].is_required
    assert not specs["dst_host"].is_positional and specs["dst_host"].is_required
    assert specs["src_port"].option_flags == ("--src-port",) and specs["dst_port"].option_flags == ("--dst-port",)
    assert specs["src_port"].arg_meta is not None and specs["src_port"].arg_meta.env == "SRC_PORT"
    assert specs["dst_port"].arg_meta is not None and specs["dst_port"].arg_meta.env == "DST_PORT"

    monkeypatch.setenv("SRC_PORT", "5433")
    monkeypatch.setenv("DST_PORT", "6380")
    args = [
        "--src-host",
        "db1",
        "--dst-host",
        "redis1",
        "--pool-size",
        "16",
        "--timeout",
        "45.0",
        "--retry-timeout",
        "2.5",
    ]
    assert cli.run(args) == {
        "src": DbCfg(host="db1", port=5433, pool_size=16),
        "dst": CacheCfg(host="redis1", port=6380, ttl=60),
        "retry": RetryCfg(timeout=2.5, retries=3),
        "timeout": 45.0,
    }

    @dataclass(frozen=True, slots=True)
    class ExplicitPosCfg:
        target: Annotated[str, Arg(positional=True)]
        port: Annotated[int, Arg(short="-p", env="PORT")] = 8080

    def deploy(
        db: Annotated[ExplicitPosCfg, Arg(prefix="primary")],
        cache: Annotated[RetryCfg, Arg(prefix=True)] = RetryCfg(),
    ) -> tuple[ExplicitPosCfg, RetryCfg]:
        return (db, cache)

    monkeypatch.setenv("PRIMARY_PORT", "9090")
    p_cli = Cli(prog="dep", command=deploy)
    assert p_cli.root_command is not None
    p_specs = {s.name: s for s in p_cli.root_command.get_parameter_specs()}
    assert p_specs["primary_target"].is_positional and "-p" in p_specs["primary_port"].option_flags
    assert p_specs["primary_port"].arg_meta is not None and p_specs["primary_port"].arg_meta.env == "PRIMARY_PORT"
    assert p_cli.run(["my-db", "--cache-retries", "7"]) == (
        ExplicitPosCfg(target="my-db", port=9090),
        RetryCfg(timeout=5.0, retries=7),
    )


def test_arg_group_inheritance_and_inner_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLIO_AGENT", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(Colors, "ENABLED", False)

    @dataclass(frozen=True, slots=True)
    class InnerCert:
        ca: Annotated[str, Arg(group="TLS")] = "ca.pem"
        sni: str = "api.local"

    @dataclass(frozen=True, slots=True)
    class NetCfg:
        host: str = "127.0.0.1"
        cert: InnerCert = field(default_factory=InnerCert)

    @dataclass(frozen=True, slots=True)
    class PlainOpts:
        workers: int = 2

    def serve(
        net: Annotated[NetCfg, Arg(group="Network")] = NetCfg(),
        plain: PlainOpts = PlainOpts(),
    ) -> tuple[NetCfg, PlainOpts]:
        """Serve API."""
        return (net, plain)

    app = Cli(prog="srv", command=serve, formatter=HelpFormatter(max_width=90))
    help_text = app.format_help()
    md_text = app.to_markdown()

    # Outer group propagates to host and nested sni; inner group="TLS" overrides ca; unannotated stays in Options
    assert "╭─ Network " in help_text and "╭─ TLS " in help_text and "╭─ Options " in help_text
    assert "**Network**" in md_text and "**TLS**" in md_text and "**Options**" in md_text
    assert app.root_command is not None
    specs = {s.name: s for s in app.root_command.get_parameter_specs()}
    assert specs["host"].group == "Network" and specs["sni"].group == "Network"
    assert specs["ca"].group == "TLS" and specs["workers"].group is None


def test_frozen_slotted_dataclass_command_subclass_with_parameterized_call(
    capsys: pytest.CaptureFixture[str],
) -> None:
    @dataclass(frozen=True, slots=True)
    class StoreCfg:
        bucket: str = "default-bucket"
        region: str = "us-east-1"

    @dataclass(frozen=True, slots=True)
    class FrozenDeployCmd(Command):
        """Deploy an artifact using fused dataclass fields and __call__ parameters."""

        env: Literal["staging", "prod"] = "staging"
        threshold: float = 0.5
        store: StoreCfg = field(default_factory=StoreCfg)

        def __call__(self, artifact: Path, *, threshold: float | None = None, force: bool = False) -> dict[str, Any]:
            eff_th = self.threshold if threshold is None else threshold
            return {"artifact": artifact, "env": self.env, "threshold": eff_th, "store": self.store, "force": force}

    cli = Cli(prog="ship", commands=[FrozenDeployCmd], enable_agent_flags=True)
    res = cli.run(
        ["frozendeploycmd", "app.whl", "--env", "prod", "--threshold", "0.9", "--bucket", "releases", "--force"]
    )
    assert res == {
        "artifact": Path("app.whl"),
        "env": "prod",
        "threshold": 0.9,
        "store": StoreCfg(bucket="releases", region="us-east-1"),
        "force": True,
    }
    assert FrozenDeployCmd.run(["bundle.tar", "--region", "ap-southeast-2"])["store"] == StoreCfg(
        bucket="default-bucket", region="ap-southeast-2"
    )
    dry = cli.run(["frozendeploycmd", "pkg.whl", "--bucket", "b1", "--dry-run"])
    assert isinstance(dry, AgentResult) and dry.arguments is not None
    assert dry.arguments["store"] == StoreCfg(bucket="b1", region="us-east-1")
    assert dry.arguments["artifact"] == Path("pkg.whl")
    capsys.readouterr()
