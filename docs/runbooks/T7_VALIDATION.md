# NEXUS T7 — Runbook de Validação no Host

**Versão:** 1.1
**Atualizado:** 2026-12-03
**Host alvo:** servidor principal (`nexus` como usuário de serviço)
**Plano:** `docs/NEXUS_T7_EXECUTION_PLAN.md`

Este runbook executa e comprova o T7 no host real. Cada fase tem comandos,
resultado esperado e um espaço de evidência. **Não feche o T7 sem o restore
drill (Fase G) e o teste fail-closed (Fase H).**

Convenções:

```bash
export NEXUS_ROOT="$HOME/Documentos/nexus"
export NEXUS_PY="$NEXUS_ROOT/.venv/bin/python"
cd "$NEXUS_ROOT"
```

Registre no início:

```bash
date -Is
git rev-parse HEAD
```

| Evidência | Valor |
|---|---|
| Data/hora | 2026-12-03 (validação parcial) |
| Commit | `0b77ce7` (checkout com alterações locais preservadas) |

### Inventário e evidências

Os inventários do ambiente de desenvolvimento e do host alvo foram realizados.
Detalhes que identifiquem equipamentos, contas ou instalações e as saídas
completas devem permanecer em local privado, fora do repositório.

Não instalar dependências, configurar firewall/rede nem ativar serviços no
ambiente de desenvolvimento como substituto do host alvo. As fases seguintes
devem registrar a validação do servidor alvo.

---

## Fase A — Inventário e pré-requisitos

```bash
lsb_release -a
uname -r
lscpu | sed -n '1,25p'
free -h
lsblk -f
df -h / /home /mnt
lspci -k | grep -A 3 -Ei 'vga|3d|display' || echo "acelerador PCI não identificado"
```

- [ ] GPU/VRAM identificadas e compatíveis com o modelo escolhido (D6).
- [ ] Disco de dados e disco de backup identificados (D3).
- [ ] Host dedicado ou limites de recurso definidos.

**Evidência:** guardar o inventário e as saídas detalhadas em local privado;
registrar aqui apenas a conclusão e o commit validado.

---

## Fase B — Dependências e build

```bash
sudo apt update
sudo apt install -y python3.12-venv build-essential bubblewrap sqlite3 \
  git curl jq restic ufw

# Rust (se ainda não instalado)
command -v cargo || curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh

python3 -m venv .venv
.venv/bin/pip install -e .
cargo build --release --manifest-path core/nexus-daemon/Cargo.toml
cargo build --release --manifest-path core-rust/Cargo.toml

ls -l core/nexus-daemon/target/release/nexus-daemon \
      core-rust/target/release/nexus-sentinel \
      .venv/bin/python
```

- [ ] Binários release existem e são executáveis.
- [ ] `.venv/bin/python -m nexus_core status` responde (mesmo sem as units).

**Evidência:** versões de Python/Rust/restic e caminho dos binários.

**Suíte isolada — 2026-12-03:** na revisão `0b77ce7`,
`.venv/bin/python -m pytest tests/ -q -o cache_dir=/tmp/pytest-cache` resultou
em 568 testes aprovados, 1 falha e 12 subtests aprovados. A execução usou rede
isolada, raiz somente leitura e `/tmp` e `data/` temporários. O
`test_hybrid_search` antigo exigia um modelo de embeddings ausente do cache
isolado. Em medição separada, a importação da biblioteca levou 6,32 s, acima
do limite de carregamento de 5 s. O teste corrigido de `18b869c`, com vetores
determinísticos, passou separadamente contra o código instalado, sem alterar o
checkout do servidor. Isso não substitui a atualização da implantação nem uma
suíte completa verde.

---

## Fase C — Units, linger e boot

```bash
mkdir -p ~/.config/systemd/user
cp systemd/nexus-daemon.service \
   systemd/nexus-core.service \
   systemd/nexus-sentinel.service \
   systemd/nexus-backup.service \
   systemd/nexus-backup.timer \
   ~/.config/systemd/user/

systemctl --user daemon-reload
systemd-analyze --user verify

# Sem linger, units de usuário só sobem no login.
sudo loginctl enable-linger "$USER"
loginctl show-user "$USER" -p Linger    # esperado: Linger=yes

systemctl --user enable --now nexus-daemon.service
systemctl --user enable --now nexus-core.service
systemctl --user enable --now nexus-sentinel.service
# Habilite o timer de backup somente após a configuração e verificação da Fase G.

systemctl --user list-units 'nexus*' --all
systemctl --user is-active nexus-daemon nexus-core nexus-sentinel
systemctl --user is-enabled nexus-daemon nexus-core nexus-sentinel
```

- [x] Três serviços `active` e `enabled`.
- [x] `Linger=yes`.
- [x] `systemd-analyze --user verify` sem erros.
- [x] Após o reinício completo do host, os três voltam sozinhos e
  `$NEXUS_PY -m nexus_core status` responde.

**Evidência — 2026-12-03:** após o reboot completo, a tarefa de inicialização
do host iniciou o ambiente automaticamente; daemon e sentinel já estavam ativos
antes do login do usuário de serviço. Os três serviços estavam `active` e
`enabled`, `Linger=yes`, a verificação das cinco units passou e
`nexus_core status` reportou `ok`.

---

## Fase D — Socket, permissões e shutdown gracioso

```bash
stat -c '%a %U:%G %n' data/run/nexus-daemon.sock
# esperado: 600 nexus nexus

ss -xl | grep nexus-daemon
```

Teste de encerramento gracioso:

```bash
systemctl --user stop nexus-daemon.service
journalctl --user -u nexus-daemon -n 30 --no-pager

$NEXUS_PY - <<'PY'
import sqlite3
conn = sqlite3.connect("data/databases/nexus_daemon_events.db")
rows = conn.execute("SELECT kind FROM events ORDER BY rowid DESC LIMIT 5").fetchall()
print([row[0] for row in rows])
conn.close()
PY
# esperado conter system.stopped

systemctl --user start nexus-daemon.service
```

Teste de restart automático:

```bash
systemctl --user kill --signal=KILL nexus-daemon.service
sleep 6
systemctl --user is-active nexus-daemon.service   # esperado: active
```

- [x] Socket `0600`, dono `nexus`.
- [ ] `stop` produz `system.stopped` e sai com código 0.
- [x] `SIGKILL` faz o systemd reiniciar o daemon.
- [x] Outro UID não conecta (a recusa por `SO_PEERCRED` é coberta por
  `cargo test ipc::server::tests::peer_uid_mismatch_is_rejected_before_handshake`).

**Evidência — 2026-12-03:** `stat` confirmou `0600` e o proprietário; outro UID
teve a conexão negada pela permissão do socket, sem testar isoladamente o
`SO_PEERCRED`. Após `kill -KILL` no PID do daemon, o systemd o reiniciou e
`PRAGMA integrity_check` retornou `ok` nos bancos de aprovações, eventos e
eventos do daemon. Um `SIGTERM` direto ao PID registrou `system.stopped` e
saída 0; `systemctl --user stop` ainda não foi executado.

---

## Fase E — GPU, Ollama e catálogo de modelos

```bash
lspci -k | grep -A 3 -Ei 'vga|3d|display' || echo "acelerador PCI não identificado"
ollama --version
systemctl status ollama --no-pager
ollama list
ollama ps
curl -s http://127.0.0.1:11434/api/tags | jq -r '.models[].name'

$NEXUS_PY -m nexus_core llm models
time $NEXUS_PY -m nexus_core llm complete \
  --prompt "Responda apenas: ok" --max-tokens 16
```

Se o Ollama precisar de ajuste de VRAM/loopback:

```bash
sudo systemctl edit ollama
# [Service]
# Environment="OLLAMA_HOST=127.0.0.1:11434"
# Environment="OLLAMA_MAX_LOADED_MODELS=1"
# Environment="OLLAMA_KEEP_ALIVE=10m"
sudo systemctl daemon-reload
sudo systemctl restart ollama
```

- [ ] `ollama ps` mostra GPU (não 100% CPU).
- [ ] Catálogo em `config/nexus.toml` bate com `ollama list` (TD-018).
- [ ] Completion local responde; latência registrada.
- [ ] Ollama escuta apenas em `127.0.0.1:11434`.

**Evidência:** diagnóstico do driver, `ollama ps` e tempo da completion;
guardar saídas que identifiquem o equipamento em local privado.

---

## Fase F — Rede privada, TLS e firewall

Em 2026-12-03, o acesso por túnel SSH na LAN foi validado. Os critérios de
tailnet abaixo não foram verificados; o plano e o ADR precisam ser alinhados
à implantação antes do aceite.

```bash
# Tailscale (ou WireGuard, conforme ADR 0022)
sudo tailscale up --ssh
tailscale status

sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow in on tailscale0
# Só habilite SSH na LAN se realmente precisar:
# sudo ufw allow ssh
sudo ufw --force enable
sudo ufw status verbose

ss -lntp | grep -E ':(8765|11434)\b'
```

De outro dispositivo da LAN, substitua `IP_LAN_DO_SERVIDOR` pelo endereço do servidor:

```bash
nmap -Pn -p 8765,11434 IP_LAN_DO_SERVIDOR
# esperado: closed/filtered
# sem nmap: nc -zv IP_LAN_DO_SERVIDOR 8765 ; nc -zv IP_LAN_DO_SERVIDOR 11434
```

- [ ] Acesso administrativo funciona pela tailnet.
- [ ] 8765 e 11434 invisíveis na LAN.
- [ ] TLS do T7 = criptografia da tailnet; **não** há proxy público (T9).
- [ ] Decisão registrada no ADR 0022.

**Evidência:** `tailscale status`, `ufw status verbose`, saída do scan.

---

## Fase G — Backup baseline e restore drill

Em 2026-12-03, o host ainda não tinha destino externo configurado e o timer
estava inativo. Não habilite o timer antes de configurar e verificar o backup.

### G.1 Configurar o repositório

Monte o disco externo (de preferência LUKS) em `/mnt/nexus-backup` antes de
continuar; o repositório **não** deve ficar em `/home` por causa do
`ProtectHome=read-only` da unit.

```bash
sudo mkdir -p /mnt/nexus-backup
mountpoint -q /mnt/nexus-backup && sudo chown "$USER":"$USER" /mnt/nexus-backup

install -d -m 700 "$HOME/.config/nexus"
if [[ ! -f "$HOME/.config/nexus/restic-password" ]]; then
  (umask 077; openssl rand -base64 32 > "$HOME/.config/nexus/restic-password")
fi

cp -n config/backup.env.example config/backup.env
chmod 600 config/backup.env
# editar NEXUS_BACKUP_REPO e NEXUS_BACKUP_PASSWORD_FILE

mountpoint -q /mnt/nexus-backup && scripts/backup-baseline.sh
```

Verificação:

```bash
set -a; source config/backup.env; set +a
export RESTIC_REPOSITORY="$NEXUS_BACKUP_REPO"
export RESTIC_PASSWORD_FILE="$NEXUS_BACKUP_PASSWORD_FILE"
restic snapshots
restic check
```

Após o backup manual e o `restic check` limpo, teste o serviço:

```bash
systemctl --user start nexus-backup.service
systemctl --user show nexus-backup.service -p Result -p ExecMainStatus
journalctl --user -u nexus-backup.service -n 50 --no-pager
```

Se o serviço terminou sem erros, habilite o timer:

```bash
systemctl --user enable --now nexus-backup.timer
systemctl --user is-active nexus-backup.timer
```

- [ ] Backup manual concluído e `restic check` limpo.
- [ ] `nexus-backup.service` executado sem erro e timer ativo.
- [ ] Retenção 7 diários / 4 semanais configurada.

### G.2 Restore drill (obrigatório)

```bash
RESTORE=$(mktemp -d /tmp/nexus-restore.XXXXXX)
set -a; source config/backup.env; set +a
RESTIC_REPOSITORY="$NEXUS_BACKUP_REPO" \
RESTIC_PASSWORD_FILE="$NEXUS_BACKUP_PASSWORD_FILE" \
  restic restore latest --target "$RESTORE"

SNAP=$(find "$RESTORE" -type d -name 'nexus-backup.*' | head -1)
echo "$SNAP"
mkdir -p "$SNAP/data"
cp -a "$SNAP/databases" "$SNAP/data/"
for d in tasks memory vectors secrets; do
  [ -d "$SNAP/state/$d" ] && cp -a "$SNAP/state/$d" "$SNAP/data/"
done

$NEXUS_PY - "$SNAP/data/databases" <<'PY'
import pathlib
import sqlite3
import sys

for db in sorted(pathlib.Path(sys.argv[1]).glob("*.db")):
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        print(db.name, conn.execute("PRAGMA integrity_check;").fetchone()[0])
    finally:
        conn.close()
PY

# A configuração restaurada resolve data_dir relativo ao snapshot.
time $NEXUS_PY --config "$SNAP/config/nexus.toml" events verify
time $NEXUS_PY --config "$SNAP/config/nexus.toml" status --json | jq '.status'
```

- [ ] `PRAGMA integrity_check` = `ok` em todos os bancos.
- [ ] `events verify` passa no snapshot.
- [ ] `status` do snapshot responde.
- [ ] RTO medido (tempo entre `restic restore` e status ok).
- [ ] Token da API rotacionado depois do drill
  (`$NEXUS_PY -m nexus_core token rotate`).
- [ ] RPO/RTO registrados (baseline sugerido: RPO 24 h, RTO 1 h).

**Evidência:** ID do snapshot, saída do integrity check, tempo do restore.

---

## Fase H — Control Plane autoritativo (T6 no host)

Só execute esta fase com G concluída.

Em 2026-12-03, oito testes focados de aprovação, persistência e fail-closed
passaram localmente e no host em ambiente isolado; um teste Rust de recuperação
de órfãos passou localmente. Eles não substituem esta validação com o gate
autoritativo no host, que permanece desativado.

### H.1 Habilitar

```bash
cp config/nexus.toml /tmp/nexus.toml.bak

$NEXUS_PY - <<'PY'
from pathlib import Path

path = Path("config/nexus.toml")
text = path.read_text()
head, separator, tail = text.partition("[control_plane]")
assert separator, "seção [control_plane] ausente"
path.write_text(head + separator + tail.replace("enabled = false", "enabled = true", 1))
PY

systemctl --user restart nexus-core.service
$NEXUS_PY -m nexus_core status --json | jq '.control_plane'
# esperado: enabled=true, authoritative=true, status="ok"
```

### H.2 Caminho feliz (execução via daemon)

```bash
$NEXUS_PY -m nexus_core diagnostics run sys.uptime
# esperado: saída do uptime; autorização via IPC do daemon
```

### H.3 Aprovação HITL e `CLAIMED → CONSUMED`

```bash
# Força aprovação numa ferramenta de leitura, reduzindo a autonomia.
cp config/nexus.toml /tmp/nexus-autonomy.toml.bak
$NEXUS_PY - <<'PY'
from pathlib import Path
path = Path("config/nexus.toml")
text = path.read_text()
path.write_text(text.replace("autonomy_level = 1", "autonomy_level = 0", 1))
PY
systemctl --user restart nexus-core.service

$NEXUS_PY -m nexus_core diagnostics run sys.uptime; echo "exit=$?"
# esperado: exit=3 e "aprovação necessária: <ID>"

$NEXUS_PY -m nexus_core approvals list
ID=<ID_DA_SAIDA_ANTERIOR>
$NEXUS_PY -m nexus_core approvals approve "$ID"
$NEXUS_PY -m nexus_core diagnostics run sys.uptime --approval-id "$ID"
# esperado: execução concluída, aprovação consumida

# Restaura a autonomia original (mantendo o control plane habilitado).
cp /tmp/nexus-autonomy.toml.bak config/nexus.toml
systemctl --user restart nexus-core.service
```

### H.4 Persistência e fail-closed

```bash
sqlite3 data/databases/nexus_approvals.db ".tables"
sqlite3 data/databases/nexus_approvals.db \
  "SELECT status, COUNT(*) FROM approvals GROUP BY status;"

systemctl --user restart nexus-daemon.service
sqlite3 data/databases/nexus_approvals.db \
  "SELECT status, COUNT(*) FROM approvals GROUP BY status;"
# esperado: histórico preservado

systemctl --user stop nexus-daemon.service
$NEXUS_PY -m nexus_core diagnostics run sys.uptime; echo "exit=$?"
# esperado: exit != 0 (fail-closed)

$NEXUS_PY -m nexus_core status --json | jq '.control_plane'
# esperado: status="unavailable"

systemctl --user start nexus-daemon.service
$NEXUS_PY -m nexus_core diagnostics run sys.uptime
# esperado: volta a funcionar
```

- [ ] `status.control_plane.status = "ok"` com o daemon no ar.
- [ ] Ferramenta executa via daemon.
- [ ] Aprovação pendente → approve → execução com `--approval-id`.
- [ ] Histórico sobrevive ao restart do daemon.
- [ ] Daemon parado = execução negada; `status = unavailable`; volta ao normal.
- [ ] Log de recuperação de órfãos observado após interrupção real
  (`execuções órfãs foram marcadas como UNKNOWN`), se aplicável.

**Evidência:** `status --json`, saída dos três comandos de diagnostics com
exit codes, contagem de aprovações antes/depois do restart.

---

## Fase I — Soak de 72 h

```bash
# Uma vez por dia, durante 3 dias:
journalctl --user -u nexus-daemon --since "24 hours ago" | grep -c 'system.heartbeat'
systemctl --user show -p MainPID --value nexus-daemon.service
ps -o rss=,etime= -p "$(systemctl --user show -p MainPID --value nexus-daemon.service)"
systemctl --user is-active nexus-daemon nexus-core nexus-sentinel
journalctl --user -u nexus-core -p warning --since "24 hours ago"
```

- [ ] Heartbeats regulares todos os dias.
- [ ] RSS estável (sem crescimento monotônico).
- [ ] Nenhum reinício inesperado.
- [ ] Sem erro crítico no journal.
- [ ] Logs rotacionando; disco com folga.

**Evidência:** três medições diárias (data, RSS, uptime, warnings).

---

## Rollback

| Situação | Ação |
|---|---|
| Control plane quebrou a execução | `[control_plane] enabled = false` → `systemctl --user restart nexus-core.service` |
| Daemon não sobe | `journalctl --user -u nexus-daemon -n 100`; conferir `nexus-daemon` release, config e permissões do socket |
| Unit falha no boot | `systemd-analyze --user verify`; conferir `Linger=yes` e caminhos `%h/Documentos/nexus` |
| Backup quebrado | `journalctl --user -u nexus-backup.service`; rodar `scripts/backup-baseline.sh` manualmente |
| Perda de dados | parar os três serviços; restaurar snapshot restic em `data/`; validar `integrity_check`; subir na ordem daemon → core → sentinel |
| GPU/driver instável | consultar o diagnóstico do driver; reverter driver; Ollama em CPU como fallback temporário |

---

## Sign-off do T7

| Item | OK | Evidência |
|---|---|---|
| Units ativas/enabled + linger + reboot | ☑ | Fase C, 2026-12-03 |
| Socket `0600` + shutdown gracioso | ☐ | Fase D: SIGTERM direto verificado; falta `systemctl stop` |
| GPU/Ollama + catálogo alinhado | ☐ | |
| Tailnet + firewall + portas fechadas | ☐ | |
| Backup diário + `restic check` | ☐ | |
| Restore drill + RTO/RPO | ☐ | |
| Control plane ok + HITL + persistência | ☐ | |
| Fail-closed do daemon | ☐ | |
| Soak 72 h | ☐ | |
| ADR 0022 + runbook + ROADMAP atualizados | ☐ | |

**Assinatura:** ______________________  **Data:** __________
