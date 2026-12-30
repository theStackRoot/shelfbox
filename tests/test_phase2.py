"""Unit tests for validation, provider config, and remote profile generation."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT_ROOT / "shelfbox"
LOADER = importlib.machinery.SourceFileLoader("shelfbox_cli_p2", str(SCRIPT))
SPEC = importlib.util.spec_from_loader("shelfbox_cli_p2", LOADER)
sb = importlib.util.module_from_spec(SPEC)
sys.modules["shelfbox_cli_p2"] = sb
LOADER.exec_module(sb)

OLD_REF = (
    "nousresearch/hermes-agent:v1.0.8@sha256:"
    "9e2becbb852d515be0261ae813bffbfc5bd0389446e90e7518f93b4d58be90a0"
)


def make_project(tmp: Path, extra_env: str = "") -> sb.Project:
    for name in ("compose.yaml", "compose.caddy.yaml", "compose.tailscale.yaml"):
        (tmp / name).write_text(
            (PROJECT_ROOT / name).read_text(encoding="utf-8"), encoding="utf-8"
        )
    project = sb.Project(tmp)
    (tmp / ".env").write_text(
        f"HERMES_IMAGE={OLD_REF}\nHERMES_WEBAPP_PORT=9120\n{extra_env}",
        encoding="utf-8",
    )
    os.chmod(tmp / ".env", 0o600)
    return project


def ok_proc() -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["compose"], 0, b"", b"")


def state_basic(**overrides):
    state = {
        "webapp": {
            "enabled": True,
            "host": "0.0.0.0",
            "port": 9120,
            "public_url": "",
        },
        "trusted_proxies": [],
        "disabled_plugins": [],
        "basic_configured": True,
        "oidc": {
            "issuer": "",
            "client_id": "",
            "scopes": "",
            "secret_present": False,
            "config_issuer": "",
            "config_client_id": "",
            "config_scopes": "",
        },
        "oauth": {
            "client_id": "",
            "portal_url": "",
            "config_client_id": "",
            "config_portal_url": "",
        },
        "registration": None,
        "config_mode": 0o600,
        "env_mode": 0o600,
        "config_path": "/opt/data/config.yaml",
    }
    state.update(overrides)
    return state


class ValidatorTests(unittest.TestCase):
    def test_domain_validation(self):
        self.assertEqual(sb.validate_domain("Hermes.Example.COM"), "hermes.example.com")
        for bad in (
            "",
            "localhost",
            "127.0.0.1",
            "http://example.com",
            "example.com/path",
            "-bad.example.com",
            "bad-.example.com",
            "single",
            "a..b.com",
        ):
            with self.subTest(bad=bad), self.assertRaises(sb.ShelfBoxError):
                sb.validate_domain(bad)

    def test_public_url_validation(self):
        self.assertEqual(
            sb.validate_public_url("https://Hermes.Example.com/"),
            "https://hermes.example.com",
        )
        for bad in (
            "",
            "http://hermes.example.com",
            "https://127.0.0.1",
            "https://localhost",
            "https://user:pass@hermes.example.com",
            "https://hermes.example.com/path",
            "https://hermes.example.com?x=1",
            "https://hermes.example.com#frag",
            "https://hermes.example.com:0",
            "https://hermes example.com",
            "https://0.0.0.0",
            "https://224.0.0.1",
        ):
            with self.subTest(bad=bad), self.assertRaises(sb.ShelfBoxError):
                sb.validate_public_url(bad)

    def test_issuer_and_http_url_validation(self):
        self.assertEqual(
            sb.validate_issuer_url("https://idp.example.com/realms/hermes/"),
            "https://idp.example.com/realms/hermes",
        )
        self.assertEqual(
            sb.validate_issuer_url("http://127.0.0.1:8080/realms/hermes"),
            "http://127.0.0.1:8080/realms/hermes",
        )
        for bad in (
            "http://idp.example.com/realms/hermes",
            "https://user:pass@idp.example.com",
            "https://idp.example.com/?a=1",
            "https://idp.example.com/#frag",
            "ftp://idp.example.com",
        ):
            with self.subTest(bad=bad), self.assertRaises(sb.ShelfBoxError):
                sb.validate_issuer_url(bad)

    def test_edge_subnet_and_trusted_proxies(self):
        self.assertEqual(sb.canonical_edge_subnet("10.20.30.0/29"), "10.20.30.0/29")
        self.assertEqual(str(sb.validate_edge_subnet("172.30.0.0/24")), "172.30.0.0/24")
        with tempfile.TemporaryDirectory() as tmp_name:
            route_file = Path(tmp_name) / "route"
            route_file.write_text(
                "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
                "br-123\t00001EAC\t00000000\t0001\t0\t0\t0\t00FFFFFF\n",
                encoding="utf-8",
            )
            parsed = sb.host_route_subnets((str(route_file),))
            self.assertEqual([str(item) for item in parsed], ["172.30.0.0/24"])
            project = make_project(Path(tmp_name))
            with mock.patch.object(
                sb, "host_route_subnets", return_value=parsed
            ):
                self.assertEqual(sb.select_edge_subnet(project), "172.31.0.0/24")
                with self.assertRaises(sb.ShelfBoxError):
                    sb.select_edge_subnet(project, "172.30.0.0/24")
        for bad in (
            "0.0.0.0/0",
            "8.8.8.0/24",
            "172.30.0.1/24",
            "172.30.0.0/23",
            "172.30.0.0/30",
            "172.30.0.0/31",
            "127.0.0.0/24",
            "not-a-subnet",
        ):
            with self.subTest(bad=bad), self.assertRaises(sb.ShelfBoxError):
                sb.validate_edge_subnet(bad)
        self.assertEqual(
            sb.validate_trusted_proxies(["172.30.0.2/32", "10.0.0.0/24"]),
            ["172.30.0.2", "10.0.0.0/24"],
        )
        for bad in (
            ["0.0.0.0/0"],
            ["*"],
            ["10.0.0.0/8"],
            ["::/0"],
            ["not-an-ip"],
            "172.30.0.2/32",
            [str(index) + ".0.0.0/24" for index in range(40)],
        ):
            with self.subTest(bad=bad), self.assertRaises(sb.ShelfBoxError):
                sb.validate_trusted_proxies(bad)

    def test_tailscale_hostname_key_and_public_url(self):
        self.assertEqual(sb.validate_tailscale_hostname("Hermes-1"), "hermes-1")
        for bad in ("", "localhost", "-hermes", "hermes-", "hermes.local", "12345", "a" * 64):
            with self.subTest(bad=bad), self.assertRaises(sb.ShelfBoxError):
                sb.validate_tailscale_hostname(bad)
        self.assertEqual(
            sb.validate_tailscale_auth_key("tskey-auth-testkey123"),
            "tskey-auth-testkey123",
        )
        for bad in (
            "",
            "tskey auth key",
            "--advertise-exit-node",
            "tskey-auth-test\ninjected",
            "not-a-key",
        ):
            with self.subTest(bad=bad), self.assertRaises(sb.ShelfBoxError):
                sb.validate_tailscale_auth_key(bad)
        self.assertEqual(
            sb.validate_public_url_for_hostname(
                "https://hermes.tailnet.ts.net", "hermes"
            ),
            "https://hermes.tailnet.ts.net",
        )
        with self.assertRaises(sb.ShelfBoxError):
            sb.validate_public_url_for_hostname("https://other.tailnet.ts.net", "hermes")

    def test_email_scopes_and_leeway(self):
        self.assertEqual(sb.validate_email("admin@example.com"), "admin@example.com")
        for bad in ("not-an-email", "admin@example.com#comment"):
            with self.subTest(bad=bad), self.assertRaises(sb.ShelfBoxError):
                sb.validate_email(bad)
        self.assertEqual(
            sb.validate_scopes("openid  profile email"), "openid profile email"
        )
        with self.assertRaises(sb.ShelfBoxError):
            sb.validate_scopes("profile email")
        with self.assertRaises(sb.ShelfBoxError):
            sb.validate_scopes("openid bad;scope")
        self.assertEqual(sb.validate_leeway(60), 60)
        self.assertEqual(sb.validate_leeway("0"), 0)
        for bad in (-1, 301, "nan", "inf", "x"):
            with self.subTest(bad=bad), self.assertRaises(sb.ShelfBoxError):
                sb.validate_leeway(bad)

    def test_oidc_secret_validation(self):
        self.assertEqual(sb.validate_oidc_secret("a secret value"), "a secret value")
        for bad in ("", "bad\nvalue", "bad\x00value"):
            with self.subTest(bad=bad), self.assertRaises(sb.ShelfBoxError):
                sb.validate_oidc_secret(bad)


class RenderAndEnvTests(unittest.TestCase):
    def test_render_caddyfile_modes(self):
        text = sb.render_caddyfile(
            "hermes.example.com",
            "hermes:9120",
            tls_mode="letsencrypt",
            email="admin@example.com",
        )
        self.assertIn("admin off", text)
        self.assertIn("protocols h1 h2", text)
        self.assertIn("hermes.example.com {", text)
        self.assertIn("tls admin@example.com", text)
        self.assertIn("reverse_proxy hermes:9120", text)
        self.assertIn("header_up Host {host}", text)
        internal = sb.render_caddyfile(
            "hermes.example.com", "hermes:9120", tls_mode="internal"
        )
        self.assertIn("tls internal", internal)
        provided = sb.render_caddyfile(
            "hermes.example.com",
            "hermes:9120",
            tls_mode="provided",
            cert_path="/etc/caddy/tls/cert.pem",
            key_path="/etc/caddy/tls/key.pem",
        )
        self.assertIn("tls /etc/caddy/tls/cert.pem /etc/caddy/tls/key.pem", provided)
        with self.assertRaises(sb.ShelfBoxError):
            sb.render_caddyfile("hermes.example.com", "hermes:9120; rm -rf /")
        with self.assertRaises(sb.ShelfBoxError):
            sb.render_caddyfile("hermes.example.com", "hermes:9120", tls_mode="bad")
        custom = sb.render_caddyfile(
            "hermes.example.com",
            "hermes-edge:9120",
            tls_mode="internal",
            http_port=8080,
            https_port=8443,
        )
        self.assertIn("http_port 8080", custom)
        self.assertIn("https_port 8443", custom)
        self.assertIn("https://hermes.example.com:8443 {", custom)
        self.assertIn("http://hermes.example.com:8080 {", custom)
        self.assertIn("redir https://hermes.example.com:8443{uri} permanent", custom)
        with self.assertRaises(sb.ShelfBoxError):
            sb.render_caddyfile(
                "hermes.example.com",
                "hermes-edge:9120",
                tls_mode="letsencrypt",
                http_port=8080,
                https_port=8443,
            )
        with self.assertRaises(sb.ShelfBoxError):
            sb.render_caddyfile(
                "hermes.example.com",
                "hermes-edge:9120",
                tls_mode="internal",
                http_port=8443,
                https_port=8443,
            )

    def test_render_tailscale_serve_has_no_funnel(self):
        text = sb.render_tailscale_serve()
        payload = json.loads(text)
        self.assertNotIn("AllowFunnel", payload)
        self.assertNotIn("funnel", text.lower())
        self.assertEqual(payload["TCP"]["443"]["HTTPS"], True)
        web = payload["Web"]["${TS_CERT_DOMAIN}:443"]
        self.assertEqual(
            web["Handlers"]["/"]["Proxy"], "http://hermes-edge:9120"
        )
        self.assertFalse(sb._contains_funnel_key(payload))
        payload["AllowFunnel"] = {"x:443": True}
        self.assertTrue(sb._contains_funnel_key(payload))

    def test_write_env_values_updates_removes_and_preserves_mode(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "# keep comment\nSHELBOX_REMOTE_MODE=local\nOLD_KEY=gone\n",
            )
            before = project.env_file.read_text(encoding="utf-8")
            self.assertIn("# keep comment", before)
            sb.write_env_values(
                project,
                {
                    "SHELBOX_REMOTE_MODE": "caddy",
                    "COMPOSE_FILE": "compose.yaml:compose.caddy.yaml",
                },
                remove=("OLD_KEY",),
            )
            text = project.env_file.read_text(encoding="utf-8")
            self.assertIn("# keep comment", text)
            self.assertIn("SHELBOX_REMOTE_MODE=caddy", text)
            self.assertIn("COMPOSE_FILE=compose.yaml:compose.caddy.yaml", text)
            self.assertNotIn("OLD_KEY", text)
            self.assertEqual(stat.S_IMODE(project.env_file.stat().st_mode), 0o600)
            with self.assertRaises(sb.ShelfBoxError):
                sb.write_env_values(project, {"BAD": "line\ntwo"})

    def test_compose_overrides_have_expected_security_controls(self):
        caddy = (PROJECT_ROOT / "compose.caddy.yaml").read_text(encoding="utf-8")
        tailscale = (PROJECT_ROOT / "compose.tailscale.yaml").read_text(encoding="utf-8")
        self.assertIn("cap_drop:", caddy)
        self.assertIn("NET_BIND_SERVICE", caddy)
        self.assertIn("no-new-privileges:true", caddy)
        self.assertNotIn("privileged: true", caddy)
        self.assertIn("internal: true", caddy)
        self.assertIn("cap_drop:", tailscale)
        self.assertIn("NET_ADMIN", tailscale)
        self.assertIn("DAC_READ_SEARCH", tailscale)
        self.assertIn("/dev/net/tun", tailscale)
        self.assertIn('TS_USERSPACE: "false"', tailscale)
        lowered = tailscale.lower()
        self.assertNotIn("allowfunnel", lowered)
        self.assertNotIn("funnel:", lowered)
        self.assertNotIn("privileged: true", tailscale)


@unittest.skipUnless(shutil.which("docker"), "requires Docker CLI for Compose resolution")
class ProviderConfigTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(sb, "probe_hermes_image")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_provider_config_problem_cases(self):
        self.assertIsNone(sb.provider_config_problem(state_basic(), "basic"))
        bad_basic = state_basic(basic_configured=False)
        self.assertIn("basic username", sb.provider_config_problem(bad_basic, "basic"))
        disabled = state_basic(disabled_plugins=["dashboard_auth/basic"])
        self.assertIn("disabled", sb.provider_config_problem(disabled, "basic"))

        oidc_state = state_basic(
            disabled_plugins=["dashboard_auth/basic", "dashboard_auth/nous"],
            oidc={
                "issuer": "https://idp.example.com/realms/hermes",
                "client_id": "hermes-web",
                "scopes": "openid profile email",
                "secret_present": True,
            },
        )
        self.assertIsNone(sb.provider_config_problem(oidc_state, "self-hosted"))
        missing = state_basic(
            disabled_plugins=["dashboard_auth/basic"],
            oidc={"issuer": "", "client_id": ""},
        )
        self.assertIn("issuer", sb.provider_config_problem(missing, "self-hosted"))
        basic_on = state_basic(
            oidc={
                "issuer": "https://idp.example.com/realms/hermes",
                "client_id": "hermes-web",
            }
        )
        self.assertIsNone(sb.provider_config_problem(basic_on, "self-hosted"))

        nous_state = state_basic(
            disabled_plugins=["dashboard_auth/basic", "dashboard_auth/self_hosted"],
            oauth={"client_id": "agent:abc", "config_client_id": "agent:abc"},
            registration={
                "own_client": True,
                "client_id": "agent:abc",
                "portal": "https://portal.nousresearch.com",
                "callback": "https://hermes.example.com/auth/callback",
            },
        )
        self.assertIsNone(sb.provider_config_problem(nous_state, "nous"))
        no_reg = state_basic(
            disabled_plugins=["dashboard_auth/basic"],
            oauth={"client_id": "", "config_client_id": ""},
        )
        self.assertIn("registration", sb.provider_config_problem(no_reg, "nous"))

    def test_set_provider_self_hosted_keeps_secret_out_of_env_and_args(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            env_before = project.env_file.read_bytes()
            captured = {}
            applied = {}

            def fake_apply(proj, payload):
                applied.update(payload)
                return state_basic()

            state = state_basic(
                disabled_plugins=["dashboard_auth/basic", "dashboard_auth/nous"],
                oidc={
                    "issuer": "https://idp.example.com/realms/hermes",
                    "client_id": "hermes-web",
                    "scopes": "openid profile email",
                    "secret_present": True,
                },
            )
            with mock.patch.object(sb, "hermes_config_state", return_value=state), \
                 mock.patch.object(sb, "container_details", return_value={"running": False}), \
                 mock.patch.object(sb, "hermes_apply", side_effect=fake_apply), \
                 mock.patch.object(sb, "hermes_command") as helper_cmd:
                result = sb.set_provider(
                    project,
                    "self-hosted",
                    issuer="https://idp.example.com/realms/hermes/",
                    client_id="hermes-web",
                    scopes="openid profile email",
                    client_secret="very-secret-value",
                )
            self.assertEqual(applied["provider"], "self-hosted")
            self.assertEqual(applied["oidc"]["issuer"], "https://idp.example.com/realms/hermes")
            self.assertEqual(applied["oidc_secret"], "very-secret-value")
            self.assertNotIn("trusted_proxies", applied)
            self.assertEqual(sb.env_get(project, "SHELBOX_PROVIDER"), "self-hosted")
            self.assertNotIn("very-secret-value", project.env_file.read_text(encoding="utf-8"))
            formatted = sb.format_provider_show(
                {
                    "expected": "self-hosted",
                    "state": state,
                    "problem": None,
                }
            )
            self.assertNotIn("very-secret-value", formatted)
            self.assertIn("Client secret : configured", formatted)
            helper_cmd.assert_not_called()
            self.assertEqual(result, state)
            del env_before

    def test_set_provider_rejects_basic_while_remote_active(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name), "SHELBOX_REMOTE_MODE=caddy\nSHELBOX_PROVIDER=self-hosted\n"
            )
            with self.assertRaises(sb.ShelfBoxError) as caught:
                sb.set_provider(project, "basic")
            self.assertIn("local", str(caught.exception))

    def test_set_provider_nous_requires_registration_and_writes_env(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            registered_state = state_basic(
                oauth={
                    "client_id": "agent:abc",
                    "portal_url": "https://portal.nousresearch.com",
                    "config_client_id": "agent:abc",
                    "config_portal_url": "https://portal.nousresearch.com",
                },
                registration={
                    "own_client": True,
                    "client_id": "agent:abc",
                    "portal": "https://portal.nousresearch.com",
                    "callback": "https://hermes.example.com/auth/callback",
                },
            )
            applied = []

            def fake_apply(proj, payload):
                applied.append(dict(payload))
                return registered_state

            with mock.patch.object(
                sb, "hermes_config_state", return_value=registered_state
            ), mock.patch.object(sb, "container_details", return_value={"running": False}), \
                 mock.patch.object(sb, "hermes_apply", side_effect=fake_apply), \
                 mock.patch.object(
                     sb, "hermes_command", return_value=ok_proc()
                 ) as helper_cmd:
                sb.set_provider(
                    project,
                    "nous",
                    public_url="https://hermes.example.com",
                    portal_url="https://portal.nousresearch.com",
                )
            helper_cmd.assert_called_once()
            args = helper_cmd.call_args.args[1]
            self.assertEqual(args[:2], ["webapp", "register"])
            self.assertIn("--public-url", args)
            self.assertIn("https://hermes.example.com", args)
            self.assertEqual(applied[-1]["provider"], "nous")
            self.assertEqual(applied[-1]["public_url"], "https://hermes.example.com")
            self.assertNotIn("nous", applied[-1])
            self.assertEqual(sb.env_get(project, "SHELBOX_PROVIDER"), "nous")

    def test_failed_nous_registration_restores_env_and_config(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            before = project.env_file.read_bytes()
            failed = subprocess.CompletedProcess(
                ["hermes"], 1, b"", b"You're not logged into Nous Portal"
            )
            with mock.patch.object(sb, "hermes_config_state", return_value=state_basic()), \
                 mock.patch.object(sb, "container_details", return_value={"running": False}), \
                 mock.patch.object(sb, "hermes_apply", return_value=state_basic()), \
                 mock.patch.object(sb, "hermes_command", return_value=failed):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.set_provider(
                        project, "nous", public_url="https://hermes.example.com"
                    )
            self.assertIn("registration failed", str(caught.exception))
            self.assertIn("auth add nous", str(caught.exception))
            self.assertEqual(project.env_file.read_bytes(), before)


class HelperHardeningTests(unittest.TestCase):
    def test_hermes_helper_uses_no_network_while_commands_can_use_egress(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            with mock.patch.object(sb, "project_volume_name", return_value="vol"), \
                 mock.patch.object(sb, "docker", return_value=ok_proc()):
                helper_cmd = sb._hermes_volume_command(
                    project, ["python3", "-c", "pass"], network="none"
                )
                online_cmd = sb._hermes_volume_command(
                    project, ["hermes", "webapp", "register"], network=None
                )
            self.assertIn("--network", helper_cmd)
            self.assertEqual(helper_cmd[helper_cmd.index("--network") + 1], "none")
            self.assertNotIn("--network", online_cmd)


@unittest.skipUnless(shutil.which("docker"), "requires Docker CLI for Compose resolution")
class RemoteCaddyTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(sb, "host_route_subnets", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        probe = mock.patch.object(sb, "probe_hermes_image")
        probe.start()
        self.addCleanup(probe.stop)

    def _mock_caddy(self, project, *, state=None, running=True):
        state = state or state_basic(
            oidc={
                "issuer": "https://idp.example.com/realms/hermes",
                "client_id": "hermes-web",
                "scopes": "openid profile email",
                "secret_present": False,
            }
        )
        return state

    def test_caddy_apply_writes_private_files_env_and_trusted_proxy(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_PROVIDER=self-hosted\nSHELBOX_REMOTE_MODE=local\n",
            )
            state = self._mock_caddy(project)
            applied = []
            with mock.patch.object(sb, "_require_real_provider", return_value=state), \
                 mock.patch.object(sb, "host_port_in_use", return_value=False), \
                 mock.patch.object(sb, "container_details", return_value={"running": True}), \
                 mock.patch.object(
                     sb, "hermes_apply", side_effect=lambda proj, payload: applied.append(dict(payload)) or state
                 ), \
                 mock.patch.object(sb, "validate_caddyfile_with_image"), \
                 mock.patch.object(sb, "start_service"), \
                 mock.patch.object(sb, "wait_service_running"), \
                 mock.patch.object(
                     sb, "verify_runtime", return_value=[sb.Check("ok", True, "ok")]
                 ), \
                 mock.patch.object(sb, "compose_volume_name", return_value=None):
                result = sb.apply_remote_caddy(
                    project,
                    domain="hermes.example.com",
                    tls_mode="letsencrypt",
                    email="admin@example.com",
                )
            self.assertEqual(result["public_url"], "https://hermes.example.com")
            self.assertNotIn("proxy_ip", result)
            self.assertEqual(applied[-1]["public_url"], "https://hermes.example.com")
            self.assertEqual(applied[-1]["trusted_proxies"], ["172.30.0.0/24"])
            self.assertEqual(sb.env_get(project, "SHELBOX_REMOTE_MODE"), "caddy")
            self.assertEqual(
                sb.env_get(project, "COMPOSE_FILE"),
                "compose.yaml:compose.caddy.yaml",
            )
            self.assertEqual(sb.env_get(project, "SHELBOX_EDGE_SUBNET"), "172.30.0.0/24")
            self.assertIsNone(sb.env_get(project, "SHELBOX_PROXY_EDGE_IP"))
            self.assertIsNone(sb.env_get(project, "SHELBOX_HERMES_EDGE_IP"))
            self.assertEqual(sb.env_get(project, "SHELBOX_PUBLIC_URL"), "https://hermes.example.com")
            caddy_dir = project.root / ".shelbox" / "caddy"
            caddyfile = caddy_dir / "Caddyfile"
            self.assertTrue(caddyfile.is_file())
            self.assertIn("reverse_proxy hermes-edge:9120", caddyfile.read_text(encoding="utf-8"))
            self.assertNotIn("reverse_proxy hermes:9120", caddyfile.read_text(encoding="utf-8"))
            self.assertIn("tls admin@example.com", caddyfile.read_text(encoding="utf-8"))
            self.assertEqual(stat.S_IMODE(caddyfile.stat().st_mode), 0o600)
            for directory in (
                project.root / ".shelbox",
                caddy_dir,
                caddy_dir / "data",
                caddy_dir / "config",
                caddy_dir / "tls",
            ):
                self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(project.env_file.stat().st_mode), 0o600)

    def test_caddy_apply_custom_host_ports_and_image_override(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_PROVIDER=self-hosted\nSHELBOX_REMOTE_MODE=local\n"
                "SHELBOX_CADDY_IMAGE=caddy:2.11.9-alpine@sha256:" + "a" * 64 + "\n",
            )
            state = self._mock_caddy(project)
            with mock.patch.object(sb, "_require_real_provider", return_value=state), \
                 mock.patch.object(sb, "host_port_in_use", return_value=False), \
                 mock.patch.object(sb, "container_details", return_value={"running": True}), \
                 mock.patch.object(sb, "hermes_apply", return_value=state), \
                 mock.patch.object(sb, "validate_caddyfile_with_image") as validate_image, \
                 mock.patch.object(sb, "start_service"), \
                 mock.patch.object(sb, "wait_service_running"), \
                 mock.patch.object(
                     sb, "verify_runtime", return_value=[sb.Check("ok", True, "ok")]
                 ), \
                 mock.patch.object(sb, "compose_volume_name", return_value=None):
                result = sb.apply_remote_caddy(
                    project,
                    domain="hermes.example.com",
                    tls_mode="internal",
                    http_port=8080,
                    https_port=8443,
                )
            self.assertEqual(result["public_url"], "https://hermes.example.com:8443")
            self.assertEqual(result["http_port"], 8080)
            self.assertEqual(result["https_port"], 8443)
            self.assertEqual(sb.env_get(project, "SHELBOX_CADDY_HTTP_PORT"), "8080")
            self.assertEqual(sb.env_get(project, "SHELBOX_CADDY_HTTPS_PORT"), "8443")
            text = (project.root / ".shelbox" / "caddy" / "Caddyfile").read_text(
                encoding="utf-8"
            )
            self.assertIn("http_port 8080", text)
            self.assertIn("https_port 8443", text)
            self.assertIn("reverse_proxy hermes-edge:9120", text)
            validate_image.assert_called_once()
            # configured_image honors the image override at the Docker boundary
            with mock.patch.object(sb, "_image_present", return_value=True), \
                 mock.patch.object(sb, "_pull_image") as pull:
                sb.ensure_image_available(
                    project,
                    sb.configured_image(project, "SHELBOX_CADDY_IMAGE", sb.CADDY_IMAGE),
                )
            pull.assert_not_called()

    def test_switching_from_tailscale_stops_old_profile_and_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_PROVIDER=self-hosted\n"
                "SHELBOX_REMOTE_MODE=tailscale\n"
                "COMPOSE_FILE=compose.yaml:compose.tailscale.yaml\n"
                "SHELBOX_PUBLIC_URL=https://hermes.example.com\n"
                "SHELBOX_EDGE_SUBNET=172.30.0.0/24\n"
                "SHELBOX_TAILSCALE_HOSTNAME=hermes\n",
            )
            old_env = project.env_file.read_bytes()
            ts_dir = project.root / ".shelbox" / "tailscale"
            ts_dir.mkdir(parents=True)
            old_serve = ts_dir / "serve.json"
            old_serve.write_text('{"old":"tailscale"}\n', encoding="utf-8")
            state = self._mock_caddy(project)
            compose_calls = []
            start_modes = []

            def fake_compose(proj, *args, **kwargs):
                compose_calls.append((args, sb.remote_mode(proj)))
                return ok_proc()

            def fake_start(proj, recreate=False):
                start_modes.append((sb.remote_mode(proj), recreate))

            with mock.patch.object(sb, "_require_real_provider", return_value=state), \
                 mock.patch.object(sb, "host_port_in_use", return_value=False), \
                 mock.patch.object(sb, "container_details", return_value={"running": True}), \
                 mock.patch.object(sb, "hermes_apply", return_value=state), \
                 mock.patch.object(sb, "validate_caddyfile_with_image"), \
                 mock.patch.object(sb, "project_volume_name", return_value="test-volume"), \
                 mock.patch.object(sb, "compose", side_effect=fake_compose), \
                 mock.patch.object(sb, "compose_volume_name", return_value="tailscale-vol"), \
                 mock.patch.object(sb, "start_service", side_effect=fake_start), \
                 mock.patch.object(sb, "wait_service_running"), \
                 mock.patch.object(
                     sb,
                     "verify_runtime",
                     side_effect=[
                         [sb.Check("webapp health", False, "boom")],
                         [sb.Check("webapp health", True, "ok")],
                     ],
                 ):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.apply_remote_caddy(
                        project, domain="hermes.example.com", tls_mode="internal"
                    )
            self.assertIn("previous configuration restored", str(caught.exception))
            down_calls = [
                call for call in compose_calls
                if call[0][:2] == ("down", "--remove-orphans")
            ]
            self.assertGreaterEqual(len(down_calls), 2)
            self.assertEqual(down_calls[0][1], "tailscale")
            self.assertEqual(down_calls[1][1], "caddy")
            self.assertEqual(project.env_file.read_bytes(), old_env)
            self.assertEqual(old_serve.read_text(encoding="utf-8"), '{"old":"tailscale"}\n')
            self.assertEqual(start_modes, [("caddy", True), ("tailscale", True)])

    def test_caddy_apply_provided_tls_copies_private_files(self):
        openssl = shutil.which("openssl")
        if not openssl:
            self.skipTest("openssl not available")
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            cert = root / "cert.pem"
            key = root / "key.pem"
            subprocess.run(
                [
                    openssl,
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-keyout",
                    str(key),
                    "-out",
                    str(cert),
                    "-days",
                    "1",
                    "-subj",
                    "/CN=hermes.example.com",
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            project = make_project(
                root, "SHELBOX_PROVIDER=self-hosted\nSHELBOX_REMOTE_MODE=local\n"
            )
            state = self._mock_caddy(project)
            with mock.patch.object(sb, "_require_real_provider", return_value=state), \
                 mock.patch.object(sb, "host_port_in_use", return_value=False), \
                 mock.patch.object(sb, "container_details", return_value={"running": False}), \
                 mock.patch.object(sb, "hermes_apply", return_value=state), \
                 mock.patch.object(sb, "validate_caddyfile_with_image"), \
                 mock.patch.object(sb, "start_service"), \
                 mock.patch.object(sb, "wait_service_running"), \
                 mock.patch.object(
                     sb, "verify_runtime", return_value=[sb.Check("ok", True, "ok")]
                 ), \
                 mock.patch.object(sb, "compose_volume_name", return_value=None):
                sb.apply_remote_caddy(
                    project,
                    domain="hermes.example.com",
                    tls_mode="provided",
                    cert_file=str(cert),
                    key_file=str(key),
                )
            caddy_dir = project.root / ".shelbox" / "caddy"
            for name in ("cert.pem", "key.pem"):
                path = caddy_dir / "tls" / name
                self.assertTrue(path.is_file())
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertIn(
                "tls /etc/caddy/tls/cert.pem /etc/caddy/tls/key.pem",
                (caddy_dir / "Caddyfile").read_text(encoding="utf-8"),
            )

    def test_caddy_preflight_failures_do_not_touch_env_or_files(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name), "SHELBOX_PROVIDER=self-hosted\nSHELBOX_REMOTE_MODE=local\n"
            )
            before = project.env_file.read_bytes()
            state = self._mock_caddy(project)
            with mock.patch.object(sb, "_require_real_provider", return_value=state), \
                 mock.patch.object(sb, "host_port_in_use", return_value=True):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.apply_remote_caddy(project, domain="hermes.example.com")
            self.assertIn("already in use", str(caught.exception))
            self.assertEqual(project.env_file.read_bytes(), before)
            self.assertFalse((project.root / ".shelbox").exists())

    def test_caddy_rejects_basic_provider_and_invalid_domain(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name), "SHELBOX_PROVIDER=self-hosted\nSHELBOX_REMOTE_MODE=local\n"
            )
            with self.assertRaises(sb.ShelfBoxError):
                sb.apply_remote_caddy(project, domain="localhost")
            with mock.patch.object(sb, "_require_real_provider", side_effect=sb.ShelfBoxError("real provider required")):
                with self.assertRaises(sb.ShelfBoxError):
                    sb.apply_remote_caddy(project, domain="hermes.example.com")

    def test_caddy_rolls_back_on_runtime_failure(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name), "SHELBOX_PROVIDER=self-hosted\nSHELBOX_REMOTE_MODE=local\n"
            )
            before = project.env_file.read_bytes()
            state = self._mock_caddy(project)
            with mock.patch.object(sb, "_require_real_provider", return_value=state), \
                 mock.patch.object(sb, "host_port_in_use", return_value=False), \
                 mock.patch.object(sb, "container_details", return_value={"running": True}), \
                 mock.patch.object(sb, "hermes_apply", return_value=state), \
                 mock.patch.object(sb, "validate_caddyfile_with_image"), \
                 mock.patch.object(sb, "start_service"), \
                 mock.patch.object(sb, "wait_service_running"), \
                 mock.patch.object(
                     sb,
                     "verify_runtime",
                     side_effect=[
                         [sb.Check("webapp health", False, "boom")],
                         [sb.Check("webapp health", True, "ok")],
                     ],
                 ), \
                 mock.patch.object(sb, "project_volume_name", return_value="test-volume"), \
                 mock.patch.object(sb, "compose", return_value=ok_proc()), \
                 mock.patch.object(sb, "compose_volume_name", return_value=None), \
                 mock.patch.object(sb, "public_listener_problems", return_value=[]):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.apply_remote_caddy(
                        project, domain="hermes.example.com", tls_mode="internal"
                    )
            self.assertIn("previous configuration restored", str(caught.exception))
            self.assertEqual(project.env_file.read_bytes(), before)
            self.assertFalse((project.root / ".shelbox").exists())


@unittest.skipUnless(shutil.which("docker"), "requires Docker CLI for Compose resolution")
class RemoteTailscaleTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(sb, "host_route_subnets", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        probe = mock.patch.object(sb, "probe_hermes_image")
        probe.start()
        self.addCleanup(probe.stop)

    def _state(self):
        return state_basic(
            oidc={
                "issuer": "https://idp.example.com/realms/hermes",
                "client_id": "hermes-web",
                "scopes": "openid profile email",
                "secret_present": False,
            }
        )

    def test_tailscale_apply_writes_serve_config_and_uses_stdin_key(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name), "SHELBOX_PROVIDER=self-hosted\nSHELBOX_REMOTE_MODE=local\n"
            )
            state = self._state()
            captured_keys = []
            applied = []
            key = "tskey-auth-testkey123"
            with mock.patch.object(sb, "_require_real_provider", return_value=state), \
                 mock.patch.object(sb, "check_tailscale_tun"), \
                 mock.patch.object(sb, "container_details", return_value={"running": True}), \
                 mock.patch.object(sb, "compose_volume_name", return_value=None), \
                 mock.patch.object(sb, "project_compose_name", return_value="project"), \
                 mock.patch.object(
                     sb, "hermes_apply", side_effect=lambda proj, payload: applied.append(dict(payload)) or state
                 ), \
                 mock.patch.object(sb, "ensure_image_available"), \
                 mock.patch.object(
                     sb, "write_tailscale_auth_key", side_effect=lambda proj, value: captured_keys.append(value)
                 ), \
                 mock.patch.object(sb, "start_service"), \
                 mock.patch.object(sb, "wait_tailscale_ready"), \
                 mock.patch.object(
                     sb, "verify_runtime", return_value=[sb.Check("ok", True, "ok")]
                 ):
                result = sb.apply_remote_tailscale(
                    project,
                    hostname="hermes",
                    auth_key=key,
                    public_url="https://hermes.tailnet.ts.net",
                )
            self.assertEqual(self._state()["oidc"]["issuer"], state["oidc"]["issuer"])
            self.assertEqual(captured_keys, [key])
            self.assertEqual(applied[-1]["public_url"], "https://hermes.tailnet.ts.net")
            self.assertEqual(applied[-1]["trusted_proxies"], ["172.30.0.0/24"])
            self.assertEqual(sb.env_get(project, "SHELBOX_REMOTE_MODE"), "tailscale")
            self.assertEqual(
                sb.env_get(project, "COMPOSE_FILE"),
                "compose.yaml:compose.tailscale.yaml",
            )
            self.assertEqual(sb.env_get(project, "SHELBOX_TAILSCALE_HOSTNAME"), "hermes")
            self.assertEqual(
                sb.env_get(project, "SHELBOX_PUBLIC_URL"),
                "https://hermes.tailnet.ts.net",
            )
            serve_path = project.root / ".shelbox" / "tailscale" / "serve.json"
            self.assertTrue(serve_path.is_file())
            self.assertEqual(stat.S_IMODE(serve_path.stat().st_mode), 0o600)
            self.assertEqual(
                stat.S_IMODE((project.root / ".shelbox").stat().st_mode), 0o700
            )
            serve = json.loads(serve_path.read_text(encoding="utf-8"))
            self.assertNotIn("AllowFunnel", serve)
            self.assertNotIn(key, serve_path.read_text(encoding="utf-8"))
            self.assertNotIn(key, project.env_file.read_text(encoding="utf-8"))
            self.assertNotIn(key, result["serve_config"])
            self.assertNotIn(key, json.dumps(applied))
            self.assertEqual(
                serve["Web"]["${TS_CERT_DOMAIN}:443"]["Handlers"]["/"]["Proxy"],
                "http://hermes-edge:9120",
            )

    def test_switching_from_caddy_stops_old_profile_and_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_PROVIDER=self-hosted\n"
                "SHELBOX_REMOTE_MODE=caddy\n"
                "COMPOSE_FILE=compose.yaml:compose.caddy.yaml\n"
                "SHELBOX_PUBLIC_URL=https://hermes.example.com\n"
                "SHELBOX_EDGE_SUBNET=172.30.0.0/24\n"
                "SHELBOX_CADDY_DOMAIN=hermes.example.com\n"
                "SHELBOX_CADDY_TLS_MODE=internal\n",
            )
            old_env = project.env_file.read_bytes()
            caddy_dir = project.root / ".shelbox" / "caddy"
            caddy_dir.mkdir(parents=True)
            caddyfile = caddy_dir / "Caddyfile"
            caddyfile.write_text("old caddy config\n", encoding="utf-8")
            state = self._state()
            compose_calls = []
            start_modes = []

            def fake_compose(proj, *args, **kwargs):
                compose_calls.append((args, sb.remote_mode(proj)))
                return ok_proc()

            def fake_start(proj, recreate=False):
                start_modes.append((sb.remote_mode(proj), recreate))

            with mock.patch.object(sb, "_require_real_provider", return_value=state), \
                 mock.patch.object(sb, "check_tailscale_tun"), \
                 mock.patch.object(sb, "container_details", return_value={"running": True}), \
                 mock.patch.object(sb, "project_volume_name", return_value="test-volume"), \
                 mock.patch.object(sb, "compose_volume_name", return_value=None), \
                 mock.patch.object(sb, "project_compose_name", return_value="project"), \
                 mock.patch.object(sb, "hermes_apply", return_value=state), \
                 mock.patch.object(sb, "compose", side_effect=fake_compose), \
                 mock.patch.object(sb, "ensure_image_available"), \
                 mock.patch.object(sb, "write_tailscale_auth_key"), \
                 mock.patch.object(sb, "start_service", side_effect=fake_start), \
                 mock.patch.object(
                     sb,
                     "wait_tailscale_ready",
                     side_effect=sb.ShelfBoxError("login failed"),
                 ), \
                 mock.patch.object(
                     sb, "verify_runtime", return_value=[sb.Check("ok", True, "ok")]
                 ), \
                 mock.patch.object(sb, "remove_aux_volume"):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.apply_remote_tailscale(
                        project,
                        hostname="hermes",
                        auth_key="tskey-auth-testkey123",
                        public_url="https://hermes.tailnet.ts.net",
                    )
            self.assertIn("login failed", str(caught.exception))
            self.assertIn("previous configuration restored", str(caught.exception))
            down_calls = [
                call for call in compose_calls
                if call[0][:2] == ("down", "--remove-orphans")
            ]
            self.assertGreaterEqual(len(down_calls), 2)
            self.assertEqual(down_calls[0][1], "caddy")
            self.assertEqual(down_calls[1][1], "tailscale")
            self.assertEqual(project.env_file.read_bytes(), old_env)
            self.assertEqual(caddyfile.read_text(encoding="utf-8"), "old caddy config\n")
            self.assertFalse((project.root / ".shelbox" / "tailscale").exists())
            self.assertEqual(start_modes, [("tailscale", True), ("caddy", True)])

    def test_tailscale_rejects_bad_inputs_before_writes(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name), "SHELBOX_PROVIDER=self-hosted\nSHELBOX_REMOTE_MODE=local\n"
            )
            before = project.env_file.read_bytes()
            cases = [
                {"hostname": "-hermes", "auth_key": "tskey-auth-testkey123", "public_url": "https://hermes.tailnet.ts.net"},
                {"hostname": "hermes", "auth_key": "bad key", "public_url": "https://hermes.tailnet.ts.net"},
                {"hostname": "hermes", "auth_key": "tskey-auth-testkey123", "public_url": "https://other.tailnet.ts.net"},
            ]
            for kwargs in cases:
                with self.subTest(kwargs=kwargs), self.assertRaises(sb.ShelfBoxError):
                    sb.apply_remote_tailscale(project, **kwargs)
            self.assertEqual(project.env_file.read_bytes(), before)
            self.assertFalse((project.root / ".shelbox").exists())

    def test_tailscale_rollback_restores_env_and_removes_serve_file(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name), "SHELBOX_PROVIDER=self-hosted\nSHELBOX_REMOTE_MODE=local\n"
            )
            before = project.env_file.read_bytes()
            state = self._state()
            with mock.patch.object(sb, "_require_real_provider", return_value=state), \
                 mock.patch.object(sb, "check_tailscale_tun"), \
                 mock.patch.object(sb, "container_details", return_value={"running": True}), \
                 mock.patch.object(sb, "project_volume_name", return_value="test-volume"), \
                 mock.patch.object(sb, "compose_volume_name", return_value=None), \
                 mock.patch.object(sb, "project_compose_name", return_value="project"), \
                 mock.patch.object(sb, "hermes_apply", return_value=state), \
                 mock.patch.object(sb, "ensure_image_available"), \
                 mock.patch.object(sb, "write_tailscale_auth_key"), \
                 mock.patch.object(sb, "start_service"), \
                 mock.patch.object(
                     sb, "wait_tailscale_ready", side_effect=sb.ShelfBoxError("login failed")
                 ), \
                 mock.patch.object(sb, "compose", return_value=ok_proc()), \
                 mock.patch.object(
                     sb, "verify_runtime", return_value=[sb.Check("ok", True, "ok")]
                 ), \
                 mock.patch.object(sb, "remove_aux_volume"), \
                 mock.patch.object(sb, "public_listener_problems", return_value=[]):
                with self.assertRaises(sb.ShelfBoxError) as caught:
                    sb.apply_remote_tailscale(
                        project,
                        hostname="hermes",
                        auth_key="tskey-auth-testkey123",
                        public_url="https://hermes.tailnet.ts.net",
                    )
            self.assertIn("login failed", str(caught.exception))
            self.assertIn("previous configuration restored", str(caught.exception))
            self.assertEqual(project.env_file.read_bytes(), before)
            self.assertFalse((project.root / ".shelbox").exists())


@unittest.skipUnless(shutil.which("docker"), "requires Docker CLI for Compose resolution")
class RemoteLocalTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(sb, "probe_hermes_image")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_remote_local_removes_mode_keys_and_generated_files(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_PROVIDER=self-hosted\n"
                "SHELBOX_REMOTE_MODE=caddy\n"
                "COMPOSE_FILE=compose.yaml:compose.caddy.yaml\n"
                "SHELBOX_PUBLIC_URL=https://hermes.example.com\n"
                "SHELBOX_PROXY_EDGE_IP=172.30.0.2\n"
                "SHELBOX_CADDY_DOMAIN=hermes.example.com\n"
                "SHELBOX_CADDY_TLS_MODE=internal\n",
            )
            caddy_dir = project.root / ".shelbox" / "caddy"
            caddy_dir.mkdir(parents=True)
            (caddy_dir / "Caddyfile").write_text("x", encoding="utf-8")
            applied = []
            with mock.patch.object(sb, "container_details", return_value={"running": True}), \
                 mock.patch.object(
                     sb, "hermes_apply", side_effect=lambda proj, payload: applied.append(dict(payload)) or state_basic()
                 ), \
                 mock.patch.object(sb, "project_volume_name", return_value="test-volume"), \
                 mock.patch.object(sb, "compose", return_value=ok_proc()) as compose_mock, \
                 mock.patch.object(sb, "start_service") as start, \
                 mock.patch.object(
                     sb, "verify_runtime", return_value=[sb.Check("ok", True, "ok")]
                 ):
                result = sb.apply_remote_local(project)
            self.assertEqual(result["mode"], "local")
            self.assertEqual(applied[-1]["public_url"], "")
            self.assertEqual(applied[-1]["trusted_proxies"], [])
            self.assertEqual(sb.env_get(project, "SHELBOX_REMOTE_MODE"), "local")
            self.assertIsNone(sb.env_get(project, "COMPOSE_FILE"))
            self.assertIsNone(sb.env_get(project, "SHELBOX_PUBLIC_URL"))
            self.assertIsNone(sb.env_get(project, "SHELBOX_CADDY_DOMAIN"))
            self.assertFalse((project.root / ".shelbox").exists())
            start.assert_called_once()
            compose_mock.assert_called()


@unittest.skipUnless(shutil.which("docker"), "requires Docker CLI for Compose resolution")
class ListenerAndDoctorTests(unittest.TestCase):
    def test_proc_listener_parser_catches_public_9120_and_8642(self):
        header = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        public_9120 = "   0: 00000000:23A0 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1\n"
        loopback_9120 = "   0: 0100007F:23A0 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1\n"
        public_8642 = "   1: 00000000:21C2 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1\n"
        self.assertEqual(
            sb.proc_public_listener_problems(header + loopback_9120), []
        )
        problems = sb.proc_public_listener_problems(
            header + public_9120 + public_8642
        )
        self.assertEqual(len(problems), 2)
        self.assertIn("9120", problems[0])
        self.assertIn("8642", problems[1])

    def test_docker_port_mapping_problems(self):
        self.assertEqual(
            sb.docker_port_mapping_problems(
                "hermes", "hermes", ["9120/tcp -> 127.0.0.1:9120"], mode="local"
            ),
            [],
        )
        public = sb.docker_port_mapping_problems(
            "hermes", "hermes", ["9120/tcp -> 0.0.0.0:9120"], mode="caddy"
        )
        self.assertTrue(any("public listener" in item for item in public))
        caddy_ok = sb.docker_port_mapping_problems(
            "caddy",
            "caddy",
            ["443/tcp -> 0.0.0.0:443", "80/tcp -> 0.0.0.0:80"],
            mode="caddy",
        )
        self.assertEqual(caddy_ok, [])
        caddy_local = sb.docker_port_mapping_problems(
            "caddy", "caddy", ["443/tcp -> 0.0.0.0:443"], mode="local"
        )
        self.assertTrue(caddy_local)
        tailscale = sb.docker_port_mapping_problems(
            "tailscale",
            "tailscale",
            ["443/tcp -> 0.0.0.0:443"],
            mode="tailscale",
        )
        self.assertTrue(tailscale)
        custom_caddy = sb.docker_port_mapping_problems(
            "caddy",
            "caddy",
            ["8080/tcp -> 0.0.0.0:8080", "8443/tcp -> 0.0.0.0:8443"],
            mode="caddy",
            allowed_public_ports={8080, 8443},
        )
        self.assertEqual(custom_caddy, [])

    def test_remote_access_checks_local_and_remote_policy(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_PROVIDER=self-hosted\nSHELBOX_REMOTE_MODE=caddy\n"
                "COMPOSE_FILE=compose.yaml:compose.caddy.yaml\n"
                "SHELBOX_PUBLIC_URL=https://hermes.example.com\n"
                "SHELBOX_EDGE_SUBNET=172.30.0.0/24\n"
                "SHELBOX_CADDY_DOMAIN=hermes.example.com\n",
            )
            state = state_basic(
                disabled_plugins=["dashboard_auth/basic", "dashboard_auth/nous"],
                webapp={
                    "enabled": True,
                    "host": "0.0.0.0",
                    "port": 9120,
                    "public_url": "https://hermes.example.com",
                },
                trusted_proxies=["172.30.0.0/24"],
                oidc={
                    "issuer": "https://idp.example.com/realms/hermes",
                    "client_id": "hermes-web",
                    "scopes": "openid profile email",
                    "secret_present": False,
                },
            )
            with mock.patch.object(
                sb, "remote_mode_config_problems", return_value=["caddy not running"]
            ), mock.patch.object(sb, "public_listener_problems", return_value=[]):
                checks = {
                    item.name: item
                    for item in sb.remote_access_checks(project, state, None)
                }
            self.assertTrue(checks["auth provider"].ok)
            self.assertTrue(checks["webapp public URL"].ok)
            self.assertTrue(checks["trusted proxies"].ok)
            self.assertFalse(checks["remote mode"].ok)
            self.assertIn("caddy not running", checks["remote mode"].detail)

            bad_state = dict(state)
            bad_state["trusted_proxies"] = ["0.0.0.0/0"]
            bad_state["webapp"] = dict(state["webapp"], public_url="https://other.example.com")
            with mock.patch.object(
                sb, "remote_mode_config_problems", return_value=[]
            ), mock.patch.object(sb, "public_listener_problems", return_value=[]):
                checks = {
                    item.name: item
                    for item in sb.remote_access_checks(project, bad_state, None)
                }
            self.assertFalse(checks["trusted proxies"].ok)
            self.assertFalse(checks["webapp public URL"].ok)

    def test_remote_access_checks_include_remote_mode_without_hermes_state(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_REMOTE_MODE=caddy\n"
                "COMPOSE_FILE=compose.yaml:compose.caddy.yaml\n",
            )
            with mock.patch.object(
                sb, "remote_mode_config_problems", return_value=["caddy not running"]
            ) as mode_problems, mock.patch.object(
                sb, "public_listener_problems", return_value=[]
            ):
                checks = {
                    item.name: item
                    for item in sb.remote_access_checks(
                        project, None, "Hermes state unavailable"
                    )
                }
            mode_problems.assert_called_once()
            self.assertFalse(checks["auth provider"].ok)
            self.assertIn("remote mode", checks)
            self.assertFalse(checks["remote mode"].ok)
            self.assertIn("caddy not running", checks["remote mode"].detail)

    def test_remote_access_checks_reject_basic_with_nonloopback_url(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_PROVIDER=basic\nSHELBOX_REMOTE_MODE=local\n",
            )
            state = state_basic(
                webapp={
                    "enabled": True,
                    "host": "0.0.0.0",
                    "port": 9120,
                    "public_url": "https://hermes.example.com",
                }
            )
            with mock.patch.object(
                sb, "remote_mode_config_problems", return_value=[]
            ), mock.patch.object(sb, "public_listener_problems", return_value=[]):
                checks = {
                    item.name: item
                    for item in sb.remote_access_checks(project, state, None)
                }
            self.assertFalse(checks["webapp public URL"].ok)
            self.assertIn("basic", checks["webapp public URL"].detail)

    def test_hardening_problems_checks_active_remote_override(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_REMOTE_MODE=caddy\n"
                "COMPOSE_FILE=compose.yaml:compose.caddy.yaml\n",
            )
            self.assertEqual(sb.hardening_problems(project), [])
            override = project.root / "compose.caddy.yaml"
            override.write_text(
                override.read_text(encoding="utf-8").replace(
                    "no-new-privileges:true", "no-new-privileges:false"
                ),
                encoding="utf-8",
            )
            problems = sb.hardening_problems(project)
            self.assertTrue(any("compose.caddy.yaml" in item for item in problems), problems)

    def test_remote_mode_config_problems_validates_generated_remote_profiles(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_PROVIDER=self-hosted\n"
                "SHELBOX_REMOTE_MODE=caddy\n"
                "COMPOSE_FILE=compose.yaml:compose.caddy.yaml\n"
                "SHELBOX_PUBLIC_URL=https://hermes.example.com\n"
                "SHELBOX_EDGE_SUBNET=172.30.0.0/24\n"
                "SHELBOX_CADDY_DOMAIN=hermes.example.com\n"
                "SHELBOX_CADDY_TLS_MODE=internal\n"
                "SHELBOX_HOST_UID=1000\n"
                "SHELBOX_HOST_GID=1000\n",
            )
            caddy_dir = project.root / ".shelbox" / "caddy"
            caddy_dir.mkdir(parents=True)
            (caddy_dir / "Caddyfile").write_text(
                sb.render_caddyfile("hermes.example.com", "hermes-edge:9120", tls_mode="internal"),
                encoding="utf-8",
            )
            with mock.patch.object(
                sb,
                "service_container_details",
                return_value={"running": True, "status": "running", "id": "cid"},
            ), mock.patch.object(
                sb,
                "_docker_port_lines",
                return_value=["80/tcp -> 0.0.0.0:80", "443/tcp -> 0.0.0.0:443"],
            ):
                self.assertEqual(
                    sb.remote_mode_config_problems(project, {}, "caddy"), []
                )
                (caddy_dir / "Caddyfile").write_text(
                    sb.render_caddyfile("hermes.example.com", "hermes:9120", tls_mode="internal"),
                    encoding="utf-8",
                )
                problems = sb.remote_mode_config_problems(project, {}, "caddy")
                self.assertTrue(any("bypass the bounded edge network" in item for item in problems), problems)
            os.unlink(project.env_file)
            project.env_file.write_text(
                "HERMES_IMAGE=" + OLD_REF + "\n"
                "SHELBOX_PROVIDER=self-hosted\n"
                "SHELBOX_REMOTE_MODE=tailscale\n"
                "COMPOSE_FILE=compose.yaml:compose.tailscale.yaml\n"
                "SHELBOX_PUBLIC_URL=https://hermes.tailnet.ts.net\n"
                "SHELBOX_EDGE_SUBNET=172.30.0.0/24\n"
                "SHELBOX_TAILSCALE_HOSTNAME=hermes\n",
                encoding="utf-8",
            )
            ts_dir = project.root / ".shelbox" / "tailscale"
            ts_dir.mkdir(parents=True)
            (ts_dir / "serve.json").write_text(
                sb.render_tailscale_serve(), encoding="utf-8"
            )
            with mock.patch.object(
                sb,
                "service_container_details",
                return_value={"running": True, "status": "running", "id": "cid"},
            ), mock.patch.object(sb, "_docker_port_lines", return_value=[]):
                self.assertEqual(
                    sb.remote_mode_config_problems(project, {}, "tailscale"), []
                )

    def test_remote_mode_config_problems_reports_unreadable_caddyfile(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(
                Path(tmp_name),
                "SHELBOX_REMOTE_MODE=caddy\n"
                "COMPOSE_FILE=compose.yaml:compose.caddy.yaml\n"
                "SHELBOX_PUBLIC_URL=https://hermes.example.com\n"
                "SHELBOX_EDGE_SUBNET=172.30.0.0/24\n"
                "SHELBOX_CADDY_DOMAIN=hermes.example.com\n",
            )
            caddy_dir = project.root / ".shelbox" / "caddy"
            caddy_dir.mkdir(parents=True)
            (caddy_dir / "Caddyfile").write_bytes(b"\xff\xfe")
            with mock.patch.object(
                sb, "semantic_compose_problems", return_value=[]
            ), mock.patch.object(
                sb,
                "service_container_details",
                return_value={"running": True, "status": "running", "id": "cid"},
            ), mock.patch.object(
                sb,
                "_docker_port_lines",
                return_value=["80/tcp -> 0.0.0.0:80", "443/tcp -> 0.0.0.0:443"],
            ):
                problems = sb.remote_mode_config_problems(project, {}, "caddy")
            self.assertTrue(
                any("cannot read" in item and "Caddyfile" in item for item in problems),
                problems,
            )

    def test_remote_file_permissions_checks_owner_only(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project = make_project(Path(tmp_name))
            root = project.root / ".shelbox"
            root.mkdir(mode=0o700)
            os.chmod(root, 0o700)
            caddy_dir = root / "caddy"
            caddy_dir.mkdir(mode=0o700)
            (caddy_dir / "Caddyfile").write_text("x", encoding="utf-8")
            os.chmod(caddy_dir / "Caddyfile", 0o600)
            self.assertEqual(sb.remote_file_permission_problems(project), [])
            os.chmod(caddy_dir / "Caddyfile", 0o644)
            problems = sb.remote_file_permission_problems(project)
            self.assertTrue(any("Caddyfile" in item for item in problems))


if __name__ == "__main__":
    unittest.main()
