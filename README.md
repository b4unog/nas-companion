# **NAS Companion `v4.1.0-beta.6`**

> **O companheiro desktop sem agente (via SSH) que complementa o sistema da sua NAS** — indo mais fundo em saúde preventiva de discos (SMART e falhas silenciosas), energia e Wake-on-LAN, pastas SMB, Docker, serviços, histórico local em SQLite, relatórios PDF e alertas em tempo real.

Compatível com **OpenMediaVault, TrueNAS SCALE, Proxmox VE, Synology DSM, Unraid, Debian, Ubuntu, Alpine, Arch, RHEL e Raspberry Pi / ARM** — sem precisar instalar nada no servidor.

---

## **💡 Por que usar como complemento ao painel da sua NAS?**

Painéis web de sistemas NAS são ótimos para administração, mas exigem abrir várias abas no navegador e frequentemente **não alertam falhas silenciosas de disco** (como `Device Fault`, explosão de `ATA Error Count` ou erros de I/O no `dmesg` enquanto o SMART geral ainda diz `PASSED`).

O **NAS Companion** funciona como uma **Central Desktop Complementar (*Desktop Companion*)**: reúne múltiplas NAS em um único aplicativo nativo (Linux, Windows e macOS) com diagnóstico profundo de armazenamento, acesso rápido ao dia a dia e prevenção de falhas.

---

## **✨ Principais Recursos**

- 🩺 **Diagnóstico SMART Profundo, Falhas Silenciosas & Vida Útil Restante**
  - Monitora `ATA Error Count`, `Device Fault`, preditores silenciosos (`ID 10, 11, 184, 187, 188, 192, 193, 196, 199, 200`, `WHEN_FAILED`), NVMe (`Critical Warning`, `Available Spare`, `Media Integrity`, desgaste flash), erros de I/O / link SATA no `dmesg`, falhas de montagem/`fsck` no `/etc/fstab` e quedas inesperadas para somente-leitura (`ro`).
  - Estima e exibe a **idade real** e a **vida útil restante** em anos, meses, dias e horas, além de testes SMART *Short*/*Long*, `e4defrag`, `fstrim`, `fsck` no boot e `hdparm`.
- 💾 **RAID (`mdadm`), ZFS (`zpool`) & Btrfs**
  - Detecta múltiplos arrays RAID degradados e discos falhos `(F)`, além de pools ZFS e Btrfs sem acordar discos em standby.
- 🔍 **Descoberta Automática na Rede (Auto-Discovery) & Assistente Inicial**
  - Varre a sub-rede local `/24` procurando servidores SSH/NAS com 1 clique e exibe diagnósticos claros para falhas de conexão (IP não encontrado, DNS, porta recusada, autenticação, chave SSH ou mudança de chave TOFU).
- ⚡ **Menu Global de Energia, Wake-on-LAN & Agendamento**
  - Controles de energia protegidos no canto superior direito (padrão Apple HIG / ISO 9241-110): **Ligar NAS (WoL)**, **Reiniciar**, **Desligar**, diagnóstico `ethtool` + persistência `wol.service` e agendamentos recorrentes ou timer único na própria NAS.
  - Monitoramento de consumo elétrico (Watts e custo mensal configurável por moeda/tarifa).
- 🛠️ **Operação Diária em 1 Clique**
  - **Pastas SMB** direto no gerenciador de arquivos do sistema, **Terminal SSH nativo**, **Comandos Rápidos (Snippets)**, **Serviços Web Dinâmicos** (com 16+ presets configuráveis), controle + logs ao vivo de **Docker** e **systemd/OpenRC**, e indicador automático quando o usuário SSH não possui `sudo`.
- 📈 **Histórico Local SQLite, Relatórios PDF Dinâmicos & Alertas Personalizáveis**
  - Gráficos históricos (`1h`, `24h`, `7d`, `30d`) com tendências SMART indexadas por número de série.
  - Limiares de alerta configuráveis por NAS (CPU, disco, RAM e espaço) com envio via **Telegram**, **Discord** ou **ntfy.sh / Webhook**.
  - Exportação de relatório PDF modular e janela **Sobre** auto-atualizada.
- 🎨 **4 Temas (WCAG AA) & 3 Idiomas**
  - Temas **Escuro (Midnight)**, **Cinza (Space Gray)**, **Claro (Sequoia Light)** e **Umbrela (inspirado no umbrelOS com fonte Inter e ícones Phosphor)**, em **Português (PT-BR)**, **English** e **Español**.
- 🔒 **Privacidade & Segurança Local**
  - **SSH TOFU** (verifica fingerprint do servidor contra MITM), senhas/tokens/webhooks criptografados localmente com **Fernet** e arquivos salvos com permissão `0600`. Zero telemetria externa.

---

## **📦 Instalação**

Baixe a versão pronta para o seu sistema operacional na aba [**Releases**](https://github.com/b4unog/nas-companion/releases):

- **Linux (Debian / Ubuntu / Mint / Pop!_OS):**
  ```bash
  sudo apt install ./nas-companion_4.1.0-beta.6_amd64.deb
  ```
  Ou use o binário portátil `NASCompanion-linux-x86_64.zip` (`chmod +x NASCompanion && ./NASCompanion`).
- **Windows (10 / 11):** execute diretamente `NASCompanion-windows-x86_64.exe`.
- **macOS:** descompacte `NASCompanion-macos.app.zip` e arraste `NASCompanion.app` para *Aplicativos*.

> Configurações (`config.json`), chave de criptografia local (`.secret.key`), `known_hosts`, histórico (`metrics.db`) e `logs/` são gravados localmente em `~/.config/NASCompanion` (Linux), `~/Library/Application Support/NASCompanion` (macOS) ou `%APPDATA%\NASCompanion` (Windows), com migração automática da pasta antiga `NASMonitor` quando existente.

---

## **🧑‍💻 Desenvolvimento & Testes**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

Executar a suíte completa de testes unitários e de interface (offscreen):

```bash
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
```

Compilar localmente:

```bash
pip install -r requirements.txt pyinstaller
bash scripts/build_linux.sh      # Linux binário -> dist/NASCompanion
bash scripts/build_deb.sh        # Linux pacote  -> dist/nas-companion_*.deb
# ou no Windows:
scripts\build_windows.bat        # Windows       -> dist\NASCompanion.exe
```

---

## **📄 Licença**

Distribuído sob a licença [**MIT**](LICENSE).
