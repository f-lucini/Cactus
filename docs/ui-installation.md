# claude-session UI - Installazione e Uso

Guida completa per installare e usare l'interfaccia grafica di claude-session.

## Requisiti

- Python 3.10+
- pip
- Docker (per le sessioni)
- AWS CLI configurato con profili

## Installazione

### 1. Installa il pacchetto con dipendenze UI

```bash
pip install claude-session[ui]
```

### 2. Primo avvio (crea automaticamente lo shortcut)

```bash
claude-session-ui
```

Al primo avvio:
- **WSL**: Crea `claude-session-ui.bat` sul Desktop Windows
- **Linux**: Crea `.desktop` in `~/.local/share/applications/`
- **macOS**: Crea script in `~/Applications/`
- **Windows nativo**: Crea `.bat` o `.lnk` sul Desktop

Dopo il primo avvio, puoi usare lo shortcut senza mai più aprire il terminale.

### 3. (Opzionale) Build della Web UI

La Web UI React è opzionale. Senza build, l'API funziona comunque e puoi usare l'estensione VS Code.

```bash
cd ui/web
npm install
npm run build
```

## Uso

### Avvio tramite shortcut

Doppio click sullo shortcut creato automaticamente. Si apre il browser su `http://127.0.0.1:8420`.

### Avvio da terminale (opzionale)

```bash
# Avvio normale (background + browser)
claude-session-ui

# Solo API senza browser
claude-session-ui --no-browser

# Porta custom
claude-session-ui --port 9000

# Foreground per debug
claude-session-ui --foreground

# Stato del server
claude-session-ui --status

# Stop del server
claude-session-ui --stop
```

### Creare shortcut manualmente

```bash
claude-session-ui --create-shortcut
```

## Funzionalità Web UI

### Dashboard
- Lista sessioni attive e storiche
- Stato credenziali AWS (senza esporre segreti)
- Avvio nuove sessioni

### Gestione Permessi
- Notifiche real-time via WebSocket
- Approvazione/diniego richieste
- Modifica statements prima di approvare
- Opzione "Always allow" per salvataggio persistente

### Report
- Visualizzazione report markdown
- Generazione report in background

### Configurazione
- Modifica profili AWS
- Impostazioni escalation guard
- Policy di default

## Estensione VS Code

### Installazione

1. Apri VS Code
2. `Ctrl+Shift+P` → "Extensions: Install from VSIX..."
3. Seleziona `ui/vscode-extension/claude-session-*.vsix`

Oppure da terminale:
```bash
code --install-extension ui/vscode-extension/claude-session-*.vsix
```

### Build da sorgente

```bash
cd ui/vscode-extension
npm install
npm run package
# Genera claude-session-*.vsix
```

### Uso

L'estensione aggiunge una view nella sidebar con:
- **Sessions**: lista sessioni, avvio/stop
- **Permissions**: richieste pendenti con azioni approve/deny
- **Reports**: generazione e visualizzazione

Comandi disponibili (`Ctrl+Shift+P`):
- `Claude Session: Start Session`
- `Claude Session: Stop Session`
- `Claude Session: Refresh`

## API Endpoints

L'API REST è documentata su `http://127.0.0.1:8420/api/docs` (Swagger UI).

### Principali endpoint

| Metodo | Endpoint | Descrizione |
|--------|----------|-------------|
| GET | `/api/health` | Health check |
| GET | `/api/sessions` | Lista sessioni |
| POST | `/api/sessions` | Avvia sessione |
| GET | `/api/sessions/{id}` | Dettagli sessione |
| DELETE | `/api/sessions/{id}` | Stop sessione |
| GET | `/api/sessions/{id}/permissions` | Richieste pendenti |
| POST | `/api/sessions/{id}/permissions/{req_id}` | Rispondi a richiesta |
| GET | `/api/reports` | Lista report |
| GET | `/api/reports/{id}` | Contenuto report |
| GET | `/api/config` | Configurazione |

### WebSocket

Connessione: `ws://127.0.0.1:8420/api/ws`

Eventi:
- `session_started`, `session_stopped`, `session_error`
- `permission_request`, `permission_responded`
- `credentials_renewed`, `credentials_expiring`

## Troubleshooting

### Server non risponde

```bash
# Verifica stato
claude-session-ui --status

# Controlla log
cat ~/.claude-session/api.log

# Riavvia
claude-session-ui --stop
claude-session-ui
```

### Shortcut non funziona (WSL)

Verifica che il .bat punti alla distro corretta:
```batch
@echo off
wsl.exe -d Ubuntu-24.04 /usr/bin/python3 -m api.launcher --port 8420
```

### Porta già in uso

```bash
# Usa porta diversa
claude-session-ui --port 9000

# Oppure trova cosa usa la porta
lsof -i :8420
```

### Web UI mostra "not built"

L'API funziona ma la UI React non è compilata:
```bash
cd ui/web
npm install
npm run build
```

## Note di Sicurezza

- L'API ascolta solo su `127.0.0.1` (non accessibile dalla rete)
- Le credenziali AWS non sono mai esposte via API
- Le richieste di permesso richiedono azione esplicita dell'utente
- Il backend gira sull'host, non nel container sandbox
