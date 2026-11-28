"""Inicialização do NEXUS e ciclo de vida do processo.

Ordem obrigatória de bootstrap (Fase 1):

1. carregar e validar configuração;
2. configurar logging estruturado;
3. abrir SQLite, aplicar migrações;
4. instanciar EventStore, EventBus e EventRecorder;
5. registrar início no event store.

Qualquer falha nesses passos impede a subida do serviço: um runtime meio
inicializado é mais perigoso que um serviço parado.
"""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import __version__
from .agent_manifest import AgentManifest, AgentRole
from .agent_registry import AgentRegistry
from .agent_runtime import AgentRuntime
from .approval import ApprovalManager
from .automation import AutomationEngine
from .cognitive import CognitiveCore
from .config import AUTONOMY_LEVELS, Config, load_config
from .control_plane import (
    ControlPlaneClient,
    ControlPlaneError,
    RustApprovalManager,
)
from .event_fabric import EventFabric, TransactionalOutbox
from .eventbus import EventBus
from .events import Event
from .execution_gate import ExecutionGate
from .knowledge_engine import KnowledgeEngine
from .knowledge_graph import KnowledgeGraph
from .llm_router.gateway import LLMGateway
from .logging_setup import configure_logging, get_logger
from .memory.eventstore import EventStore
from .memory.records import MemoryStore
from .memory.store import Database
from .policy import PolicyEngine
from .privatefs import (
    ensure_private_directory,
    ensure_private_file,
    secure_runtime_data_directory,
)
from .recorder import EventRecorder
from .reflection import ReflectionEngine
from .resources import ResourceManager
from .scenario_manager import ExperimentRunner, ScenarioManager
from .scheduler import Scheduler
from .sentinel import SentinelReceiver
from .task_store import TaskStore, load_or_create_task_key
from .world_builder import WorldRegistry

SERVICE_SOURCE = "nexus_core.app"


@dataclass
class NexusRuntime:
    config: Config
    database: Database
    store: EventStore
    memory: MemoryStore
    bus: EventBus
    recorder: EventRecorder
    llm_gateway: LLMGateway
    cognitive: CognitiveCore
    automation: AutomationEngine
    approvals: ApprovalManager | RustApprovalManager
    logger: Any
    started_at: datetime
    resources: ResourceManager
    sentinel: SentinelReceiver | None = None
    fabric: EventFabric | None = None
    # Fase 3 — Knowledge Graph persistente (opcional para runtimes parciais)
    knowledge_graph: KnowledgeGraph | None = None
    knowledge: KnowledgeEngine | None = None
    # Fase 4 — Multi-Agent Intelligence (opcionais)
    agent_registry: Any = None
    agent_runtime: Any = None
    # Fase 5 — Universal Simulation (opcionais)
    world_registry: Any = None
    scenario_manager: Any = None
    experiment_runner: Any = None
    execution_gate: ExecutionGate | None = None
    scheduler: Scheduler | None = None
    control_plane: ControlPlaneClient | None = None

    async def aclose(self) -> None:
        """Close asynchronous provider clients and the SQLite connection."""
        try:
            await self.llm_gateway.aclose()
        finally:
            self.close()

    def close(self) -> None:
        try:
            if self.control_plane is not None:
                self.control_plane.close()
        finally:
            try:
                self.database.close()
            finally:
                self.logger.info("runtime encerrado", extra={"component": "app"})


def bootstrap(config_path: str | Path | None = None, *, console_logs: bool = True) -> NexusRuntime:
    config = load_config(config_path)
    secure_runtime_data_directory(config.paths.data_dir)
    configure_logging(config.logging, config.paths.log_file, console=console_logs)
    logger = get_logger("app")

    database = Database(config.paths.database)
    database.connect()
    applied = database.migrate()

    store = EventStore(
        database,
        dedup_window_hours=config.events.dedup_window_hours,
        max_payload_bytes=config.events.max_payload_bytes,
        retention_days=config.events.retention_days,
        query_limit=config.events.query_limit,
    )
    memory = MemoryStore(database, vector_dir=str(config.paths.data_dir / "vectors"))
    knowledge_graph = KnowledgeGraph(database)
    knowledge = KnowledgeEngine(store=knowledge_graph)
    bus = EventBus(logger=get_logger("eventbus"))
    outbox = TransactionalOutbox(database)
    fabric = EventFabric(
        store,
        outbox,
        sink=bus.publish,
        logger=get_logger("event_fabric"),
    )
    recorder = EventRecorder(
        store, bus, logger=get_logger("recorder"), fabric=fabric
    )
    llm_gateway = LLMGateway(config.llm)
    control_plane: ControlPlaneClient | None = None
    if config.control_plane.enabled:
        control_socket = (
            config.control_plane.socket_path
            or config.paths.data_dir / "run" / "nexus-daemon.sock"
        )
        control_plane = ControlPlaneClient(
            control_socket,
            timeout=config.control_plane.timeout_s,
        )
        approvals = RustApprovalManager(control_plane)
        try:
            control_status = control_plane.health()
            logger.info(
                "control plane conectado; autoridade de execução no Rust",
                extra={
                    "component": "bootstrap",
                    "socket": str(control_socket),
                    "daemon_status": control_status.get("status"),
                },
            )
        except ControlPlaneError as exc:
            logger.warning(
                "control plane indisponível; execuções serão negadas até o "
                "daemon voltar (fail-closed)",
                extra={
                    "component": "bootstrap",
                    "socket": str(control_socket),
                    "error": str(exc),
                },
            )
    else:
        ensure_private_directory(config.paths.approvals_db.parent)
        ensure_private_file(config.paths.approvals_db)
        approvals = ApprovalManager(db_path=str(config.paths.approvals_db))
    policy_engine = PolicyEngine()
    execution_gate = ExecutionGate(
        approval_manager=approvals,
        policy_engine=policy_engine,
        recorder=recorder,
        control_plane=control_plane,
        authoritative=config.control_plane.enabled,
    )
    automation = AutomationEngine(
        config.safety.autonomy_level,
        recorder,
        approval_manager=approvals,
        policy_engine=policy_engine,
        execution_gate=execution_gate,
    )
    reflection = ReflectionEngine(llm_gateway)
    task_key = load_or_create_task_key(
        config.paths.data_dir / "secrets" / "task_state.key"
    )
    task_store = TaskStore(
        str(config.paths.tasks_dir), encryption_key=task_key
    )
    cognitive = CognitiveCore(llm_gateway, memory, recorder, automation, reflection, task_store, knowledge_engine=knowledge)
    scheduler = Scheduler(automation, cognitive)

    # Fase 4 — Multi-Agent Intelligence
    agent_registry = AgentRegistry()
    agent_registry.register(AgentManifest(
        agent_id="orchestrator-1", name="Orchestrator", role=AgentRole.ORCHESTRATOR,
        capabilities=("coordinate", "plan"), model_profile="reasoning",
    ))
    agent_registry.register(AgentManifest(
        agent_id="researcher-1", name="Researcher", role=AgentRole.RESEARCHER,
        capabilities=("web.search", "document.read"), model_profile="research",
    ))
    agent_registry.register(AgentManifest(
        agent_id="analyst-1", name="Analyst", role=AgentRole.ANALYST,
        capabilities=("analysis", "statistics"), model_profile="general",
    ))
    agent_runtime = AgentRuntime(agent_registry)

    # Fase 5 — Universal Simulation
    world_registry = WorldRegistry()
    scenario_manager = ScenarioManager()
    experiment_runner = ExperimentRunner()

    resources = ResourceManager()
    runtime = NexusRuntime(
        config=config,
        database=database,
        store=store,
        memory=memory,
        bus=bus,
        recorder=recorder,
        llm_gateway=llm_gateway,
        cognitive=cognitive,
        automation=automation,
        approvals=approvals,
        logger=logger,
        started_at=datetime.now(UTC),
        resources=resources,
        agent_registry=agent_registry,
        agent_runtime=agent_runtime,
        world_registry=world_registry,
        scenario_manager=scenario_manager,
        experiment_runner=experiment_runner,
        execution_gate=execution_gate,
        scheduler=scheduler,
        fabric=fabric,
        knowledge_graph=knowledge_graph,
        knowledge=knowledge,
        control_plane=control_plane,
    )
    logger.info(
        "runtime inicializado",
        extra={
            "component": "bootstrap",
            "version": __version__,
            "environment": config.environment,
            "autonomy_level": config.safety.autonomy_level,
            "database": str(config.paths.database),
            "schema_version": database.schema_version(),
            "migrations_applied": applied,
        },
    )
    return runtime


def health(runtime: NexusRuntime) -> dict[str, Any]:
    """Estado operacional consumível por CLI, HUD e futura API."""
    config = runtime.config
    integrity = runtime.database.integrity_check(quick=True)
    stats = runtime.store.stats()
    checks = [
        {"name": "configuracao", "ok": True},
        {"name": "banco", "ok": integrity == "ok", "detail": integrity},
        {"name": "schema", "ok": runtime.database.pending_migrations() == []},
    ]
    control_socket = (
        config.control_plane.socket_path
        or config.paths.data_dir / "run" / "nexus-daemon.sock"
    )
    control_plane_info: dict[str, Any] = {
        "enabled": config.control_plane.enabled,
        "authoritative": config.control_plane.enabled,
        "socket_path": str(control_socket),
        "status": "disabled",
    }
    if config.control_plane.enabled:
        try:
            if runtime.control_plane is None:
                raise RuntimeError("cliente do control plane ausente")
            remote = runtime.control_plane.health(
                timeout=min(2.0, config.control_plane.timeout_s)
            )
            remote_status = remote.get("status")
            control_plane_info["status"] = remote_status
            checks.append(
                {
                    "name": "control_plane",
                    "ok": remote_status == "ok",
                    "detail": remote_status,
                }
            )
        except Exception as exc:
            control_plane_info["status"] = "unavailable"
            control_plane_info["error"] = str(exc)
            checks.append(
                {
                    "name": "control_plane",
                    "ok": False,
                    "detail": "unavailable",
                }
            )
    status = "ok" if all(check["ok"] for check in checks) else "degraded"
    return {
        "status": status,
        "name": "NEXUS",
        "version": __version__,
        "environment": config.environment,
        "uptime_s": round((datetime.now(UTC) - runtime.started_at).total_seconds(), 3),
        "autonomy": {
            "level": config.safety.autonomy_level,
            "name": AUTONOMY_LEVELS[config.safety.autonomy_level],
        },
        "database": {
            "path": str(config.paths.database),
            "schema_version": runtime.database.schema_version(),
            "integrity": integrity,
            "events": stats["total"],
            "size_bytes": stats["size_bytes"],
        },
        "retention": {
            "enabled": config.events.retention_days > 0,
            "days": config.events.retention_days,
        },
        "events": stats,
        "memory": runtime.memory.stats(),
        "sentinel": runtime.sentinel.health() if runtime.sentinel else {
            "connected": False, "last_seen": None, "age_s": None, "sample": None,
        },
        "resources": runtime.resources.get_stats(),
        "llm": {
            "enabled_providers": sum(item.enabled for item in config.llm.providers),
            "configured_routes": len(config.llm.chain),
            "usage": runtime.llm_gateway.usage(),
        },
        "bus": runtime.bus.stats.as_dict(),
        "control_plane": control_plane_info,
        "knowledge_graph": (
            runtime.knowledge_graph.stats() if runtime.knowledge_graph else {
                "nodes": 0,
                "edges": 0,
                "by_kind": {},
                "by_source": {},
                "by_node_type": {},
                "edge_kinds": {},
                "by_relation": {},
            }
        ),
        "event_fabric": (
            runtime.fabric.stats()
            if runtime.fabric
            else {
                "running": False,
                "total": 0,
                "by_status": {},
                "dead_letter": 0,
            }
        ),
        "scheduler": (
            {
                "running": runtime.scheduler.running if runtime.scheduler else False,
                "tasks": len(runtime.scheduler.list_tasks()) if runtime.scheduler else 0,
            }
        ),
        "log_file": str(config.paths.log_file),
        "checks": checks,
        "generated_at": datetime.now(UTC).isoformat(),
    }


async def serve(
    runtime: NexusRuntime,
    *,
    interval: float = 60.0,
    iterations: int | None = None,
) -> None:
    """Heartbeat, retenção e socket IPC do Sentinel para processos residentes."""
    if interval <= 0:
        raise ValueError("interval deve ser positivo")
    if iterations is not None and iterations <= 0:
        raise ValueError("iterations deve ser positivo ou None")

    logger = runtime.logger
    started = time.monotonic()
    logger.info(
        "serviço iniciado",
        extra={"component": "service", "pid": os.getpid(), "interval_s": interval},
    )
    await runtime.recorder.record(
        Event(
            kind="system.started",
            source=SERVICE_SOURCE,
            payload={
                "pid": os.getpid(),
                "version": __version__,
                "autonomy_level": runtime.config.safety.autonomy_level,
            },
            dedup=False,
        )
    )

    count = 0
    sentinel = SentinelReceiver(
        runtime.config.paths.data_dir / "run" / "sentinel.sock", runtime.recorder
    )
    try:
        if runtime.fabric is not None:
            runtime.fabric.start()
        if runtime.scheduler is not None:
            await runtime.scheduler.start()
        await sentinel.start()
        runtime.sentinel = sentinel
        while iterations is None or count < iterations:
            purged = runtime.store.apply_retention()
            purged_memories = runtime.memory.purge_expired()
            expired_approvals = runtime.approvals.expire_stale()
            await runtime.recorder.record(
                Event(
                    kind="system.heartbeat",
                    source=SERVICE_SOURCE,
                    payload={
                        "uptime_s": round(time.monotonic() - started, 3),
                        "events": runtime.store.count(),
                        "purged": purged,
                        "purged_memories": purged_memories,
                        "expired_approvals": expired_approvals,
                    },
                )
            )
            count += 1
            if iterations is not None and count >= iterations:
                break
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        logger.info("serviço interrompido por sinal", extra={"component": "service"})
        raise
    finally:
        if runtime.scheduler is not None:
            await runtime.scheduler.stop()
        await sentinel.close()
        runtime.sentinel = None
        uptime = round(time.monotonic() - started, 3)
        await runtime.recorder.record(
            Event(
                kind="system.stopped",
                source=SERVICE_SOURCE,
                payload={"uptime_s": uptime, "cycles": count},
                dedup=False,
            )
        )
        logger.info(
            "serviço encerrado",
            extra={"component": "service", "uptime_s": uptime, "cycles": count},
        )
        if runtime.fabric is not None:
            await runtime.fabric.stop()
