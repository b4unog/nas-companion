"""
i18n.py
=======

Universal internationalization (i18n) layer for NAS Monitor supporting
Portuguese (``pt_BR``), English (``en``), and Spanish (``es``).
"""

from __future__ import annotations

import locale
from typing import Any, Dict

DEFAULT_LANGUAGE = "pt_BR"

LANGUAGES: Dict[str, str] = {
    "pt_BR": "Português (Brasil)",
    "en": "English (Global)",
    "es": "Español",
}

_ACTIVE_LANGUAGE: str = DEFAULT_LANGUAGE

_STRINGS: Dict[str, Dict[str, str]] = {
    # Navigation & Sidebar
    "nav.monitoring": {"pt_BR": "MONITORAMENTO", "en": "MONITORING", "es": "MONITOREO"},
    "nav.tools": {"pt_BR": "FERRAMENTAS", "en": "TOOLS", "es": "HERRAMIENTAS"},
    "nav.shortcuts": {"pt_BR": "FERRAMENTAS", "en": "TOOLS", "es": "HERRAMIENTAS"},
    "nav.servers": {"pt_BR": "SERVIDORES", "en": "SERVERS", "es": "SERVIDORES"},
    "nav.overview": {"pt_BR": "Visão Geral", "en": "Overview", "es": "Vista General"},
    "nav.storage": {"pt_BR": "Armazenamento", "en": "Storage", "es": "Almacenamiento"},
    "nav.network": {"pt_BR": "Rede", "en": "Network", "es": "Red"},
    "nav.services": {"pt_BR": "Serviços && Docker", "en": "Services && Docker", "es": "Servicios && Docker"},
    "nav.history": {"pt_BR": "Histórico", "en": "History", "es": "Historial"},
    "nav.net_ipv6": {"pt_BR": "Rede && IPv6", "en": "Network && IPv6", "es": "Red && IPv6"},
    "nav.power_sched": {"pt_BR": "Energia && Agendar", "en": "Power && Schedule", "es": "Energía && Horarios"},
    "nav.alerts_cfg": {"pt_BR": "Alertas && Webhooks", "en": "Alerts && Webhooks", "es": "Alertas && Webhooks"},
    "nav.appearance": {"pt_BR": "Aparência && Idioma", "en": "Appearance && Language", "es": "Apariencia && Idioma"},
    "nav.terminal": {"pt_BR": "Terminal SSH", "en": "SSH Terminal", "es": "Terminal SSH"},
    "nav.snippets": {"pt_BR": "Comandos Rápidos", "en": "Quick Snippets", "es": "Comandos Rápidos"},
    "nav.about": {"pt_BR": "Sobre", "en": "About", "es": "Acerca de"},

    # Page headers
    "page.overview.title": {"pt_BR": "Visão Geral", "en": "Overview", "es": "Vista General"},
    "page.overview.sub": {
        "pt_BR": "Controle da NAS, acessos web e saúde em tempo real de CPU, Memória e Energia.",
        "en": "NAS control panel, web shortcuts, and real-time CPU, Memory, and Power telemetry.",
        "es": "Control del NAS, accesos web y estado en tiempo real de CPU, Memoria y Energía.",
    },
    "page.storage.title": {"pt_BR": "Armazenamento", "en": "Storage", "es": "Almacenamiento"},
    "page.storage.sub": {
        "pt_BR": "Discos físicos, diagnóstico SMART, vida útil estimada, partições, RAID e pools ZFS/Btrfs.",
        "en": "Physical disks, SMART health, estimated lifespan, filesystems, RAID, and ZFS/Btrfs pools.",
        "es": "Discos físicos, diagnóstico SMART, vida útil estimada, particiones, RAID y pools ZFS/Btrfs.",
    },
    "page.network.title": {"pt_BR": "Rede", "en": "Network", "es": "Red"},
    "page.network.sub": {
        "pt_BR": "Tráfego em tempo real, totais de download/upload, interfaces de rede e conectividade.",
        "en": "Live traffic, session download/upload totals, network interfaces, and connectivity.",
        "es": "Tráfico en tiempo real, totales de descarga/subida, interfaces de red y conectividad.",
    },
    "page.services.title": {"pt_BR": "Serviços & Docker", "en": "Services & Docker", "es": "Servicios y Docker"},
    "page.services.sub": {
        "pt_BR": "Controle e logs de serviços do sistema e gerenciamento de containers Docker.",
        "en": "Control and live logs for system services and Docker containers.",
        "es": "Control y logs en vivo de servicios del sistema y contenedores Docker.",
    },
    "page.history.title": {"pt_BR": "Histórico & Tendências", "en": "History & Trends", "es": "Historial y Tendencias"},
    "page.history.sub": {
        "pt_BR": "Gráficos históricos persistentes (SQLite) de CPU, temperatura, RAM, energia e evolução SMART.",
        "en": "Persistent SQLite historical charts for CPU, temperature, RAM, power draw, and SMART trends.",
        "es": "Gráficos históricos persistentes (SQLite) de CPU, temperatura, RAM, energía y evolución SMART.",
    },

    # Toolbar, Tray & Status
    "tb.alerts": {"pt_BR": "Alertas", "en": "Alerts", "es": "Alertas"},
    "tb.refresh": {"pt_BR": "Atualizar", "en": "Refresh", "es": "Actualizar"},
    "tb.pdf": {"pt_BR": "Exportar PDF", "en": "Export PDF", "es": "Exportar PDF"},
    "tb.theme": {"pt_BR": "Tema", "en": "Theme", "es": "Tema"},
    "tb.settings": {"pt_BR": "Configurações", "en": "Settings", "es": "Ajustes"},
    "tb.power": {"pt_BR": "Energia", "en": "Power", "es": "Energía"},
    "tb.terminal": {"pt_BR": "SSH", "en": "SSH", "es": "SSH"},
    "tray.show": {"pt_BR": "Mostrar Painel", "en": "Show Dashboard", "es": "Mostrar Panel"},
    "tray.wol": {"pt_BR": "Ligar NAS (Wake-on-LAN)", "en": "Wake NAS (Wake-on-LAN)", "es": "Encender NAS (WoL)"},
    "tray.open_web": {"pt_BR": "Abrir Painel Web", "en": "Open Web Panel", "es": "Abrir Panel Web"},
    "tray.about": {"pt_BR": "Sobre o NAS Companion", "en": "About NAS Companion", "es": "Acerca de NAS Companion"},
    "tray.quit": {"pt_BR": "Sair", "en": "Quit", "es": "Salir"},
    "status.online": {"pt_BR": "Online", "en": "Online", "es": "En línea"},
    "status.offline": {"pt_BR": "Offline", "en": "Offline", "es": "Desconectado"},
    "status.connected": {"pt_BR": "Conectado e atualizado.", "en": "Connected and updated.", "es": "Conectado y actualizado."},
    "status.disconnected": {"pt_BR": "NAS offline ou inacessível.", "en": "NAS offline or unreachable.", "es": "NAS desconectado o inaccesible."},
    "status.last_update": {"pt_BR": "Última atualização: {time}", "en": "Last update: {time}", "es": "Última actualización: {time}"},

    # Cards & Titles
    "card.control": {"pt_BR": "Painel de Controle da NAS", "en": "NAS Control Panel", "es": "Panel de Control del NAS"},
    "card.web_services": {"pt_BR": "Central de Serviços Web", "en": "Web Services Hub", "es": "Centro de Servicios Web"},
    "card.web_services.empty": {
        "pt_BR": "Nenhum atalho web configurado. Adicione seus painéis (OMV, TrueNAS, Proxmox, Jellyfin, Portainer...) em Configurações → Serviços Web.",
        "en": "No web shortcuts configured. Add your panels (OMV, TrueNAS, Proxmox, Jellyfin, Portainer...) in Settings → Web Services.",
        "es": "No hay accesos web configurados. Agrega tus paneles (OMV, TrueNAS, Proxmox, Jellyfin, Portainer...) en Ajustes → Servicios Web.",
    },
    "card.system": {"pt_BR": "Sistema", "en": "System", "es": "Sistema"},
    "card.cpu": {"pt_BR": "CPU", "en": "CPU", "es": "CPU"},
    "card.ram": {"pt_BR": "Memória", "en": "Memory", "es": "Memoria"},
    "card.power": {"pt_BR": "Energia", "en": "Power", "es": "Energía"},
    "card.network": {"pt_BR": "Rede", "en": "Network", "es": "Red"},
    "card.disks": {"pt_BR": "Discos && SMART", "en": "Disks && SMART", "es": "Discos && SMART"},
    "card.filesystems": {"pt_BR": "Sistemas de Arquivos", "en": "Filesystems", "es": "Sistemas de Archivos"},
    "card.raid": {"pt_BR": "RAID", "en": "RAID", "es": "RAID"},
    "card.docker": {"pt_BR": "Docker Containers", "en": "Docker Containers", "es": "Contenedores Docker"},
    "card.services": {"pt_BR": "Serviços", "en": "Services", "es": "Servicios"},
    "card.torrent": {"pt_BR": "Torrent", "en": "Torrent", "es": "Torrent"},

    # Settings sections
    "cfg.title": {"pt_BR": "Configurações", "en": "Settings", "es": "Ajustes"},
    "cfg.connection": {"pt_BR": "Perfis & SSH", "en": "Profiles & SSH", "es": "Perfiles y SSH"},
    "cfg.network": {"pt_BR": "Rede & IPv6", "en": "Network & IPv6", "es": "Red e IPv6"},
    "cfg.power": {"pt_BR": "Energia & Automação", "en": "Power & Automation", "es": "Energía y Automatización"},
    "cfg.services": {"pt_BR": "Serviços Web", "en": "Web Services", "es": "Servicios Web"},
    "cfg.alerts": {"pt_BR": "Alertas & Webhooks", "en": "Alerts & Webhooks", "es": "Alertas y Webhooks"},
    "cfg.general": {"pt_BR": "Aparência & Idioma", "en": "Appearance & Language", "es": "Apariencia e Idioma"},

    # Actions
    "act.start": {"pt_BR": "Iniciar", "en": "Start", "es": "Iniciar"},
    "act.stop": {"pt_BR": "Parar", "en": "Stop", "es": "Detener"},
    "act.restart": {"pt_BR": "Reiniciar", "en": "Restart", "es": "Reiniciar"},
    "act.logs": {"pt_BR": "Logs", "en": "Logs", "es": "Logs"},
    "act.details": {"pt_BR": "Detalhes", "en": "Details", "es": "Detalles"},
    "act.save": {"pt_BR": "Salvar", "en": "Save", "es": "Guardar"},
    "act.cancel": {"pt_BR": "Cancelar", "en": "Cancel", "es": "Cancelar"},
    "act.close": {"pt_BR": "Fechar", "en": "Close", "es": "Cerrar"},
    "act.run": {"pt_BR": "Executar", "en": "Run", "es": "Ejecutar"},
    "act.wol": {"pt_BR": "Ligar NAS (WoL)", "en": "Wake NAS (WoL)", "es": "Encender NAS (WoL)"},
    "act.wol_already_on": {"pt_BR": "Ligar NAS (já está ligada)", "en": "Wake NAS (already online)", "es": "Encender NAS (ya encendido)"},
    "act.reboot": {"pt_BR": "Reiniciar NAS", "en": "Reboot NAS", "es": "Reiniciar NAS"},
    "act.shutdown": {"pt_BR": "Desligar NAS", "en": "Shutdown NAS", "es": "Apagar NAS"},
    "act.verify_wol": {"pt_BR": "Verificar / Configurar WoL", "en": "Check / Setup WoL", "es": "Verificar / Configurar WoL"},
    "act.schedule_power": {"pt_BR": "Agendar Desligamento...", "en": "Schedule Shutdown...", "es": "Programar Apagado..."},
    "act.configure": {"pt_BR": "Configurar", "en": "Configure", "es": "Configurar"},
    "act.fix_settings": {"pt_BR": "Corrigir Configurações", "en": "Fix Settings", "es": "Corregir Ajustes"},
    "act.configure_nas": {"pt_BR": "Configurar NAS", "en": "Setup NAS", "es": "Configurar NAS"},
    "act.retry": {"pt_BR": "Tentar Novamente", "en": "Try Again", "es": "Reintentar"},
    "act.discover_lan": {"pt_BR": "Procurar na Rede", "en": "Scan Network", "es": "Buscar en Red"},
    "act.test_conn": {"pt_BR": "Testar Conexão", "en": "Test Connection", "es": "Probar Conexión"},
    "act.save_connect": {"pt_BR": "Salvar e Conectar", "en": "Save & Connect", "es": "Guardar y Conectar"},
    "act.later": {"pt_BR": "Configurar Depois", "en": "Configure Later", "es": "Configurar Después"},
    "act.smb_shares": {"pt_BR": "Pastas SMB", "en": "SMB Shares", "es": "Carpetas SMB"},
    "act.open_smb_root": {"pt_BR": "Abrir raiz SMB da NAS", "en": "Open NAS SMB root", "es": "Abrir raíz SMB del NAS"},
    "tb.update_avail": {"pt_BR": "Atualizar ({tag})", "en": "Update ({tag})", "es": "Actualizar ({tag})"},

    # About dialog
    "about.title": {"pt_BR": "Sobre", "en": "About", "es": "Acerca de"},
    "about.tab_overview": {"pt_BR": "Visão Geral && Recursos", "en": "Overview && Features", "es": "Resumen && Funciones"},
    "about.tab_changelog": {"pt_BR": "Novidades", "en": "What's New", "es": "Novedades"},
    "about.tab_system": {"pt_BR": "Sistema && Licença", "en": "System && License", "es": "Sistema && Licencia"},
    "about.check_updates": {"pt_BR": "Verificar Atualizações", "en": "Check for Updates", "es": "Buscar Actualizaciones"},
    "about.open_github": {"pt_BR": "Abrir no GitHub", "en": "Open on GitHub", "es": "Abrir en GitHub"},
    "about.copy_diag": {"pt_BR": "Copiar Diagnóstico", "en": "Copy Diagnostics", "es": "Copiar Diagnóstico"},
    "about.copied": {"pt_BR": "Informações copiadas para a área de transferência.", "en": "Diagnostics copied to clipboard.", "es": "Diagnóstico copiado al portapapeles."},
    "about.up_to_date": {"pt_BR": "Você já está usando a versão mais recente.", "en": "You are already on the latest version.", "es": "Ya estás usando la versión más reciente."},

    # Connection banner & privilege badge
    "banner.missing_prefix": {"pt_BR": "⚙️ Configuração pendente: ", "en": "⚙️ Setup required: ", "es": "⚙️ Configuración pendiente: "},
    "banner.error_prefix": {"pt_BR": "⚠️ Falha de conexão: ", "en": "⚠️ Connection error: ", "es": "⚠️ Error de conexión: "},
    "priv.limited": {
        "pt_BR": "⚠️ Sem sudo (SMART/admin limitados)",
        "en": "⚠️ No sudo (limited SMART/admin)",
        "es": "⚠️ Sin sudo (SMART/admin limitados)",
    },
    "priv.limited_tip": {
        "pt_BR": "O usuário SSH conectado não é root nem possui sudo sem senha. Leituras básicas funcionam, mas SMART, hdparm e ações administrativas podem exigir privilégios.",
        "en": "The connected SSH user is neither root nor passwordless sudo. Basic telemetry works, but SMART, hdparm, and admin actions may require elevated privileges.",
        "es": "El usuario SSH conectado no es root ni tiene sudo sin contraseña. Las métricas básicas funcionan, pero SMART, hdparm y acciones administrativas pueden requerir privilegios.",
    },

    # SSH Error Diagnostics
    "ssh.err.missing_host": {
        "pt_BR": "Endereço IP ou hostname da NAS não informado. Informe o IP em Configurações.",
        "en": "NAS IP address or hostname is missing. Enter it in Settings.",
        "es": "Falta la dirección IP o nombre del NAS. Ingrésalo en Ajustes.",
    },
    "ssh.err.missing_user": {
        "pt_BR": "Usuário SSH não informado. Informe o usuário (ex.: root ou admin) em Configurações.",
        "en": "SSH username is missing. Enter a user (e.g. root or admin) in Settings.",
        "es": "Falta el usuario SSH. Ingresa un usuario (ej.: root o admin) en Ajustes.",
    },
    "ssh.err.missing_creds": {
        "pt_BR": "Falta informar a senha ou chave SSH para conectar em {host}.",
        "en": "Please provide an SSH password or private key to connect to {host}.",
        "es": "Falta ingresar la contraseña o clave SSH para conectar a {host}.",
    },
    "ssh.err.key_not_found": {
        "pt_BR": "Arquivo de chave SSH não encontrado: '{key_path}'. Verifique o caminho nas configurações.",
        "en": "SSH private key file not found: '{key_path}'. Check the path in Settings.",
        "es": "Archivo de clave SSH no encontrado: '{key_path}'. Verifica la ruta en Ajustes.",
    },
    "ssh.err.key_passphrase": {
        "pt_BR": "A chave SSH '{key_path}' exige uma passphrase. Informe-a no campo Senha.",
        "en": "SSH key '{key_path}' requires a passphrase. Enter it in the Password field.",
        "es": "La clave SSH '{key_path}' requiere una passphrase. Ingrésala en el campo Contraseña.",
    },
    "ssh.err.key_invalid": {
        "pt_BR": "Arquivo de chave SSH inválido ou corrompido: '{key_path}'.",
        "en": "Invalid or unsupported SSH private key file: '{key_path}'.",
        "es": "Archivo de clave SSH inválido o dañado: '{key_path}'.",
    },
    "ssh.err.host_key": {
        "pt_BR": "A chave de segurança SSH do servidor {host} mudou! Se você reinstalou a NAS, clique em 'Redefinir Chave (TOFU)' em Configurações → Perfis & SSH.",
        "en": "SSH host key for {host} changed! If you reinstalled the NAS, click 'Reset Host Key (TOFU)' in Settings → Profiles & SSH.",
        "es": "¡La clave SSH del servidor {host} cambió! Si reinstalaste el NAS, usa 'Restablecer clave (TOFU)' en Ajustes → Perfiles y SSH.",
    },
    "ssh.err.auth": {
        "pt_BR": "Usuário ou senha SSH incorretos para '{user}@{host}' (ou acesso root/chave bloqueado na NAS). Verifique as credenciais em Configurações.",
        "en": "Incorrect SSH username or password for '{user}@{host}' (or root/key login disabled on the NAS). Check credentials in Settings.",
        "es": "Usuario o contraseña SSH incorrectos para '{user}@{host}' (o acceso root/clave bloqueado en el NAS). Verifica las credenciales en Ajustes.",
    },
    "ssh.err.dns": {
        "pt_BR": "Não encontrei o endereço '{host}' na rede (nome não resolvido pelo DNS). Verifique se digitou corretamente ou use o IP direto da NAS.",
        "en": "Could not find host '{host}' on the network (DNS lookup failed). Check spelling or use the NAS IP address directly.",
        "es": "No se encontró '{host}' en la red (error de DNS). Verifica el nombre o usa la IP directa del NAS.",
    },
    "ssh.err.refused": {
        "pt_BR": "O dispositivo em {host} respondeu, mas recusou a conexão na porta {port}. Verifique se o serviço SSH está ativado na NAS e se a porta SSH está correta.",
        "en": "Device at {host} refused the connection on port {port}. Ensure the SSH service is enabled on the NAS and the port is correct.",
        "es": "El dispositivo en {host} rechazó la conexión en el puerto {port}. Verifica que el servicio SSH esté activo y el puerto sea correcto.",
    },
    "ssh.err.timeout": {
        "pt_BR": "Não encontrei a NAS no IP {host}:{port} (tempo esgotado). Verifique se a NAS está ligada, se o IP está correto e se você está na mesma rede/VPN.",
        "en": "Could not find the NAS at {host}:{port} (connection timed out). Verify the NAS is powered on, the IP is correct, and you are on the same network/VPN.",
        "es": "No encontré el NAS en {host}:{port} (tiempo agotado). Verifica que el NAS esté encendido, la IP sea correcta y estés en la misma red/VPN.",
    },
    "ssh.err.unreachable": {
        "pt_BR": "Não foi possível alcançar o IP {host} (rede ou host inacessível). Verifique se o IP informado está correto e se sua rede/VPN está ativa.",
        "en": "Cannot reach {host} (network or host unreachable). Verify the IP address and your network/VPN connection.",
        "es": "No es posible alcanzar la IP {host} (red o host inaccesible). Verifica la IP y tu conexión de red/VPN.",
    },
    "ssh.err.banner": {
        "pt_BR": "O servidor SSH em {host}:{port} recusou temporariamente a conexão (limite de tentativas/rate-limit). Aguardando alguns segundos antes de tentar novamente...",
        "en": "SSH server at {host}:{port} temporarily refused the connection (rate-limit). Waiting before retrying...",
        "es": "El servidor SSH en {host}:{port} rechazó temporalmente la conexión (límite de intentos). Esperando para reintentar...",
    },
    "ssh.err.network": {
        "pt_BR": "Não foi possível conectar à NAS em {host}:{port}{detail}. Verifique se a NAS está ligada, se o IP está correto e se o SSH está acessível.",
        "en": "Could not connect to the NAS at {host}:{port}{detail}. Verify the NAS is online, the IP is correct, and SSH is reachable.",
        "es": "No se pudo conectar al NAS en {host}:{port}{detail}. Verifica que esté encendido, la IP sea correcta y SSH sea accesible.",
    },

    # Themes
    "theme.dark": {"pt_BR": "Escuro", "en": "Dark", "es": "Oscuro"},
    "theme.gray": {"pt_BR": "Cinza", "en": "Gray", "es": "Gris"},
    "theme.light": {"pt_BR": "Claro", "en": "Light", "es": "Claro"},
    "theme.umbrella": {"pt_BR": "Umbrela", "en": "Umbrela", "es": "Umbrela"},
}


def detect_system_language() -> str:
    """Detect the best supported language from the host OS locale."""
    try:
        loc = locale.getlocale()[0] or ""
    except Exception:
        loc = ""
    return normalize_language(loc) if loc else DEFAULT_LANGUAGE


def normalize_language(lang: str | None) -> str:
    raw = str(lang or DEFAULT_LANGUAGE).strip()
    if raw in LANGUAGES:
        return raw
    low = raw.lower()
    if low.startswith("en"):
        return "en"
    if low.startswith("es"):
        return "es"
    return DEFAULT_LANGUAGE


def set_language(lang: str | None) -> str:
    global _ACTIVE_LANGUAGE
    _ACTIVE_LANGUAGE = normalize_language(lang)
    return _ACTIVE_LANGUAGE


def get_language() -> str:
    return _ACTIVE_LANGUAGE


def tr(key: str, default: str | None = None, **kwargs: Any) -> str:
    """Translate ``key`` into the active language, falling back to PT-BR or ``default``."""
    entry = _STRINGS.get(key)
    if entry:
        text = entry.get(_ACTIVE_LANGUAGE) or entry.get(DEFAULT_LANGUAGE) or default or key
    else:
        text = default if default is not None else key
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text
