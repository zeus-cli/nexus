from __future__ import annotations

import json
import tempfile
import textwrap
import unittest
from pathlib import Path

from nexus_core.app import bootstrap

try:  # dependências da Fase 2 podem não estar instaladas no Python do sistema
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from nexus_core.api.app import create_app
    from nexus_core.api.auth import Authenticator, resolve_token
    from nexus_core.api.realtime import RealtimeHub
    from nexus_core.llm_router.gateway import CompletionResult, GatewayError

    API_AVAILABLE = True
except ImportError:  # pragma: no cover
    API_AVAILABLE = False

CONFIG_TEMPLATE = """
[paths]
data_dir = "data"

[logging]
level = "WARNING"
json = true

[events]
dedup_window_hours = 0
query_limit = {query_limit}

[api]
port = 8765

[safety]
autonomy_level = {level}
"""


@unittest.skipUnless(API_AVAILABLE, "fastapi/httpx ausentes — rode com .venv/bin/python")
class ApiTestCase(unittest.TestCase):
    autonomy_level = 1
    query_limit = 500

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        (root / "config").mkdir(parents=True)
        self.config_path = root / "config" / "nexus.toml"
        self.config_path.write_text(
            textwrap.dedent(
                CONFIG_TEMPLATE.format(
                    level=self.autonomy_level, query_limit=self.query_limit
                )
            ),
            encoding="utf-8",
        )

        self.runtime = bootstrap(self.config_path, console_logs=False)
        self.addCleanup(self.runtime.close)

        info = resolve_token(self.runtime.config)
        self.token = info.token
        self.auth = Authenticator(self.token, self.autonomy_level, source=info.source)
        self.hub = RealtimeHub(self.runtime.bus)
        self.app = create_app(
            self.runtime, auth=self.auth, hub=self.hub, identity_token=self.token
        )

        self._client_cm = TestClient(self.app)
        self.client = self._client_cm.__enter__()
        self.addCleanup(self._client_cm.__exit__, None, None, None)
        self.headers = {"Authorization": f"Bearer {self.token}"}


class AuthenticationTest(ApiTestCase):
    def test_static_dashboard_shell_is_served(self) -> None:
        page = self.client.get("/")
        asset = self.client.get("/assets/app.js")
        self.assertEqual(page.status_code, 200)
        self.assertIn("NEXUS", page.text)
        self.assertEqual(asset.status_code, 200)
        self.assertIn("sessionStorage", asset.text)

    def test_dashboard_javascript_matches_api_contracts(self) -> None:
        asset = self.client.get("/assets/app.js")
        self.assertEqual(asset.status_code, 200)
        source = asset.text
        self.assertIn("result.final_completion", source)
        self.assertNotIn("result.completion", source)
        self.assertIn("action.id", source)
        self.assertNotIn("action.action_id", source)
        self.assertNotIn("provider.enabled && provider.authorized", source)

    def test_dashboard_navigation_is_addressable_and_accessible(self) -> None:
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn('class="skip-link" href="#main-content"', page.text)
        self.assertIn('<nav class="sidebar-nav" aria-label="Seções do painel">', page.text)
        for name in (
            "overview",
            "tasks",
            "memory",
            "events",
            "models",
            "automation",
            "agents",
            "simulations",
            "security",
            "logs",
            "config",
        ):
            self.assertIn(f'data-panel="{name}" aria-controls="panel-{name}"', page.text)
            self.assertIn(f'id="panel-{name}" aria-labelledby="heading-{name}"', page.text)
            self.assertIn(f'id="heading-{name}" tabindex="-1"', page.text)
        self.assertIn('id="notice" class="notice" role="status" aria-live="polite"', page.text)

    def test_dashboard_realtime_client_matches_websocket_protocol(self) -> None:
        asset = self.client.get("/assets/app.js")
        self.assertEqual(asset.status_code, 200)
        source = asset.text
        self.assertIn("/api/v1/ws/events?replay=30", source)
        self.assertIn('JSON.stringify({ type: "auth", token: state.token })', source)
        self.assertIn('frame.type === "auth.ok"', source)
        self.assertIn('frame.type === "events.dropped"', source)
        self.assertIn("scheduleRealtimeReconnect", source)

    def test_dashboard_styles_include_mobile_navigation_and_reduced_motion(self) -> None:
        asset = self.client.get("/assets/app.css")
        self.assertEqual(asset.status_code, 200)
        self.assertIn("@media (max-width: 680px)", asset.text)
        self.assertIn(".sidebar-nav { flex-direction: row;", asset.text)
        self.assertIn("@media (prefers-reduced-motion: reduce)", asset.text)

    def test_health_is_open(self) -> None:
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_status_requires_token(self) -> None:
        response = self.client.get("/api/v1/status")
        self.assertEqual(response.status_code, 401)
        self.assertIn("Bearer", response.headers.get("www-authenticate", ""))

    def test_status_rejects_wrong_token(self) -> None:
        response = self.client.get(
            "/api/v1/status", headers={"Authorization": "Bearer token-errado"}
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.runtime.store.count(kind="security.api.denied"), 1)

    def test_status_with_token(self) -> None:
        response = self.client.get("/api/v1/status", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["api"]["autonomy_level"], self.autonomy_level)
        self.assertEqual(body["database"]["integrity"], "ok")

    def test_config_never_exposes_token(self) -> None:
        response = self.client.get("/api/v1/config", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(self.token, json.dumps(response.json()))

    def test_scheduler_rejects_invalid_input(self) -> None:
        invalid_interval = self.client.post(
            "/api/v1/scheduler/tasks",
            headers=self.headers,
            json={"name": "bad", "kind": "cognitive", "target": "prompt", "interval_s": 0},
        )
        oversized_action = self.client.post(
            "/api/v1/scheduler/tasks",
            headers=self.headers,
            json={"name": "bad", "kind": "automation", "target": "x" * 129},
        )
        self.assertEqual(invalid_interval.status_code, 422)
        self.assertEqual(oversized_action.status_code, 422)
        self.assertEqual(self.runtime.scheduler.list_tasks(), [])

    def test_identity_routes_fail_closed_without_control_plane(self) -> None:
        response = self.client.get("/api/v1/identity/whoami", headers=self.headers)
        self.assertEqual(response.status_code, 503)
        pair = self.client.post(
            "/api/v1/identity/pair",
            json={
                "session_id": "pair_test123",
                "secret": "secret",
                "public_key": "04" + "00" * 64,
                "proof": "00" * 64,
                "nonce": "nonce_1234567890abcdef",
                "timestamp_ms": 1,
                "display_name": "Device",
                "platform": "android",
            },
        )
        self.assertEqual(pair.status_code, 503)
        refresh = self.client.post(
            "/api/v1/identity/token",
            json={
                "refresh_token": "nxr_0123456789abcdef",
                "proof": "00" * 64,
                "nonce": "nonce_1234567890abcdef",
                "timestamp_ms": 1_800_000_000_000,
            },
        )
        self.assertEqual(refresh.status_code, 503)
        self.assertEqual(self.client.get("/api/v1/identity/self").status_code, 401)


class IdentityApiTest(ApiTestCase):
    def test_device_token_rotation_and_self_route(self) -> None:
        class ControlPlaneStub:
            def close(self):
                pass

            def identity_token_rotate(self, refresh_token, **kwargs):
                assert refresh_token == "nxr_previous_refresh_token"
                assert kwargs["nonce"] == "nonce_1234567890abcdef"
                return {
                    "valid": True,
                    "principal_id": "prn_device",
                    "device_id": "dev_phone",
                    "access_token": "nxa_access_token_once",
                    "access_expires_at": 2000.0,
                    "refresh_token": "nxr_next_refresh_token",
                    "refresh_expires_at": 3000.0,
                }

            def identity_access_validate(self, access_token):
                assert access_token == "nxa_access_token_once"
                return {
                    "principal": {"id": "prn_device", "kind": "device"},
                    "device": {"id": "dev_phone", "status": "active"},
                    "scopes": ["identity.self.read", "tools.read"],
                    "expires_at": 2000.0,
                }

        self.runtime.control_plane = ControlPlaneStub()
        rotated = self.client.post(
            "/api/v1/identity/token",
            json={
                "refresh_token": "nxr_previous_refresh_token",
                "proof": "34" * 64,
                "nonce": "nonce_1234567890abcdef",
                "timestamp_ms": 1_800_000_000_000,
            },
        )
        self.assertEqual(rotated.status_code, 200)
        self.assertEqual(rotated.headers["cache-control"], "no-store")
        self.assertEqual(rotated.json()["access_token"], "nxa_access_token_once")
        self.assertEqual(rotated.json()["refresh_token"], "nxr_next_refresh_token")

        own_identity = self.client.get(
            "/api/v1/identity/self",
            headers={"Authorization": "Bearer nxa_access_token_once"},
        )
        self.assertEqual(own_identity.status_code, 200)
        self.assertEqual(own_identity.headers["cache-control"], "no-store")
        self.assertEqual(own_identity.json()["principal"]["id"], "prn_device")
        self.assertEqual(
            own_identity.json()["scopes"], ["identity.self.read", "tools.read"]
        )

    def test_pairing_routes_return_no_store_credentials_and_audit_without_secrets(self) -> None:
        class ControlPlaneStub:
            def close(self):
                pass

            def identity_owner_status(self, token):
                assert token == self_token
                return {
                    "initialized": True,
                    "principal": {"id": "prn_owner", "kind": "user", "role_id": "owner"},
                }

            def identity_pair_start(self, actor_id, role_id, **kwargs):
                assert actor_id == "prn_owner"
                assert role_id == "family"
                assert kwargs["ttl_s"] == 300
                return {
                    "session": {"id": "pair_12345678", "role_id": role_id, "expires_at": 2000.0},
                    "secret": "nxp_test_secret",
                    "code": "12345678",
                }

            def identity_pair_complete(self, session_id, **kwargs):
                assert session_id == "pair_12345678"
                assert kwargs["secret"] == "nxp_test_secret"
                return {
                    "paired": {
                        "principal": {"id": "prn_device", "kind": "device"},
                        "device": {"id": "dev_phone", "status": "active"},
                        "refresh_expires_at": 3000.0,
                    },
                    "refresh_token": "refresh_once",
                }

        self_token = self.token
        self.runtime.control_plane = ControlPlaneStub()
        started = self.client.post(
            "/api/v1/identity/pairing",
            headers=self.headers,
            json={"role_id": "family", "ttl_s": 300},
        )
        self.assertEqual(started.status_code, 201)
        self.assertEqual(started.headers["cache-control"], "no-store")
        self.assertEqual(started.json()["code"], "12345678")
        self.assertEqual(
            started.json()["qr_uri"],
            "nexus://pair?session=pair_12345678&secret=nxp_test_secret",
        )

        completed = self.client.post(
            "/api/v1/identity/pair",
            json={
                "session_id": "pair_12345678",
                "secret": started.json()["secret"],
                "public_key": "04" + "12" * 64,
                "proof": "34" * 64,
                "nonce": "nonce_1234567890abcdef",
                "timestamp_ms": 1_800_000_000_000,
                "display_name": "Moto G34",
                "platform": "android",
            },
        )
        self.assertEqual(completed.status_code, 200)
        self.assertEqual(completed.headers["cache-control"], "no-store")
        self.assertEqual(completed.json()["refresh_token"], "refresh_once")
        self.assertEqual(completed.json()["device"]["id"], "dev_phone")
        audit = self.runtime.store.query(kind="identity.device.paired")[-1]
        self.assertNotIn("refresh_once", json.dumps(audit.payload))
        self.assertNotIn("nxp_test_secret", json.dumps(audit.payload))

        both_credentials = self.client.post(
            "/api/v1/identity/pair",
            json={
                "session_id": "pair_12345678",
                "secret": "secret",
                "code": "12345678",
                "public_key": "04" + "12" * 64,
                "proof": "34" * 64,
                "nonce": "nonce_1234567890abcdef",
                "timestamp_ms": 1_800_000_000_000,
                "display_name": "Moto G34",
                "platform": "android",
            },
        )
        self.assertEqual(both_credentials.status_code, 422)

        self.runtime.control_plane.identity_pair_complete = (
            lambda session_id, **kwargs: {
                "valid": False,
                "reason": "pairing_expired",
            }
        )
        expired = self.client.post(
            "/api/v1/identity/pair",
            json={
                "session_id": "pair_12345678",
                "secret": started.json()["secret"],
                "public_key": "04" + "12" * 64,
                "proof": "34" * 64,
                "nonce": "nonce_1234567890abcdef",
                "timestamp_ms": 1_800_000_000_000,
                "display_name": "Moto G34",
                "platform": "android",
            },
        )
        self.assertEqual(expired.status_code, 410)

    def test_owner_scoped_identity_management_routes(self) -> None:
        class ControlPlaneStub:
            def close(self):
                pass

            def identity_owner_status(self, token):
                assert token == self_token
                return {
                    "initialized": True,
                    "principal": {"id": "prn_owner", "kind": "user", "role_id": "owner"},
                }

            def identity_effective_scopes(self, principal_id):
                assert principal_id == "prn_owner"
                return ["identity.self.read", "identity.principals.read"]

            def identity_list(self, actor_id, *, kind=None, status=None):
                assert actor_id == "prn_owner"
                return [{"id": "prn_family", "kind": "user"}]

            def identity_create_principal(self, actor_id, **fields):
                assert actor_id == "prn_owner"
                return {"id": "prn_new", **fields}

            def identity_revoke_principal(self, actor_id, principal_id, reason):
                assert actor_id == "prn_owner"
                return {"principal_ids": [principal_id], "principals": 1}

            def identity_device_list(self, actor_id):
                assert actor_id == "prn_owner"
                return [{"id": "dev_phone", "status": "active"}]

            def identity_device_revoke(self, actor_id, device_id, reason):
                assert actor_id == "prn_owner"
                return {"principal_ids": [device_id], "devices": 1}

        self_token = self.token
        self.runtime.control_plane = ControlPlaneStub()

        whoami = self.client.get("/api/v1/identity/whoami", headers=self.headers)
        principals = self.client.get("/api/v1/identity/principals", headers=self.headers)
        devices = self.client.get("/api/v1/identity/devices", headers=self.headers)
        created = self.client.post(
            "/api/v1/identity/principals",
            headers=self.headers,
            json={"kind": "user", "display_name": "Família", "role_id": "family", "max_autonomy": 1},
        )
        revoked = self.client.post(
            "/api/v1/identity/principals/prn_family/revoke",
            headers=self.headers,
            json={"reason": "removido pelo owner"},
        )
        device_revoked = self.client.request(
            "DELETE",
            "/api/v1/identity/devices/dev_phone",
            headers=self.headers,
            json={"reason": "aparelho perdido"},
        )

        self.assertEqual(whoami.status_code, 200)
        self.assertEqual(whoami.json()["principal"]["id"], "prn_owner")
        self.assertEqual(principals.json()["count"], 1)
        self.assertEqual(devices.json()["items"][0]["id"], "dev_phone")
        self.assertEqual(created.status_code, 201)
        self.assertEqual(revoked.status_code, 200)
        self.assertEqual(device_revoked.status_code, 200)


class EventsApiTest(ApiTestCase):
    def test_llm_models_and_completion_routes(self) -> None:
        class StubGateway:
            def usage(self):
                return {}

            async def models(self):
                return {"providers": [], "usage": {}}

            async def complete(self, prompt: str, **kwargs):
                return CompletionResult(
                    text="answer",
                    model="fake",
                    provider="test",
                    task=kwargs["task"],
                    latency_ms=2,
                    prompt_tokens=2,
                    completion_tokens=1,
                    estimated_cost_usd=0.0,
                    attempts=1,
                    context_truncated=False,
                )

            async def aclose(self):
                return None

        self.runtime.llm_gateway = StubGateway()
        models = self.client.get("/api/v1/models", headers=self.headers)
        self.assertEqual(models.status_code, 200)

        response = self.client.post(
            "/api/v1/llm/completions",
            headers=self.headers,
            json={"task": "summary", "prompt": "private input"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["text"], "answer")
        event = self.runtime.store.query(kind="llm.completion.completed")[-1]
        self.assertNotIn("text", event.payload)
        self.assertNotIn("prompt", event.payload)

    def test_llm_failure_is_audited_without_prompt(self) -> None:
        class FailingGateway:
            def usage(self):
                return {}

            async def models(self):
                return {"providers": [], "usage": {}}

            async def complete(self, prompt: str, **kwargs):
                raise GatewayError("local provider unavailable")

            async def aclose(self):
                return None

        self.runtime.llm_gateway = FailingGateway()
        response = self.client.post(
            "/api/v1/llm/completions",
            headers=self.headers,
            json={"prompt": "private input"},
        )
        self.assertEqual(response.status_code, 503)
        event = self.runtime.store.query(kind="llm.completion.failed")[-1]
        self.assertNotIn("private input", str(dict(event.payload)))

    def test_memory_create_search_and_explicit_delete(self) -> None:
        created = self.client.post(
            "/api/v1/memories",
            headers=self.headers,
            json={
                "kind": "long_term",
                "title": "Language preference",
                "content": "Use Portuguese for summaries.",
                "metadata": {"source": "user"},
            },
        )
        self.assertEqual(created.status_code, 201)
        memory_id = created.json()["memory_id"]

        search = self.client.get(
            "/api/v1/memories/search", headers=self.headers, params={"q": "Portuguese"}
        )
        self.assertEqual(search.status_code, 200)
        self.assertEqual(search.json()["items"][0]["memory_id"], memory_id)

        deletion = self.client.delete(f"/api/v1/memories/{memory_id}", headers=self.headers)
        self.assertEqual(deletion.status_code, 200)
        self.assertTrue(deletion.json()["deleted"])
        self.assertEqual(self.runtime.memory.search("Portuguese"), [])
        created_event = self.runtime.store.query(kind="memory.created")[-1]
        self.assertNotIn("content", created_event.payload)

    def test_task_route_uses_cognitive_core(self) -> None:
        class StubTaskResult:
            def as_dict(self):
                return {"task_id": "task-1", "final_completion": {"text": "result"}}

        class StubCore:
            async def run(self, prompt: str, **kwargs):
                self.prompt = prompt
                self.kwargs = kwargs
                return StubTaskResult()

        self.runtime.cognitive = StubCore()
        response = self.client.post(
            "/api/v1/tasks",
            headers=self.headers,
            json={"task": "summary", "prompt": "input", "provider": "local", "model": "small"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["task_id"], "task-1")
        self.assertEqual(response.json()["final_completion"]["text"], "result")
        self.assertEqual(self.runtime.cognitive.kwargs["provider_name"], "local")
        self.assertEqual(self.runtime.cognitive.kwargs["model_name"], "small")

    def test_logs_route_is_authenticated_and_bounded(self) -> None:
        denied = self.client.get("/api/v1/logs")
        allowed = self.client.get("/api/v1/logs?lines=5", headers=self.headers)
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(allowed.status_code, 200)
        self.assertLessEqual(allowed.json()["count"], 5)

    def test_automation_requires_execute_scope(self) -> None:
        actions = self.client.get("/api/v1/automation/actions", headers=self.headers)
        self.assertEqual(actions.status_code, 200)
        # Autonomia 1 (assistência) permite leitura, mas não o escopo 'execute'.
        self.assertTrue(
            all(
                item["allowed"] == (self.autonomy_level >= item["required_autonomy"])
                for item in actions.json()["items"]
            )
        )

        response = self.client.post(
            "/api/v1/automation/actions/sys.uptime", headers=self.headers
        )
        self.assertEqual(response.status_code, 403)

    def test_post_and_read_event(self) -> None:
        created = self.client.post(
            "/api/v1/events",
            headers=self.headers,
            json={
                "kind": "agent.task.completed",
                "source": "test",
                "payload": {"task": "demo", "ok": True},
                "severity": "warning",
            },
        )
        self.assertEqual(created.status_code, 201)
        event_id = created.json()["event_id"]

        single = self.client.get(f"/api/v1/events/{event_id}", headers=self.headers)
        self.assertEqual(single.status_code, 200)
        self.assertEqual(single.json()["kind"], "agent.task.completed")
        self.assertEqual(single.json()["severity"], "warning")

        listing = self.client.get(
            "/api/v1/events", headers=self.headers, params={"kind": "agent.task.completed"}
        )
        self.assertEqual(listing.status_code, 200)
        body = listing.json()
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["items"][0]["payload"], {"task": "demo", "ok": True})

    def test_unknown_event_returns_404(self) -> None:
        response = self.client.get("/api/v1/events/inexistente", headers=self.headers)
        self.assertEqual(response.status_code, 404)

    def test_invalid_event_is_rejected(self) -> None:
        bad_kind = self.client.post(
            "/api/v1/events",
            headers=self.headers,
            json={"kind": "Agent Inválido", "payload": {}},
        )
        self.assertEqual(bad_kind.status_code, 422)

        bad_severity = self.client.post(
            "/api/v1/events",
            headers=self.headers,
            json={"kind": "agent.task", "severity": "urgente"},
        )
        self.assertEqual(bad_severity.status_code, 422)

    def test_oversized_event_payload_is_rejected_with_413(self) -> None:
        response = self.client.post(
            "/api/v1/events",
            headers=self.headers,
            json={
                "kind": "test.oversized",
                "source": "test",
                "payload": {"blob": "x" * 70_000},
            },
        )
        self.assertEqual(response.status_code, 413)
        self.assertIn("excede o limite", response.json()["detail"])

    def test_invalid_queries_are_rejected(self) -> None:
        self.assertEqual(
            self.client.get(
                "/api/v1/events", headers=self.headers, params={"severity": "ruidoso"}
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.get(
                "/api/v1/events", headers=self.headers, params={"since": "não-é-data"}
            ).status_code,
            422,
        )

    def test_limit_is_capped_by_config(self) -> None:
        response = self.client.get(
            "/api/v1/events", headers=self.headers, params={"limit": 1000}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["limit"], 500)

    def test_approvals_history_route_is_not_shadowed_by_request_id(self) -> None:
        response = self.client.get("/api/v1/approvals/history", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn("items", response.json())

    def test_simulation_scenario_accepts_lowercase_paradigm(self) -> None:
        response = self.client.post(
            "/api/v1/simulations/scenarios",
            headers=self.headers,
            json={"name": "cenário", "world_id": "w-1", "paradigm": "agent_based"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["parameters"]["paradigm"], "AGENT_BASED")

    def test_simulation_world_creation_accepts_name(self) -> None:
        response = self.client.post(
            "/api/v1/simulations/worlds",
            headers=self.headers,
            json={"name": "mundo base", "paradigm": "agent_based"},
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["name"], "mundo base")
        self.assertEqual(body["paradigm"], "AGENT_BASED")
        self.assertTrue(body["world_id"])

    def test_telemetry_endpoints(self) -> None:
        self.client.post(
            "/api/v1/events", headers=self.headers, json={"kind": "agent.step", "payload": {"n": 1}}
        )
        kinds = self.client.get("/api/v1/kinds", headers=self.headers)
        self.assertEqual(kinds.status_code, 200)
        self.assertIn("agent.step", [item["kind"] for item in kinds.json()["items"]])

        stats = self.client.get("/api/v1/stats", headers=self.headers)
        self.assertEqual(stats.status_code, 200)
        self.assertEqual(stats.json()["store"]["total"], self.runtime.store.count())
        self.assertIn("realtime", stats.json())

        sessions = self.client.get("/api/v1/sessions", headers=self.headers)
        self.assertEqual(sessions.json()["count"], 0)


class WebSocketTest(ApiTestCase):
    def test_server_rejects_non_loopback_override(self) -> None:
        from nexus_core.api.server import run_server

        with self.assertRaisesRegex(ValueError, "loopback"):
            run_server(self.runtime, host="0.0.0.0")

    def test_requires_auth_frame(self) -> None:
        with self.client.websocket_connect("/api/v1/ws/events") as socket:
            socket.send_json({"type": "auth", "token": "token-errado"})
            frame = socket.receive_json()
            self.assertEqual(frame["type"], "error")
            self.assertEqual(frame["code"], 4401)
            with self.assertRaises(WebSocketDisconnect) as ctx:
                socket.receive_json()
            self.assertEqual(ctx.exception.code, 4401)

    def test_streams_events_after_auth(self) -> None:
        with self.client.websocket_connect("/api/v1/ws/events?kinds=agent.*") as socket:
            socket.send_json({"type": "auth", "token": self.token})
            hello = socket.receive_json()
            self.assertEqual(hello["type"], "auth.ok")
            self.assertEqual(hello["patterns"], ["agent.*"])

            self.client.post(
                "/api/v1/events",
                headers=self.headers,
                json={"kind": "agent.step", "payload": {"n": 7}},
            )
            self.client.post(
                "/api/v1/events",
                headers=self.headers,
                json={"kind": "system.unrelated", "payload": {}},
            )

            frame = socket.receive_json()
            self.assertEqual(frame["type"], "event")
            self.assertEqual(frame["event"]["kind"], "agent.step")
            self.assertEqual(frame["event"]["payload"], {"n": 7})

    def test_replay_sends_latest_events_in_chronological_order(self) -> None:
        event_ids: list[str] = []
        for index in range(5):
            response = self.client.post(
                "/api/v1/events",
                headers=self.headers,
                json={"kind": "agent.replay", "payload": {"index": index}},
            )
            self.assertEqual(response.status_code, 201)
            event_ids.append(response.json()["event_id"])

        with self.client.websocket_connect(
            "/api/v1/ws/events?kinds=agent.replay&replay=3"
        ) as socket:
            socket.send_json({"type": "auth", "token": self.token})
            replayed_ids: list[str] = []
            while True:
                frame = socket.receive_json()
                if frame["type"] != "event":
                    break
                replayed_ids.append(frame["event"]["event_id"])
            self.assertEqual(frame["type"], "auth.ok")
        self.assertEqual(replayed_ids, event_ids[-3:])


class ReplayWindowLimitTest(ApiTestCase):
    """Regressões: replay deve vencer o limite por página e filtrar antes de encher."""

    query_limit = 2

    def _record(self, kind: str, index: int) -> str:
        response = self.client.post(
            "/api/v1/events",
            headers=self.headers,
            json={"kind": kind, "payload": {"index": index}},
        )
        self.assertEqual(response.status_code, 201)
        return response.json()["event_id"]

    def _replay(self, kinds: str, replay: int) -> list[str]:
        ids: list[str] = []
        with self.client.websocket_connect(
            f"/api/v1/ws/events?kinds={kinds}&replay={replay}"
        ) as socket:
            socket.send_json({"type": "auth", "token": self.token})
            while True:
                frame = socket.receive_json()
                if frame["type"] != "event":
                    self.assertEqual(frame["type"], "auth.ok")
                    break
                ids.append(frame["event"]["event_id"])
        return ids

    def test_replay_exceeds_configured_query_limit(self) -> None:
        event_ids = [self._record("agent.replay.limit", index) for index in range(5)]
        self.assertEqual(
            self._replay("agent.replay.limit", 3),
            event_ids[-3:],
        )

    def test_replay_filters_unrelated_events_before_filling_window(self) -> None:
        matching = [self._record("agent.replay.match", index) for index in range(3)]
        for index in range(4):
            self._record("system.unrelated", index)

        self.assertEqual(
            self._replay("agent.replay.match", 2),
            matching[-2:],
        )


class ReadOnlyAutonomyTest(ApiTestCase):
    autonomy_level = 0

    def test_write_is_denied_and_audited(self) -> None:
        response = self.client.post(
            "/api/v1/events", headers=self.headers, json={"kind": "agent.step", "payload": {}}
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn("autonomia nível 1", response.json()["detail"])
        self.assertEqual(self.runtime.store.count(kind="security.api.denied"), 1)

    def test_read_still_allowed(self) -> None:
        self.assertEqual(self.client.get("/api/v1/status", headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/events", headers=self.headers).status_code, 200)

    def test_llm_completion_requires_write_scope(self) -> None:
        response = self.client.post(
            "/api/v1/llm/completions",
            headers=self.headers,
            json={"prompt": "question"},
        )
        self.assertEqual(response.status_code, 403)

    def test_memory_write_requires_write_scope(self) -> None:
        response = self.client.post(
            "/api/v1/memories",
            headers=self.headers,
            json={"kind": "long_term", "content": "private"},
        )
        self.assertEqual(response.status_code, 403)


if __name__ == "__main__":
    unittest.main()
