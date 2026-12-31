# **NAS Monitor v4.1.0-beta.4 (Universal · Beta)**

> Central desktop moderna, **100% agentless via SSH**, para monitoramento, manutenção, automação e controle total de servidores NAS (OpenMediaVault, Debian, Ubuntu, Proxmox, TrueNAS e Linux em geral).

---

## **✨ Principais Recursos (v4.0.0)**

- 🌍 **100% Universal para qualquer NAS (v4.0.0)**: Detecção automática de plataforma (OpenMediaVault, TrueNAS SCALE, Proxmox VE, Synology DSM, Unraid, Debian, Ubuntu, Alpine, Arch, RHEL e Raspberry Pi/ARM), suporte a usuários não-root com `sudo -n`, fallback OpenRC/SysVinit, **Atalhos Web Dinâmicos** com presets configuráveis e card de Torrent opcional/auto-oculto.
- 🎨 **Contraste WCAG AA nos 4 Temas & Tabela SMART Enxuta (v4.0.0)**: Paleta semântica calibrada para legibilidade total no Tema Claro, Cinza, Escuro e Umbrela; `DisksCard` otimizado para 6 colunas limpas; tooltips/menus/combos estilizados em todos os temas; suporte completo a `i18n` no Onboarding, Toolbar, Bandeja e Sidebar.
- 🔒 **Hardening de Segurança & Estabilidade (v4.0.0)**: SSH TOFU aplicado também no teste de conexão, leitura multiplexada `stdout`/`stderr` sem deadlock nem retry após timeout, `nftables` modular (`/etc/nftables.d/nasmonitor-ipv6.nft`), terminal SSH imune a injeção, escrita atômica `0600` com criptografia de `alert_webhook_url`, `ntfy.sh` ASCII-safe, detecção real de RAID degradado, histórico SQLite v2 por número de série e relatório PDF completo com saúde de kernel/pools/vida útil.

- ⏳ **Estimativa de Vida Útil Restante de HDs e SSDs (v3.2.0)**: Calcula e exibe na tabela e nos detalhes do disco a **idade real** e a **vida útil estimada restante** em **anos, meses, dias e horas** (taxa de desgaste flash para SSD/NVMe e modelo de saúde SMART + idade para HDDs, com sinalização imediata de fim de vida em discos com falha crítica).
- 🚨 **Detecção Proativa de Falhas Silenciosas de HD/SSD (v3.1.0–v3.2.0)**: Monitora o **log interno de erros ATA do SMART** (`ATA Error Count`, `Device Fault`), **preditores silenciosos** (`Reported_Uncorrect` ID 187, `Command_Timeout` ID 188, `Spin_Retry_Count` ID 10, `Calibration_Retry_Count` ID 11, `End-to-End_Error` ID 184, `Reallocated_Event_Count` ID 196, `Multi_Zone_Error_Rate` ID 200, `Load_Cycle_Count` ID 193, `WHEN_FAILED` abaixo do limite, **UDMA CRC** ID 199), **NVMe** (`Critical Warning`, `Available Spare`, `Media Integrity`, desgaste flash), **erros de I/O / ATA / reset de link SATA no `dmesg`** (`IDNF`, `UNC`, `ABRT`, `Device Fault`, `hard resetting link`, `DID_BAD_TARGET`), **falhas de montagem/`fsck` do `/etc/fstab`** e **quedas inesperadas para somente-leitura (`ro`)** — alertando mesmo quando o SMART geral ainda marca `PASSED`.

- 🖥️ **Multi-NAS / Múltiplos Perfis**: Cadastre e alterne com 1 clique na barra lateral entre vários servidores (NAS Principal, Backup, Raspberry Pi, VPS), com **Assistente de Primeiro Uso (Onboarding)** sem IPs fixos.
- 📈 **Histórico Persistente em SQLite & Tendências SMART (estilo Beszel + Scrutiny)**: Gráficos interativos (`1h`, `24h`, `7d`, `30d`) de CPU, temperatura, RAM e consumo elétrico (Watts), além de detecção automática de degradação de setores SMART ao longo dos dias.
- 🎨 **4 Temas Sofisticados (macOS + Umbrela)**:
  - **Escuro (Midnight)** · **Cinza (Space Gray)** · **Claro (Sequoia Light)**
  - **Umbrela (inspirado no umbrelOS)** com fonte **Inter** embutida, ícones arredondados **Phosphor** e cards estilo *App Store*.
- 🌐 **Internacionalização (i18n)**: Interface pronta para público global em **Português (PT-BR)**, **English (EN)** e **Español (ES)**.
- ⚡ **Wake-on-LAN + Automação de Energia**:
  - Ligar pela rede (WoL multi-broadcast) com detecção automática de MAC e diagnóstico/persistência `ethtool` + `wol.service` em 1 clique.
  - **Desligamento / Reinício programado** rodando direto na própria NAS (cron recorrente por dias/horário ou timer único).
  - **Consumo Elétrico (Watts & Custo Mensal)**: leitura direta de sensores reais quando disponíveis ou estimativa dinâmica calibrável com tarifa e moeda configuráveis.
- 💾 **Saúde Profunda, Manutenção de Discos & Storage Pools**:
  - SMART completo com semáforo inteligente (`Verde`, `Laranja` atenção, `Vermelho` crítico), testes *Short* e *Long*.
  - Manutenção segura (`e4defrag`, `fstrim` para SSDs, agendamento de `fsck` no próximo boot) e ajuste de `hdparm` (spindown, APM, Write Cache).
  - Detecção nativa de **RAID (`mdadm`)**, **ZFS (`zpool`)** e **Btrfs**.
- 🧩 **Serviços Systemd, Docker, Logs ao Vivo & Snippets SSH**:
  - Botões **Iniciar / Parar / Reiniciar** e **Visualizador de Logs ao vivo (`journalctl` / `docker logs`)** com busca instantânea.
  - **Terminal SSH nativo** em 1 clique e gerenciador de **Comandos Rápidos (Snippets SSH)**.
- 🛡️ **Rede, IPv6 & Segurança SSH TOFU**:
  - Tráfego ao vivo + totais de download/upload da sessão (Rede e Torrent `qBittorrent`/`Transmission`).
  - Gerenciamento de **IPv6 + firewall `nftables`** direto nas Configurações.
  - **SSH TOFU (Trust On First Use)**: salva a fingerprint do servidor na 1ª conexão e alerta em caso de alteração inesperada, além de criptografia local (`Fernet`) para senhas e tokens e rotação automática de logs (`RotatingFileHandler`).
- 🔔 **Alertas Externos (Telegram, Discord, Webhook / ntfy.sh)**: Receba avisos no celular com proteção anti-spam (cooldown) e botão de teste integrado.
- 📄 **Relatórios PDF Profissionais e Dinâmicos**: Exportação em 1 clique com arquitetura modular que incorpora automaticamente energia, storage pools, alertas e resumo histórico 24h.

---

## **🚀 Execução Rápida**

### **Executável Standalone**
- **Linux**: `./dist/NASMonitor` (ou crie atalho no menu com `bash scripts/install_desktop_linux.sh`)
- **Windows**: `dist\NASMonitor.exe`

> No modo compilado, as configurações (`config.json`), chaves criptografadas (`.secret.key`), `known_hosts`, histórico (`metrics.db`) e `logs/` são salvos em `~/.config/NASMonitor` (Linux/macOS) ou `%APPDATA%\NASMonitor` (Windows), ou ao lado do executável no modo portátil.

### **Desenvolvimento via Python**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

### **Testes Unitários e de Interface**
```bash
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
```

### **Compilar Executável (Linux / Windows)**
```bash
pip install -r requirements.txt pyinstaller
bash scripts/build_linux.sh      # Linux -> dist/NASMonitor
# ou no Windows:
scripts\build_windows.bat        # Windows -> dist\NASMonitor.exe
```

---

## **🤖 CI/CD (GitHub Actions)**
O workflow em [`.github/workflows/build-release.yml`](.github/workflows/build-release.yml) executa toda a suíte de testes automaticamente em cada push/PR e gera binários para **Linux**, **Windows** e **macOS** ao publicar uma tag `v*`.
