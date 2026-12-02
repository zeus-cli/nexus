<div align="center">
  <img src="share/icons/hicolor/scalable/apps/nexus.svg" width="96" alt="Ícone do NEXUS">
  <h1>NEXUS</h1>
  <p><strong>Cognição local, memória persistente e execução sob controle.</strong></p>
  <p>Python · Rust · Linux · Local-first</p>
  <p>
    <a href="https://github.com/zeus-cli/nexus/actions/workflows/ci.yml">
      <img src="https://github.com/zeus-cli/nexus/actions/workflows/ci.yml/badge.svg" alt="Estado do CI">
    </a>
  </p>
  <p>
    <a href="#comece-em-minutos">Comece em minutos</a> ·
    <a href="#status-do-projeto">Status</a> ·
    <a href="#arquitetura">Arquitetura</a> ·
    <a href="#segurança">Segurança</a> ·
    <a href="#documentação">Documentação</a>
  </p>
</div>

---

O NEXUS é uma plataforma cognitiva local-first para Linux. Ela reúne modelos de
linguagem, planejamento, memória e agentes em um runtime que mantém a execução
de ferramentas sujeita a políticas e aprovação humana.

## O que o NEXUS oferece

| Capacidade | Descrição |
|---|---|
| **Cognição e agentes** | Interpretação de objetivos, planejamento, reflexão e coordenação de agentes. |
| **Memória persistente** | SQLite, FTS5 e LanceDB para registros e busca híbrida. |
| **Modelos de linguagem** | Roteamento entre provedores, com Ollama opcional para inferência local. |
| **Execução governada** | Políticas, aprovações, sandbox e trilha de auditoria. |
| **Interfaces locais** | CLI, TUI, API e Web HUD para acompanhar e operar o runtime. |

## Status do projeto

> **Em desenvolvimento.** A base local existe, mas a implantação e a experiência
> multi-dispositivo ainda não foram concluídas.

| Etapa | Situação | Progresso e limites |
|---|---|---|
| **T6 — Execution Gate** | Concluído no código | Autoridade Rust opt-in; a validação operacional faz parte do T7. |
| **T7 — Implantação** | Em andamento | Units e backup preparados; validação operacional e restore no host alvo ainda estão pendentes. |
| **T8 — Identidade** | Parcial | Pairing P-256 e rotação de credenciais integrados ao daemon; faltam integração geral ao gate, agentes, clientes e restore validado. |
| **T10 — Event Fabric** | Parcial | Entregas locais duráveis, replay e ACK; claim concorrente, retenção e transporte remoto ainda faltam. |
| **T9 e T11–T20** | Entregas abertas | Gateway multi-dispositivo e etapas posteriores ainda não foram concluídos, embora existam componentes de base. |

O catálogo de automação permanece limitado a sete diagnósticos somente leitura.
Consulte o [roadmap](ROADMAP.md) para progresso, dependências e próximos passos.

## Comece em minutos

**Requisitos:** Linux, Python 3.11 ou superior e `bubblewrap` para execução
isolada. A toolchain Rust é necessária para compilar o daemon e o sentinel;
Ollama é opcional.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .

python -m nexus_core status
python -m nexus_core serve
```

A API local escuta em `127.0.0.1:8765`. O token é criado em
`data/secrets/api_token` quando necessário.

### Comandos úteis

```bash
python -m nexus_core --help
python -m nexus_core llm models
python -m nexus_core task run --prompt "Analise os logs e sugira melhorias"
```

`config/nexus.toml` é um exemplo de configuração local. Confira os modelos
disponíveis antes de usar a cadeia configurada; o provedor remoto de exemplo
vem desabilitado e sem credenciais.

## Arquitetura

O runtime Python concentra cognição, memória, agentes e interfaces. O daemon
Rust oferece controle determinístico e pode assumir a autoridade de execução
quando `[control_plane] enabled = true`; essa opção permanece desativada por
padrão. O sentinel Rust fornece telemetria por socket local.

Veja a [arquitetura resumida](ARCHITECTURE.md) e a
[arquitetura mestre](docs/NEXUS_MASTER_ARCHITECTURE.md) para os componentes,
limites e planos futuros.

## Segurança

> [!IMPORTANT]
> A API usa um token local e aceita apenas loopback. Não exponha a API ou o
> socket do daemon à rede sem um desenho de autenticação e transporte revisado.

- Ações passam por política, aprovações e registro de auditoria.
- Provedores remotos exigem HTTPS e autorização explícita; o egress respeita os
  níveis de privacidade configurados.
- A criptografia do Task Store é opcional e precisa ser configurada
  explicitamente.
- Identidade e autenticação individuais para clientes remotos ainda não estão
  completas.

Leia [SECURITY.md](SECURITY.md) antes de habilitar ferramentas ou provedores
remotos.

## Desenvolvimento

Para executar as principais verificações do CI, instale as dependências de teste e
tenha Node.js 22 e a toolchain Rust disponíveis:

```bash
python -m pip install pytest==9.2.0 pytest-asyncio==1.4.1.post1 ruff==0.17.4
python -m pytest tests/ -q
ruff check nexus_core tests --select E9,F63,F7,F82
cargo test --manifest-path core/nexus-daemon/Cargo.toml
cargo test --manifest-path core-rust/Cargo.toml
node --test tests/web_frontend.test.cjs
```

## Documentação

| Documento | Conteúdo |
|---|---|
| [Índice da documentação](docs/README.md) | Onde encontrar guias, decisões e histórico |
| [Roadmap](ROADMAP.md) | Entregas, dependências e estado do projeto |
| [Arquitetura](ARCHITECTURE.md) | Componentes e fronteiras atuais |
| [Decisões arquiteturais](docs/NEXUS_ARCHITECTURE_DECISIONS.md) | ADRs e decisões por etapa |
| [Dívida técnica](docs/NEXUS_TECHNICAL_DEBT.md) | Limitações e próximas ações |
| [Plano e runbook de implantação](docs/NEXUS_T7_EXECUTION_PLAN.md) | Preparação, operação e validação |
| [Segurança](SECURITY.md) | Controles, riscos residuais e práticas de proteção |
