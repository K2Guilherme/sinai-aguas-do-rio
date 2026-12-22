# Guia de Migração, Backup e Rollback — Sinai Connect

Este guia cobre o backup consistente do banco SQLite (sem exportar credenciais), a migração limpa para outro computador Windows e o procedimento de reversão (rollback).

## 1. O que copiar e o que NÃO copiar para outro PC

### Copiar
- Código do projeto (`sinai/`, `tests/`, `iniciar.cmd`, `iniciar.py`, `requirements.txt`, `MAPA.md`, `README.md`, `MIGRACAO.md`)
- Backup portável do SQLite gerado pelo botão **"Backup portável (SQLite)"** na aba **Operação Automática** (ou via `POST /api/operacao/backup`), salvo em `dados/backups/sinai_portavel_AAAA-MM-DD_HHMMSS.sqlite3`
- Pasta de faturas já baixadas (`dados/faturas/`), caso deseje manter o acervo no novo PC

### NÃO copiar (por segurança e compatibilidade)
- `dados/perfil_portal*` (cookies/sessões do Edge — são vinculados ao perfil/máquina local)
- `.venv/` (recriar no PC de destino com Python 3.12)
- Tokens do Superlógica e chave Gemini (são criptografados via Windows DPAPI por usuário/máquina e são removidos automaticamente do backup portável)

## 2. Backup consistente via linha de comando (sem credenciais)

Com o aplicativo aberto ou fechado (usa a API nativa `sqlite3.backup`, segura mesmo em WAL):

```powershell
.\.venv\Scripts\python.exe -c "import sqlite3; from pathlib import Path; dst = Path('dados/backups/sinai_portavel_manual.sqlite3'); dst.parent.mkdir(parents=True, exist_ok=True); s = sqlite3.connect('dados/sinai.sqlite3'); d = sqlite3.connect(dst); s.backup(d); d.execute(\"DELETE FROM configuracoes WHERE chave IN ('superlogica_app_token_enc','superlogica_access_token_enc','gemini_api_key_enc')\"); d.commit(); d.close(); s.close(); print('Backup portavel salvo em:', dst.resolve())"
```

## 3. Instalação e restauração no novo PC (Windows)

1. Instale **Python 3.12** e **Microsoft Edge**.
2. Copie a pasta do projeto (sem `.venv` e sem `dados/perfil_portal*`).
3. Crie o ambiente virtual e instale as dependências:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   .\.venv\Scripts\python.exe -m playwright install msedge
   ```
4. Copie o arquivo `sinai_portavel_*.sqlite3` para `dados/sinai.sqlite3` (com o servidor parado).
5. Inicie pelo `iniciar.cmd` (ou `.\.venv\Scripts\python.exe -m sinai`).
6. **Reautentique as integrações no novo PC:**
   - Na aba **Superlógica**: informe novamente o App Token e Access Token (serão criptografados via DPAPI do novo usuário).
   - Na aba **Captura de faturas**: clique em **Abrir portal** e faça login uma vez na Agência Virtual da Águas do Rio (para 1, 2 ou 3 navegadores, conforme sua preferência).
   - Se usar fallback de IA (opcional): cadastre novamente a chave Gemini nas configurações.
   - Ajuste a **Pasta de destino das faturas** caso o caminho no novo PC seja diferente.

## 4. Segurança local
- A API roda exclusivamente em loopback (`http://127.0.0.1:8765`), com validação de host/origem (`TrustedHostMiddleware` + CSP `default-src 'self'`).
- Nenhum túnel MCP ou porta externa é aberto pelo Sinai Connect.
- O Superlógica é consultado exclusivamente em **modo somente leitura** (`GET`).

## 5. Procedimento de Rollback (reversão da atualização de 18/12/2026)

Antes da implementação da aba **Operação Automática**, um backup completo dos arquivos alterados e do banco SQLite foi gravado em:
`dados/backups/pre_operacao_2026-12-18/`

Para reverter completamente caso necessário (com o Sinai Connect fechado):

```powershell
$bkp = "dados\backups\pre_operacao_2026-12-18"
Copy-Item "$bkp\web.py" "sinai\web.py" -Force
Copy-Item "$bkp\superlogica.py" "sinai\superlogica.py" -Force
Copy-Item "$bkp\index.html" "sinai\static\index.html" -Force
Copy-Item "$bkp\superlogica.html" "sinai\static\superlogica.html" -Force
Copy-Item "$bkp\app.css" "sinai\static\app.css" -Force
Copy-Item "$bkp\app.js" "sinai\static\app.js" -Force
Copy-Item "$bkp\sinai.sqlite3" "dados\sinai.sqlite3" -Force
Remove-Item "sinai\operacao.py","sinai\static\operacao.html","sinai\static\operacao.js" -ErrorAction SilentlyContinue
```
