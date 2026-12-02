# NEXUS Master Architecture

**Versão:** 1.7
**Atualizado:** 2026-12-02
**Projeto:** NEXUS — Cognitive Operating System (local-first, híbrido Rust + Python)  
**Classificação:** Arquitetura autoritativa — descreve o estado REAL do sistema (não apenas o desejado)

---

## 1. Visão Geral

NEXUS é um sistema operacional cognitivo local-first organizado em seis planos arquiteturais:

| Plano | Linguagem | Responsabilidade | Estado |
|-------|-----------|------------------|--------|
| **Control Plane** | Rust | Autoridade operacional: daemon, ciclo de vida, IPC, segurança determinística | **Implementado no código; operação pendente** (T6 autoritativo é opt-in; T7 no host alvo aberto) |
| **Cognitive Plane** | Python | Interpretação de objetivos, raciocínio, plano, memória, roteamento de modelos | **Parcial** (nexus_core v0.2.0 + 6 motores cognitivos da Fase 2 + Knowledge Graph persistente) |
| **Intelligence Plane** | Python | Multi-agente: registry, runtime, orquestrador, colaboração, revisão adversária | **Implementado** (Fase 4) |
| **Simulation Plane** | Python | Simulação universal: mundos, entidades, regras, clock, scheduler, cenários, experimentos, métricas, análise | **Parcial** (Fase 5: tipos base, clock, state manager, rules engine, event scheduler, world builder, scenario manager, metrics, analyzer, results store) |
| **Execution Plane** | Python | Tool registry, automação, sandbox e adaptadores | **Parcial** (gate e controles implementados; catálogo tem 7 ferramentas somente-leitura) |
| **Distributed & Adaptive Plane** | Python | Multi-nó, agendamento distribuído, gerenciamento avançado de recursos, consolidação de experiência, autoaperfeiçoamento controlado | **Parcial** (Fase 7: nós, node manager, resource monitor, task scheduler, experience consolidation, self-improvement) |

Os três sistemas (MIND, WORLD, OS) compartilham identidade, memória, contratos de evento, políticas de segurança e contexto operacional.

---

## 2. Topologia implementada (estado real)

O runtime local e a autoridade opcional do daemon são os componentes ativos do
desenho de software. A topologia multi-dispositivo ainda é alvo de T8–T18; os
clientes remotos ainda não estão pareados.

```
USUÁRIO / CLI / TUI / WEB HUD
      │ HTTP/WS (127.0.0.1:8765, Bearer token)
      ▼
NEXUS API (FastAPI) ─► NEXUS COGNITIVE CORE (Python)
      │                  ├ Cognitive Core (loop Plan→Execute→Reflect)
      │                  ├ Automation Engine (7 ferramentas diag. read-only)
      │                  ├ Policy Engine + Approval Manager (HITL, SHA-256)
      │                  ├ LLM Gateway (Ollama + OpenAI-compatível)
      │                  ├ Memory Store (SQLite + FTS5 + LanceDB)
      │                  ├ Knowledge Graph (SQLite: nós, arestas, proveniência)
      │                  ├ Event Store + Event Bus (persistir antes de publicar)
      │                  ├ Sandbox (bwrap), Sentinel Receiver (UDS)
      │                  └ Task Store (tarefas suspensas, checksum SHA-256)
      │ UDS (newline-JSON)
      ▼
NEXUS SENTINEL (Rust, core-rust) ─► /proc telemetry + fs watch
```

**Histórico do daemon (Fase 1–T4):** `core/nexus-daemon/` (Rust, Tokio).
> A descrição e o estado dos componentes abaixo registram entregas iniciais. O
> estado atual do daemon é o T6 descrito na seção 13: store persistente,
> recuperação de órfãos e autoridade final opt-in. A validação operacional
> continua no T7.
* barramento de eventos (memória) + store SQLite WAL com dedup;
* servidor IPC sobre Unix Domain Socket (protocolo JSON por linha, compatível com o sentinel), com handshake `Hello`/`Welcome`, autenticação por `SO_PEERCRED`/UID e soquete `0600` (T4);
* comandos de controle `Authorize`, `ApprovalRequest`, `ApprovalDecision`, `ApprovalStatus`, `ApprovalRevoke`, `Health` e `Event`, com timeout de handshake, limite de frame e versão de protocolo `1.0.0`;
* supervisor de ciclo de vida de serviços;
 * health check, logging estruturado, configuração TOML estrita;
 * security guard, policy engine e execution gate mínimos (Fase 1);
 * contratos v1.0.0 compartilhados com o Python em `contracts/` (schemas, fixtures e vetores de hash), validados pelos dois lados e usados em produção pelo IPC (T4);
 * Event Fabric com fachada única `store.append → bus.publish`, IPC com `Subscribe`/`Unsubscribe`/`Delivered`, dedup sem republicação e bridge UDS Python validando o contrato de evento antes do envio.

---

## 3. Planos Detalhados

### Control Plane (Rust)
Componentes: Nexus Daemon, System Supervisor, Identity Manager, Policy Engine, Execution Gate, Permission Manager, Approval Manager, Security Guard, Resource Manager, Service Lifecycle Manager.
* Não depende de LLM para segurança.
* Decisões de autorização determinísticas, explícitas e verificáveis.
* Contratos de wire v1.0.0 congelados em `contracts/` (evento, autorização, aprovação, resultado de execução e tool spec), com schemas JSON Schema 2020-12 e fixtures validados por Python e Rust. O módulo Rust de contratos é usado em produção pelo IPC de controle desde o T4.
* Desde o T6, o Approval Manager Rust persiste aprovações e execuções em `data/databases/nexus_approvals.db` (SQLite WAL, `0600`), expõe histórico/paginação e produz o ciclo `CLAIMED → CONSUMED`. Quando `[control_plane] enabled = true`, o daemon é a autoridade final de política, aprovação e consumo; sem o daemon a execução é negada (fail-closed). O modo local continua o padrão.

### Cognitive Plane (Python)
Componentes: Cognitive Core, Intent Engine, Context Engine, Reasoning Engine, Knowledge Engine, Decision Engine, Planner, Reflection Engine, LLM Router, Memory Manager.

**Motores cognitivos da Fase 2 (implementados e testados):**

| Módulo | Arquivo | Responsabilidade |
|--------|---------|------------------|
| Intent Engine | `nexus_core/intent_engine.py` | Interpretação e classificação de solicitações (objetivo, intenção, restrições, resultado esperado, informação necessária, riscos, capacidades) |
| Context Engine | `nexus_core/context_engine.py` | Representações contextuais enxutas com retrieval + ranqueamento de relevância (máx. 8 blocos, 2400 chars) |
| Reasoning Engine | `nexus_core/reasoning_engine.py` | Raciocínio estruturado (decomposição, evidências, hipóteses, alternativas, incerteza, contradições) sem expor CoT privado |
| Decision Engine | `nexus_core/decision_engine.py` | Comparação de decisões candidatas (evidência, risco, recursos, reversibilidade, confiança, aprovação humana) |
| Planner Engine | `nexus_core/planner_engine.py` | Planos executáveis (ID, etapas, dependências, executor, ferramentas, recursos, risco, pré-condições, critérios de sucesso, falha, estado) |
| Knowledge Engine | `nexus_core/knowledge_engine.py` | Conhecimento com proveniência (fato/suposição/hipótese/predição/simulação); nunca promove simulação a fato; persiste via Knowledge Graph quando injetado |
| Knowledge Graph | `nexus_core/knowledge_graph.py` | Nós e arestas em SQLite com proveniência, confiança, validade temporal, evidência de validação, busca e travessia BFS determinística; migração 5 |

O `Cognitive Core` (`cognitive.py`) integra esses motores de forma opcional e não destrutiva: quando fornecidos, enriquecem o loop adaptativo; quando ausentes, o comportamento existente é preservado.
* Loop: Perceber → Entender → Raciocinar → Simular → Planejar → Governar → Agir → Avaliar → Evoluir.
* Memória híbrida: episódica, semântica, procedimental, relacional, operacional, refletiva.

### Intelligence Plane
Componentes: Agent Registry, Agent Manifest, Agent Runtime, Agent Orchestrator, Multi-Agent Swarm, Collaboration Engine, Adversarial Review, Agent Lifecycle Manager.
* Agentes especializados: ORCHESTRATOR, RESEARCHER, ANALYST, STRATEGIST, ENGINEER, CRITIC, SIMULATOR, SECURITY, MEMORY CURATOR.
* Agentes nunca bypassam o Execution Gate.

**Componentes de Multi-Agent Intelligence da Fase 4 (implementados e testados):**

| Módulo | Arquivo | Responsabilidade |
|--------|---------|------------------|
| Agent Manifest | `nexus_core/agent_manifest.py` | Declaração de identidade, papel, capacidades, modelo, memória, ferramentas, limites de recurso, timeout, esquema de saída |
| Agent Registry | `nexus_core/agent_registry.py` | Registro central com validação de manifesto, estado de ciclo de vida, consultas por papel |
| Agent Runtime | `nexus_core/agent_runtime.py` | Execução isolada de agentes, validação de permissões, integração com Execution Gate, timeout, isolamento de falhas |
| Task Dispatcher | `nexus_core/task_dispatcher.py` | Atribuição de tarefas por capacidade/carga, despacho paralelo com isolamento de falhas |
| Agent Orchestrator | `nexus_core/agent_orchestrator.py` | Decomposição de objetivos em tarefas, despacho coordenado, consolidação de resultados |
| Collaboration Engine | `nexus_core/collaboration_engine.py` | Compartilhamento de contexto entre agentes, detecção de conflitos, consenso simples |
| Adversarial Review | `nexus_core/adversarial_review.py` | Revisão crítica de decisões; agentes podem discordar; consenso ≠ correção |
| Agent Lifecycle Manager | `nexus_core/agent_lifecycle.py` | Spawn, activate, suspend, resume, terminate, registro de resultados por agente |

### Simulation Plane
Componentes: World Builder, World Registry, Entity Manager, State Manager, Rules Engine, Event Scheduler, Simulation Clock, Scenario Manager, Experiment Runner, Metrics Engine, Simulation Analyzer, Results Store.
* 10 paradigmas: Agent-Based Modeling, Discrete-Event, Rule-Based, Mathematical, Probabilistic, Social, Economic, Network, Technical, Digital Twin.
* Mundos paralelos isolados com random seed e estado próprio.
* Resultados explicitamente labelados como simulados/estimados/inferidos (não predições garantidas).

**Componentes de Universal Simulation da Fase 5 (implementados e testados):**

| Módulo | Arquivo | Responsabilidade |
|--------|---------|------------------|
| Simulation Types | `nexus_core/simulation_types.py` | Contratos base: paradigmas, estados, entidades, eventos, definição de mundo, resultado |
| Simulation Clock | `nexus_core/simulation_clock.py` | Relógio de simulação por mundo (step-based ou contínuo, pausa/retomada) |
| State Manager | `nexus_core/state_manager.py` | Estado do mundo, snapshots, restauração, reprodutibilidade |
| Rules Engine | `nexus_core/rules_engine.py` | Regras declarativas determinísticas (condição → ação) |
| Event Scheduler | `nexus_core/event_scheduler.py` | Fila de eventos discretos ordenada por timestamp |
| World Builder | `nexus_core/world_builder.py` | Construção fluente de WorldDefinition; registro de mundos isolados |
| Scenario Manager | `nexus_core/scenario_manager.py` | Cenários baseline/alternativas; experimentos (Monte Carlo, sensibilidade, repetições) |
| Metrics Engine | `nexus_core/metrics_engine.py` | Coleta e agregação de métricas por mundo |
| Simulation Analyzer | `nexus_core/simulation_analyzer.py` | Análise comparativa, outliers, insights; Results Store persistente e imutável |


### Execution Plane (Python)

Componentes: Tool Registry, Automation Engine, Execution Engine, Sandbox Runtime, adaptadores (Filesystem, Process, Network, Browser, Application, API, Developer Tools).
* Todas as operações do mundo real devem passar pelo Control Plane.
* **Estado atual (T6):** o `bootstrap()` cria o `ExecutionGate` com o mesmo `PolicyEngine`/`ApprovalManager` do runtime e o injeta no `AutomationEngine`. Toda execução de ferramenta passa por `authorize → executar → commit`, com auditoria de autorização e conclusão. O modo local permanece o padrão. Com `[control_plane] enabled = true`, identidade e capacidade continuam no Python, mas política, criação/claim de aprovação e produção de `CLAIMED → CONSUMED` são decididos pelo daemon Rust via IPC; falha do daemon nega a execução (TD-015 resolvido; T4/T5 entregaram superfície e paridade; T6 moveu a autoridade final de forma opt-in).

**Componentes de Secure Agency da Fase 3 (implementados e testados):**

| Módulo | Arquivo | Responsabilidade |
|--------|---------|------------------|
| Tool Registry | `nexus_core/tool_registry.py` | Catálogo padronizado de ferramentas com metadados (risco, acesso, idempotência, timeout, schemas, limites de recurso) |
| Execution Gate | `nexus_core/execution_gate.py` | Ciclo completo de execução governada: identidade → capacidade → política → risco → aprovação → recurso → execução isolada → verificação → commit → auditoria |
| Rollback Manager | `nexus_core/rollback_manager.py` | Registro de operações e reversão via handlers (não assume reversão para ações externas irreversíveis) |
| SudoBroker | `nexus_core/sudo_broker.py` | Mediação de execuções com privilégios elevados; aprovação vinculada à operação exata; proteção contra replay e parameter swapping |
| Execution Journal | `nexus_core/execution_journal.py` | Journal imutável e auditável de execuções (SHA-256 integrity_hash por entrada) |

O `Automation Engine` (`automation.py`) executa as ferramentas com HITL, policy gating e sandbox bwrap. Ele consulta o `ExecutionGate` antes de qualquer execução e fecha o ciclo com `commit()`; o gate não reexecuta a operação. O ciclo `authorize → executar → commit` é o contrato mantido quando a autoridade migra para o Rust; no modo autoritativo, o Python não cria aprovação local e o `begin_execution` confirma `CLAIMED → CONSUMED` no daemon antes do lançamento.

### Distributed & Adaptive Plane
Componentes: Node Manager, Distributed Resource Monitor, Distributed Task Scheduler, Experience Consolidation Engine, Self-Improvement Engine, **Integration Layer**.
* Múltiplos nós isolados com heartbeats e detecção de falha.
* Agendamento de tarefas baseado em recursos (CPU, RAM, GPU, disco) com failover.
* Consolidação de experiências validadas entre nós.
* Autoaperfeiçoamento controlado com aprovação humana para políticas de segurança.
* Camada de integração que conecta todos os componentes em um fluxo cognitivo unificado.

**Componentes de Distributed & Adaptive da Fase 7 (implementados e testados):**

| Módulo | Arquivo | Responsabilidade |
|--------|---------|------------------|
| Distributed Node | `nexus_core/distributed_node.py` | Identidade, estado, recursos e capacidades de um nó no cluster |
| Node Manager | `nexus_core/distributed_node_manager.py` | Registro, heartbeats, detecção de nós inalcançáveis, inventário centralizado |
| Distributed Resource Monitor | `nexus_core/distributed_resources.py` | Agregação de recursos locais e remotos; seleção de nó para tarefas |
| Distributed Task Scheduler | `nexus_core/distributed_scheduler.py` | Agendamento baseado em recursos, failover, retry com limite de tentativas |
| Experience Consolidation | `nexus_core/experience_consolidation.py` | Consolidação de experiências validadas, detecção de padrões, reuso |
| Self-Improvement | `nexus_core/self_improvement.py` | Propostas de melhoria governadas; aprovação humana para políticas de segurança |
| Integration Layer | `nexus_core/integration.py` | Conecta todos os componentes em fluxo cognitivo unificado (Intent → Plan → Decide → Execute → Experience → Improvement) |
| Event Fabric (Outbox/Dead-Letter) | `nexus_core/event_fabric.py` | Outbox transacional no mesmo SQLite do EventStore (`append + enqueue` atômicos), retry com backoff, dead-letter com requeue preservando identidade, pump e consumidor idempotente; fachada Rust equivalente e bridge UDS Python ↔ Rust |
| Distributed Network Server | `nexus_core/distributed_network.py` | Servidor WebSocket que aceita conexões de outros nós; propaga eventos entre nós |
| Distributed Network Client | `nexus_core/distributed_network.py` | Cliente WebSocket que se conecta a nós remotos; broadcast de eventos; heartbeat remoto |

---

## 4. Pilha de Tecnologia

| Domínio | Tecnologia |
|-----------|------------|
| Autoridade do sistema | Rust |
| Async runtime | Tokio |
| Backend cognitivo | Python 3.12 + FastAPI |
| Validação | Pydantic |
| Banco de dados | SQLite (WAL) |
| Armazenamento vetorial | LanceDB |
| Grafo de conhecimento | SQLite relacional com nós, arestas, proveniência e confiança |
| LLM local | Ollama / endpoints compatíveis |
| Comunicação | UDS / WebSocket |
| Sandbox | Bubblewrap / systemd isolation |
| Testes | pytest / Rust (cargo test) |
| Empacotamento | Pacotes nativos Linux |

---

## 5. Perfis de Recursos

| Perfil | Componentes |
|--------|-------------|
| **MINIMAL** | Daemon, memória básica, API, um modelo leve, monitoramento essencial |
| **STANDARD** | Cognitive Core, Planner, recuperação de memória, concorrência limitada de agentes |
| **ADVANCED** | Colaboração multi-agente, múltiplos modelos, simulações paralelas, GPU |
| **DISTRIBUTED** | Vários nós, provedores remotos, agentes distribuídos, agendamento de carga |

Componentes pesados são opcionais; máquina de baixo recurso retém o núcleo funcional.

---

## 6. Interface com o Usuário

* CLI (operacional), TUI (curses, somente-leitura), Web HUD (dashboard single-page), Desktop GUI (GTK4 — planejado, não implementado).
* Identidade visual: fundo grafite escuro, acentos esmeralda/teal, superfícies vidro, alta densidade de informação.

---

## 7. Consistência com a Especificação Mestre

A arquitetura atual segue os princípios: local-first, model-agnostic, modular, persistente, event-driven, secure-by-design, observable, reversible, resource-aware, extensible, reproducible, human-governed.

Gaps principais em relação ao alvo: GTK4 GUI, perfis de recurso implementados como código ativo, catálogo de ferramentas ainda somente-leitura, branding `zeus` remanescente e criptografia do Task Store desativada por padrão.

---

## 8. Estado de validação e hardening (2026-11-12)

> Snapshot da auditoria em 2026-11-12. Os estados e lacunas dessa seção são
> históricos; consulte as seções 13–15 para atualizações de T6–T8.

A auditoria de 2026-11-12 corrigiu defeitos reais sem alterar os contratos públicos:

| Área | Correção |
|------|----------|
| CLI | `--config`/`--json` aceitos antes ou depois de subcomandos aninhados |
| API | Ordem da rota `/approvals/history`; `paradigm` de cenários normalizado e validado com 422 |
| Event Fabric | Payload canônico, envelopes legados, metadados de severidade/correlação/dedup, migração de dead-letter |
| Execution Journal | `integrity_hash` recalculado em `update_status` |
| Simulation Analyzer | Timestamps epoch, reconstrução de eventos persistidos e integridade |
| SQLite | `nexus_core/sqlite_utils.py::connect_db` com `busy_timeout`, commit/rollback e fechamento garantido |
| Task Store | Chave vazia tratada, escrita atômica `0600` com `O_NOFOLLOW`/fsync, leitura UTF-8 |
| Vector Store | Compatibilidade `list_tables`/`table_names`, escape de literais e `upsert` idempotente |
| Distributed Network | `created_at`/dedup preservados; timestamps de protocolo e heartbeat em `time.time()` |
| Frontend | Painel Segurança carrega aprovações pendentes e decide via `/approvals/{id}/decide` |
| Configuração LLM | Cadeia local alinhada aos modelos Ollama realmente instalados (`nexusorbe-*`) |

**Validação:** 410 testes + 12 subtests passando; `cargo test` no daemon com 34 testes (7 de contrato); `compileall`, `node --check` e `git diff --check` limpos. O `ruff` ainda reporta 440 achados pré-existentes, não tratados no T0/T1.

**Limitações atuais:** contexto remoto do Ollama fixo em 4096 tokens; Qwen3 é substancialmente mais lento que Gemma 4 no host remoto; o NEXUS não usa o Ollama remoto por exigir HTTPS e autorização explícita para provedores remotos.

---

## 9. T2 — Event Fabric único (2026-11-14)

O T2 fechou o risco de consistência entre EventStore e outbox:

* migração 4 (`event_fabric`) cria `outbox`, `dead_letter` e
  `consumer_processed` no mesmo SQLite do EventStore; `EventFabric.emit`
  executa `append + enqueue` em uma única transação e faz rollback do evento se
  o enqueue falhar;
* falha de entrega agenda retry exponencial; após `max_attempts`, a entrada vai
  para dead-letter e pode ser reenfileirada preservando `event_id` e
  `entry_id`;
* `IdempotentConsumer` grava o marcador só depois do handler bem-sucedido e
  absorve duplicatas por `event_id` e `dedup_key`; a garantia é de efeito
  at-most-once por consumidor no processo único atual;
* no Rust, `EventFabric` é a única porta `store.append → bus.publish`; o IPC
  implementa `Subscribe`/`Unsubscribe`/`Delivered` reais e o wire rejeita
  campos desconhecidos;
* a bridge `nexus_core/event_bridge.py` usa o mesmo protocolo newline-JSON do
  daemon e valida o contrato de evento v1.0.0 antes de publicar.

**Fora do escopo do T2:** outbox durável e offsets/acks por assinante no Rust
(o barramento continua em memória), claim transacional de consumidores entre
processos, autenticação/TLS na bridge e promoção dos contratos de autorização
a produção. Esses itens pertencem ao T4–T6.

**Atualização T10 (2026-11-22):** o daemon agora persiste as entregas destinadas
a assinantes locais, com replay opcional e ACK ordenado via IPC/bridge. Isso
permite recuperar pendências após reinício. Claim concorrente, retenção, presença
e identidade de dispositivo continuam pendentes; veja TD-021.

**Validação:** 434 testes + 12 subtests Python; `cargo test` no daemon com 39
testes. `compileall`, `node --check` e `git diff --check` limpos nos arquivos do
T2; o `ruff` global continua com achados pré-existentes.

---

## 10. T3 — Knowledge Graph persistente (2026-11-14)

O T3 tornou o conhecimento durável e consultável sem criar um segundo banco:

* a migração 5 (`knowledge_graph`) cria `knowledge_nodes` e `knowledge_edges`
  no mesmo SQLite governado do EventStore/outbox, com índices, FKs
  `ON DELETE CASCADE` e `CHECK` de confiança;
* cada nó/aresta carrega `kind`, `source`, `source_ref`, `confidence`,
  `expires_at`, `validated_by`, `validation_evidence`, `properties` e
  `metadata`; enums são persistidos pelo `.name`;
* toda escrita valida identificadores, confiança em `[0,1]`, JSON com
  `allow_nan=False`, timezone de `expires_at` e limites de consulta;
* `list_nodes`/`list_edges` excluem expirados por padrão, `search_nodes`
  ranqueia label/propriedades e `traverse` faz BFS determinística com prevenção
  de ciclos e limite de profundidade;
* `KnowledgeEngine(store=KnowledgeGraph)` persiste registros como nós
  `knowledge_record`; sem store, o modo em memória continua intacto;
* `SIMULATION` nunca é promovido a `FACT`: a promoção exige `validated_by`
  explícito, registra evidência e recusa simulações;
* o `bootstrap()` injeta o engine persistente no `CognitiveCore` e `health()`
  publica contagens agregadas do grafo. Consultas HTTP/TUI ficam para o T12.

**Fora do escopo do T3:** banco de grafo externo, versionamento de arestas,
cache de travessia, endpoints de API e autoridade de segurança no Rust. O grafo
é uma API Python interna; a API continua local e o gate continua em Python até
o Control Plane (T4–T6).

**Validação:** 461 testes + 12 subtests Python; `cargo test` no daemon
permanece em 39 testes porque o T3 não alterou o Rust. `compileall`,
`node --check` e `git diff --check` limpos nos arquivos do T3; o `ruff` global
continua com achados pré-existentes.

---

## 11. T4 — IPC de controle no daemon Rust (2026-11-14)

> Registro da entrega T4. A situação atual do daemon está descrita na seção 13.

O T4 transformou o IPC do daemon em uma superfície de controle local sem mover
a autoridade final de segurança:

* todo cliente envia `Hello {protocol_version, component_id}` e recebe
  `Welcome` ou `VersionMismatch`; `IPC_PROTOCOL_VERSION` é `1.0.0` e a
  compatibilidade é apenas por major (`1.x`);
* a autenticação acontece antes do handshake, via `SO_PEERCRED`/`geteuid`: o
  peer precisa ter o mesmo UID efetivo do daemon, sem exceção para root; o
  soquete é `0600`;
* handshake tem timeout de 10 s, escrita 5 s e frames são limitados a 1 MiB
  (linha sem terminador é recusada);
* comandos disponíveis: `Authorize`, `ApprovalRequest`, `ApprovalDecision`,
  `ApprovalStatus`, `Health` e `Event`; respostas de controle carregam
  `protocol_version`;
* `contracts.rs` passou de test-only para produção e valida
  `AuthorizationRequest`, `ApprovalRequest` e `ApprovalDecision` com os mesmos
  fixtures/`deny_unknown_fields`; eventos são validados antes de entrar no
  Event Fabric;
* `ExecutionGate::authorize_request` espelha a classificação do Python:
  `CRITICAL` nega; `HIGH`/`MEDIUM` exigem aprovação; `LOW` com escrita fora de
  `SAFE_ZONE` ou autonomia insuficiente exige aprovação; risco desconhecido e
  contrato inválido negam;
* `ApprovalManager` do daemon usa hash canônico JCS/SHA-256, TTL padrão de
  3600 s, decisão única, claim atômico e uso único; `APPROVED` vira `CLAIMED`
  na autorização, e `CLAIMED → CONSUMED` é fechado no T5;
* aprovações são em memória: reiniciar o daemon invalida pendências
  (fail-closed). Revogação e paridade ampla foram fechadas no T5; persistência
  e histórico continuam pendentes (TD-022);
* a bridge `nexus_core/event_bridge.py` negocia o handshake e adiciona
  `authorize`, `approval_request`, `approval_decide` e `approval_status`,
  validando contratos na saída e na resposta.

**Fora do escopo do T4:** mover a autoridade final para o Rust, persistir
aprovações, outbox/offsets duráveis por assinante, TLS, autenticação por token
e rate limit. O runtime Python continua sendo o gate obrigatório; a API
permanece local e não deve ser exposta remotamente até o T6.

**Validação na entrega do T4:** 468 testes + 12 subtests Python; `cargo test`
no daemon com 67 testes. `compileall`, `node --check` e `git diff --check`
limpos nos arquivos do T4; o `ruff` global continua com achados pré-existentes.

---

## 12. T5 — Paridade de Policy Engine e Approval Manager (2026-11-14)

> Snapshot ao fim do T5. A persistência e a autoridade final foram entregues
> depois, no T6; consulte a seção 13 para o estado atual.

O T5 fecha a paridade de decisão e de ciclo de vida entre Python e Rust, ainda
sem mover a autoridade final:

* `PolicyEngine::evaluate_tool` espelha `PolicyEngine.evaluate`; o método
  separado `evaluate_authorization` continua espelhando
  `ExecutionGate._classify_risk`;
* a divergência normativa é explícita: escrita `LOW` em `SAFE_ZONE` é `ALLOW`
  no Policy Engine puro e `REQUIRES_APPROVAL` no Execution Gate sem autonomia
  suficiente; ambos os comportamentos têm teste;
* `contracts/fixtures/parity/policy_cases.json` (10 casos) é lido por
  `tests/test_policy_parity.py` e pelos testes Rust;
* o `ApprovalManager` Rust agora cobre `PENDING → APPROVED|DENIED|EXPIRED|
  REVOKED`, `APPROVED → CLAIMED|REVOKED|EXPIRED` e `CLAIMED → CONSUMED`, com
  `revoke`, `verify_action`, `mark_consumed` e TTL por solicitação;
* `contracts/fixtures/parity/approval_lifecycle.json` (6 cenários) é executado
  pelos dois lados; o `claim` do Python é modelado como
  `verify_action + claim_approval`, porque o gate Python separa as etapas;
* o IPC ganhou `ApprovalRevoke {approval_id}` e a bridge Python ganhou
  `approval_revoke`; consumo não é comando público — será chamado pelo ciclo
  de execução do T6;
* aprovações do daemon continuam em memória, sem persistência/histórico
  (TD-022). Reiniciar é fail-closed; o Python segue sendo a autoridade final.

**Fora do escopo do T5:** mover a autoridade para o Rust, persistir aprovações,
outbox/offsets duráveis, TLS, token e rate limit. A API permanece local.

**Validação:** 494 testes + 12 subtests Python; `cargo test` no daemon com 77
testes. `compileall`, `git diff --check` e `ruff` nos arquivos do T5 limpos.

---

## 13. T6 — Execution Gate autoritativo no Rust (2026-11-16)

O T6 moveu a autoridade final de execução para o daemon, mantendo o modo local
como padrão e preservando o contrato `authorize → executar → commit`:

* `ApprovalStore` persiste `approvals` e `executions` em
  `data/databases/nexus_approvals.db` com o schema compartilhado do Python,
  WAL, transações e permissão `0600`;
* o bootstrap abre o store e recupera execuções órfãs; reiniciar o daemon não
  apaga mais aprovações nem histórico;
* o IPC ganhou `ApprovalList`, `ApprovalVerify`, `ApprovalClaim`,
  `ApprovalExpire`, `ExecutionStart`, `ExecutionComplete`, `ExecutionStatus` e
  `ExecutionRecover`; `ExecutionStart` produz `CLAIMED → CONSUMED` +
  `STARTING` e `ExecutionComplete` grava o estado terminal;
* `Authorize` com `approval_id` valida o hash canônico e faz
  `APPROVED → CLAIMED` atomicamente, preservando a proteção contra replay e
  parameter swapping;
* `nexus_core/control_plane.py` adiciona `ControlPlaneClient` e
  `RustApprovalManager`; em modo autoritativo o Python não abre o SQLite de
  aprovações para escrita (sem dual-write) e usa apenas IPC;
* `[control_plane] enabled = false` permanece o padrão. Com `enabled = true`,
  identidade/capacidade continuam no Python, mas política, aprovação e consumo
  são decididos pelo Rust. Falha em `authorize` retorna `DENIED`; falha em
  `begin_execution`/`commit` impede ou interrompe a execução;
* o `AutomationEngine` autoritativo não cria aprovação local: o
  `REQUIRES_APPROVAL` traz o `approval_id` do daemon e o `begin_execution`
  confirma `CLAIMED → CONSUMED` antes do runner;
* bootstrap com daemon indisponível sobe degradado e `health()` publica
  `control_plane.status = "unavailable"`, mantendo execuções negadas até o
  daemon voltar.

**Fora do escopo do T6:** TLS, token, rate limit, exposição remota do socket,
outbox/offsets duráveis por assinante e identidade multi-host (T8–T10). A API
continua local e o modo local continua sendo o padrão operacional.

**Validação:** 516 testes + 12 subtests Python; `cargo test` no daemon com 86
testes. `compileall`, `node --check` e `git diff --check` limpos nos arquivos do
T6.

---

## 14. Estado operacional e próximos passos

O [roadmap](../ROADMAP.md) é a fonte de progresso e dependências.

- **T6:** o Execution Gate autoritativo está implementado no daemon Rust;
  permanece opt-in e depende de validação operacional no T7.
- **T7:** o ADR 0022, as units, o backup e o runbook existem; a validação
  operacional e o restore no host alvo continuam pendentes.
- **T8:** T8.1–T8.4, pairing P-256, rotação de credenciais e rotas locais estão
  implementados. Integração geral ao gate, agentes, painel, clientes e restore
  validado ainda faltam.
- **T10:** entregas locais duráveis, replay e ACK estão implementados; claim
  concorrente, retenção, presença e transporte remoto ainda faltam.
- **T9 e T11–T20:** gateway autenticado, namespaces, personalidade, malha LLM,
  clientes, DR e expansão futura seguem como entregas abertas.

Não habilitar o modo autoritativo no servidor até o gate T7.6 do
[`plano T7`](NEXUS_T7_EXECUTION_PLAN.md). Não expor o socket IPC pela rede.

## 15. Registro de validação

- A execução completa da árvore atual (2026-11-28) registrou 569 testes Python,
  12 subtests, 139 testes Rust no daemon, 3 no sentinel e 3 no frontend. O
  `ruff` ficou em 60 achados, todos de política de erro (`BLE001`, `S110`,
  `TRY004`), com o gate `E9,F63,F7,F82` limpo.
- O baseline histórico do ADR 0021 (T6, 2026-11-16) permanece em 516 testes
  Python, 12 subtests e 86 testes Rust no daemon.
- O ADR 0023 registra validações focadas de T8.1–T8.4, incluindo 134 testes
  Rust e 109 testes Python na validação do T8.4.
- A validação no host definitivo do T7 continua pendente.
