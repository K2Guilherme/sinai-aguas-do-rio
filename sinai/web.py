import hashlib
import json
import os
import queue
import re
import shutil
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from uuid import uuid4

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr
from starlette.middleware.trustedhost import TrustedHostMiddleware

from sinai.arquivo import (
    extrair_metadados_arquivo,
    pdf_ja_salvo_no_periodo,
    resetar_pasta_para_mes,
    salvar_pdf,
    salvar_txt_em_dia,
)
from sinai.captura import CapturaPendente, SemFaturas, capturar_fatura, disponivel
from sinai.faturas import (
    MAX_BYTES,
    expandir_meses_adiante,
    formatar_janela_referencias,
    formatar_mes_br,
    formatar_resumo_fatura,
    normalizar_matricula,
    proximo_mes,
    referencias_permitidas,
)
from sinai.ia_fallback import MODELO_GEMINI, validar_chave_gemini
from sinai.operacao import (
    ROTULOS_ESTADO,
    carregar_config_operacao,
    controlador_operacao,
    criar_planejamento,
    garantir_tabelas_operacao,
    gerar_relatorios_rodada,
    listar_historico_rodadas,
    listar_memoria_operacional,
    obter_rodada,
    registrar_evento,
    salvar_config_operacao,
)
from sinai.seguranca import desproteger_texto, dpapi_disponivel, proteger_texto
from sinai.sessao_portal import (
    MAX_NAVEGADORES_PARALELOS,
    formatar_faturas_abertas_aviso,
    pool_portal,
    sessao_portal,
)
from sinai.sincronizacao import coletar_matriculas_lote, coletar_pendentes_sem_anexo
from sinai.superlogica import (
    FalhaSuperlogica,
    Superlogica,
    cliente_do_ambiente,
    despesa_agua_ja_anexada,
    normalizar_nome,
    proxima_referencia_agua,
)


RAIZ = Path(__file__).resolve().parent
DADOS = Path(os.getenv('SINAI_DADOS', RAIZ.parent / 'dados'))
PASTA_FATURAS = DADOS / 'faturas'
TRAVA = Lock()
busca_atual: dict | None = None
sincronizacao_atual: dict | None = None
sincronizacao_auto_executada: bool = False
pendentes_anexo_atual: dict | None = None

app = FastAPI(title='Sinai Connect', docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost'])
app.mount('/static', StaticFiles(directory=RAIZ / 'static'), name='static')


@app.middleware('http')
async def proteger_dados_locais(request: Request, call_next):
    origem = request.headers.get('origin')
    if request.method in {'POST', 'DELETE', 'PUT'} and origem is not None:
        if origem != f"http://{request.headers.get('host')}":
            return JSONResponse({'detail': 'Abra o Sinai Connect diretamente neste navegador.'}, 403)
    resposta = await call_next(request)
    resposta.headers['Cache-Control'] = 'no-store'
    resposta.headers['X-Content-Type-Options'] = 'nosniff'
    resposta.headers['Content-Security-Policy'] = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    return resposta


class Vinculo(BaseModel):
    condominio: str = Field(min_length=1, max_length=120)
    matricula: str = Field(min_length=3, max_length=23)
    id_condominio: str | None = Field(default=None, max_length=40)


class Busca(BaseModel):
    matriculas: list[str] = Field(min_length=1, max_length=500)
    navegadores: int = Field(default=1, ge=1, le=MAX_NAVEGADORES_PARALELOS)


class AcaoPortal(BaseModel):
    navegadores: int = Field(default=1, ge=1, le=MAX_NAVEGADORES_PARALELOS)


class PlanejamentoOperacao(BaseModel):
    mes: str | None = Field(default=None, pattern=r'^20\d{2}-(0[1-9]|1[0-2])$')
    modo: str = Field(default='planejamento', pattern=r'^(planejamento|piloto|automatico)$')
    matriculas: list[str] | None = Field(default=None, max_length=500)
    limite_lote: int | None = Field(default=None, ge=1, le=100)
    navegadores: int | None = Field(default=None, ge=1, le=MAX_NAVEGADORES_PARALELOS)


class InicioOperacao(BaseModel):
    rodada_id: str | None = Field(default=None, max_length=64)
    modo: str = Field(default='piloto', pattern=r'^(piloto|automatico)$')
    mes: str | None = Field(default=None, pattern=r'^20\d{2}-(0[1-9]|1[0-2])$')
    matriculas: list[str] | None = Field(default=None, max_length=500)
    limite_lote: int | None = Field(default=None, ge=1, le=100)
    navegadores: int | None = Field(default=None, ge=1, le=MAX_NAVEGADORES_PARALELOS)


class ConfigOperacao(BaseModel):
    agendamento_ativo: bool | None = None
    horarios: list[str] | None = Field(default=None, max_length=6)
    lote_inicial: int | None = Field(default=None, ge=1, le=50)
    lote_max: int | None = Field(default=None, ge=1, le=100)
    navegadores: int | None = Field(default=None, ge=1, le=MAX_NAVEGADORES_PARALELOS)
    max_tentativas: int | None = Field(default=None, ge=1, le=5)
    espera_base_seg: float | None = Field(default=None, ge=0.2, le=30.0)
    piloto_max_matriculas: int | None = Field(default=None, ge=1, le=3)
    piloto_aprovado: bool | None = None


class PeriodoSincronizacao(BaseModel):
    condominio: int = Field(ge=0)
    inicio: date
    fim: date


class CredenciaisSuperlogica(BaseModel):
    app_token: SecretStr
    access_token: SecretStr


class PastaDestino(BaseModel):
    pasta: str = Field(default='', max_length=500)


class FiltroSemAnexo(BaseModel):
    mes: str = Field(pattern=r'^(?:19|20)[0-9]{2}-(?:0[1-9]|1[0-2])$')


class ResetCiclo(BaseModel):
    mes: str = Field(pattern=r'^(?:19|20)[0-9]{2}-(?:0[1-9]|1[0-2])$')


class ConfiguracaoIA(BaseModel):
    api_key: SecretStr


_CHAVE_APP_TOKEN = 'superlogica_app_token_enc'
_CHAVE_ACCESS_TOKEN = 'superlogica_access_token_enc'
_CHAVE_GEMINI_API = 'gemini_api_key_enc'


def conectar() -> sqlite3.Connection:
    DADOS.mkdir(parents=True, exist_ok=True)
    banco = sqlite3.connect(DADOS / 'sinai.sqlite3')
    banco.row_factory = sqlite3.Row
    banco.execute('PRAGMA journal_mode=WAL')
    banco.execute('PRAGMA busy_timeout=5000')
    banco.execute('''CREATE TABLE IF NOT EXISTS matriculas (
        matricula TEXT PRIMARY KEY,
        condominio TEXT NOT NULL
    )''')
    banco.execute('''CREATE TABLE IF NOT EXISTS ultima_captura (
        matricula TEXT PRIMARY KEY,
        estado TEXT NOT NULL,
        mensagem TEXT NOT NULL,
        instante TEXT NOT NULL,
        competencia TEXT,
        vencimento TEXT,
        arquivo TEXT,
        faturas_vencidas TEXT
    )''')
    colunas_ultima = {
        linha['name'] for linha in banco.execute('PRAGMA table_info(ultima_captura)').fetchall()
    }
    for coluna in ('competencia', 'vencimento', 'arquivo', 'faturas_vencidas'):
        if coluna not in colunas_ultima:
            banco.execute(f'ALTER TABLE ultima_captura ADD COLUMN {coluna} TEXT')
    banco.execute('''CREATE TABLE IF NOT EXISTS vinculos_superlogica (
        matricula TEXT PRIMARY KEY,
        id_condominio TEXT NOT NULL
    )''')
    banco.execute('''CREATE TABLE IF NOT EXISTS configuracoes (
        chave TEXT PRIMARY KEY,
        valor TEXT NOT NULL
    )''')
    banco.execute('''CREATE TABLE IF NOT EXISTS condominios (
        id_condominio TEXT PRIMARY KEY,
        nome TEXT NOT NULL,
        cnpj TEXT NOT NULL DEFAULT '',
        atualizado_em TEXT NOT NULL
    )''')
    banco.execute('''CREATE TABLE IF NOT EXISTS historico_faturas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        matricula TEXT NOT NULL,
        condominio TEXT NOT NULL,
        tipo TEXT NOT NULL,
        competencia TEXT,
        vencimento TEXT,
        arquivo TEXT NOT NULL,
        sha256 TEXT,
        baixado_em TEXT NOT NULL
    )''')
    banco.execute(
        'CREATE INDEX IF NOT EXISTS idx_historico_matricula ON historico_faturas (matricula, baixado_em DESC)'
    )
    garantir_tabelas_operacao(banco)
    return banco


def salvar_tokens_superlogica(app_token: str, access_token: str) -> bool:
    if not dpapi_disponivel():
        return False
    try:
        app_enc = proteger_texto(app_token)
        access_enc = proteger_texto(access_token)
    except (OSError, RuntimeError, ValueError):
        return False
    with closing(conectar()) as banco, banco:
        for chave, valor in ((_CHAVE_APP_TOKEN, app_enc), (_CHAVE_ACCESS_TOKEN, access_enc)):
            banco.execute(
                '''INSERT INTO configuracoes (chave, valor) VALUES (?, ?)
                ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor''',
                (chave, valor),
            )
    return True


def _ler_tokens_superlogica() -> tuple[str, str] | None:
    try:
        with closing(conectar()) as banco:
            linhas = banco.execute(
                'SELECT chave, valor FROM configuracoes WHERE chave IN (?, ?)',
                (_CHAVE_APP_TOKEN, _CHAVE_ACCESS_TOKEN),
            ).fetchall()
    except sqlite3.Error:
        return None
    mapa = {linha['chave']: linha['valor'] for linha in linhas}
    app_enc = mapa.get(_CHAVE_APP_TOKEN)
    access_enc = mapa.get(_CHAVE_ACCESS_TOKEN)
    if not app_enc or not access_enc:
        return None
    app_token = desproteger_texto(app_enc)
    access_token = desproteger_texto(access_enc)
    if not app_token or not access_token:
        return None
    if any(not re.fullmatch(r'[!-~]{1,512}', token) for token in (app_token, access_token)):
        return None
    return app_token, access_token


def carregar_superlogica_salva() -> Superlogica | None:
    tokens = _ler_tokens_superlogica()
    if not tokens:
        return None
    return Superlogica(*tokens)


def tokens_superlogica_persistidos() -> bool:
    return _ler_tokens_superlogica() is not None


def limpar_tokens_superlogica() -> None:
    with closing(conectar()) as banco, banco:
        banco.execute(
            'DELETE FROM configuracoes WHERE chave IN (?, ?)',
            (_CHAVE_APP_TOKEN, _CHAVE_ACCESS_TOKEN),
        )


def salvar_cache_condominios(condominios: list[dict]) -> None:
    instante = datetime.now(UTC).isoformat(timespec='seconds')
    with closing(conectar()) as banco, banco:
        for item in condominios:
            id_cond = str(item.get('id') or '').strip()
            nome = str(item.get('nome') or '').strip()
            if not id_cond or not nome:
                continue
            cnpj = str(item.get('cnpj') or '').strip()
            banco.execute(
                '''INSERT INTO condominios (id_condominio, nome, cnpj, atualizado_em)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (id_condominio) DO UPDATE SET
                    nome = excluded.nome,
                    cnpj = excluded.cnpj,
                    atualizado_em = excluded.atualizado_em''',
                (id_cond, nome, cnpj, instante),
            )


superlogica_atual = cliente_do_ambiente() or carregar_superlogica_salva()


def salvar_chave_gemini(chave: str) -> bool:
    if not dpapi_disponivel():
        return False
    try:
        chave_enc = proteger_texto(chave)
    except (OSError, RuntimeError, ValueError):
        return False
    with closing(conectar()) as banco, banco:
        banco.execute(
            '''INSERT INTO configuracoes (chave, valor) VALUES (?, ?)
            ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor''',
            (_CHAVE_GEMINI_API, chave_enc),
        )
    return True


def carregar_chave_gemini() -> str | None:
    try:
        with closing(conectar()) as banco:
            linha = banco.execute(
                'SELECT valor FROM configuracoes WHERE chave = ?',
                (_CHAVE_GEMINI_API,),
            ).fetchone()
    except sqlite3.Error:
        return None
    if not linha:
        return None
    decifrada = desproteger_texto(linha['valor'])
    if not decifrada or not re.fullmatch(r'[!-~]{10,256}', decifrada):
        return None
    return decifrada


def limpar_chave_gemini() -> None:
    with closing(conectar()) as banco, banco:
        banco.execute('DELETE FROM configuracoes WHERE chave = ?', (_CHAVE_GEMINI_API,))


def estado_ia() -> dict:
    persistida = carregar_chave_gemini()
    chave_env = os.getenv('GEMINI_API_KEY', '').strip()
    ativa = gemini_chave_atual or chave_env or persistida
    return {
        'configurado': bool(ativa),
        'modelo': MODELO_GEMINI,
        'persistido': persistida is not None,
    }


gemini_chave_atual: str | None = os.getenv('GEMINI_API_KEY') or carregar_chave_gemini()
sessao_portal.obter_chave_ia = (
    lambda: gemini_chave_atual or os.getenv('GEMINI_API_KEY') or carregar_chave_gemini()
)


def pasta_destino_atual() -> Path:
    with closing(conectar()) as banco:
        linha = banco.execute(
            "SELECT valor FROM configuracoes WHERE chave = 'pasta_faturas'"
        ).fetchone()
    if linha and linha['valor'].strip():
        return Path(linha['valor'].strip()).expanduser().resolve()
    return PASTA_FATURAS.resolve()


def estado_pasta_destino() -> dict:
    atual = pasta_destino_atual()
    padrao = PASTA_FATURAS.resolve()
    return {
        'pasta': str(atual),
        'padrao': str(padrao),
        'personalizada': atual != padrao,
    }


def definir_pasta_destino(caminho_str: str) -> dict:
    texto = caminho_str.strip()
    if not texto:
        with closing(conectar()) as banco, banco:
            banco.execute("DELETE FROM configuracoes WHERE chave = 'pasta_faturas'")
        return estado_pasta_destino()

    caminho = Path(texto).expanduser()
    if not caminho.is_absolute():
        raise HTTPException(422, 'Informe o caminho completo da pasta de destino.')
    if caminho.is_file():
        raise HTTPException(422, 'O caminho informado aponta para um arquivo, não para uma pasta.')
    try:
        caminho.mkdir(parents=True, exist_ok=True)
        resolvido = caminho.resolve()
    except OSError as erro:
        raise HTTPException(422, 'Não foi possível criar ou acessar a pasta informada.') from erro

    with closing(conectar()) as banco, banco:
        banco.execute(
            '''INSERT INTO configuracoes (chave, valor) VALUES ('pasta_faturas', ?)
            ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor''',
            (str(resolvido),),
        )
    return estado_pasta_destino()


def escolher_pasta_windows(inicial: Path) -> str | None:
    powershell = shutil.which('powershell.exe') if os.name == 'nt' else None
    if not powershell:
        raise HTTPException(503, 'O seletor de pastas está disponível apenas no Windows.')

    script = (
        'Add-Type -AssemblyName System.Windows.Forms; '
        '[System.Windows.Forms.Application]::EnableVisualStyles(); '
        '$dialog = New-Object System.Windows.Forms.FolderBrowserDialog; '
        "$dialog.Description = 'Escolha a pasta onde as faturas serão salvas'; "
        '$dialog.ShowNewFolderButton = $true; '
        'if ($env:SINAI_PASTA_INICIAL -and (Test-Path -LiteralPath $env:SINAI_PASTA_INICIAL -PathType Container)) { '
        '$dialog.SelectedPath = $env:SINAI_PASTA_INICIAL '
        '}; '
        '$owner = New-Object System.Windows.Forms.Form; '
        '$owner.TopMost = $true; '
        'if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { '
        '[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; '
        'Write-Output $dialog.SelectedPath '
        '}; '
        '$owner.Dispose()'
    )
    try:
        resultado = subprocess.run(
            [powershell, '-STA', '-NoProfile', '-NonInteractive', '-Command', script],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            env={**os.environ, 'SINAI_PASTA_INICIAL': str(inicial)},
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except (OSError, subprocess.SubprocessError) as erro:
        raise HTTPException(503, 'Não foi possível abrir o seletor de pastas do Windows.') from erro
    if resultado.returncode != 0:
        raise HTTPException(503, 'Não foi possível abrir o seletor de pastas do Windows.')
    escolhida = resultado.stdout.strip()
    return escolhida or None


@app.get('/')
def pagina():
    return FileResponse(RAIZ / 'static' / 'index.html')


@app.get('/superlogica')
def pagina_superlogica():
    return FileResponse(RAIZ / 'static' / 'superlogica.html')


@app.get('/operacao')
def pagina_operacao():
    return FileResponse(RAIZ / 'static' / 'operacao.html')


@app.get('/favicon.ico')
def favicon():
    return FileResponse(RAIZ / 'static' / 'favicon.svg', media_type='image/svg+xml')


@app.exception_handler(FalhaSuperlogica)
async def falha_superlogica(_request: Request, erro: FalhaSuperlogica):
    return JSONResponse({'detail': str(erro)}, status_code=erro.status, headers={'Cache-Control': 'no-store'})


def superlogica_conectada() -> Superlogica:
    if not superlogica_atual:
        raise HTTPException(503, 'Conecte a conta do Superlógica antes de consultar.')
    return superlogica_atual


def juntar_vinculos(condominios: list[dict]) -> list[dict]:
    with closing(conectar()) as banco:
        vinculos = banco.execute('''SELECT m.matricula, m.condominio, s.id_condominio
            FROM matriculas m LEFT JOIN vinculos_superlogica s ON s.matricula = m.matricula''').fetchall()
    por_id: dict[str, list[str]] = {}
    locais: dict[str, list[str]] = {}
    for vinculo in vinculos:
        if vinculo['id_condominio']:
            por_id.setdefault(vinculo['id_condominio'], []).append(vinculo['matricula'])
        else:
            locais.setdefault(normalizar_nome(vinculo['condominio']), []).append(vinculo['matricula'])
    contagens: dict[str, int] = {}
    for condominio in condominios:
        nome = normalizar_nome(condominio['nome'])
        contagens[nome] = contagens.get(nome, 0) + 1
    resultado = []
    for condominio in condominios:
        nome = normalizar_nome(condominio['nome'])
        matriculas = set(por_id.get(condominio['id'], ()))
        if contagens[nome] == 1:
            matriculas.update(locais.get(nome, ()))
        resultado.append({**condominio, 'matriculas_locais': sorted(matriculas)})
    return resultado


@app.get('/api/superlogica/status')
def status_superlogica():
    return {
        'configurado': superlogica_atual is not None,
        'persistido': tokens_superlogica_persistidos(),
    }


@app.post('/api/superlogica/conectar')
def conectar_superlogica(credenciais: CredenciaisSuperlogica):
    global superlogica_atual, sincronizacao_auto_executada
    tokens = (credenciais.app_token.get_secret_value().strip(), credenciais.access_token.get_secret_value().strip())
    if any(not re.fullmatch(r'[!-~]{1,512}', token) for token in tokens):
        raise HTTPException(422, 'Informe os dois tokens exatamente como foram gerados no Superlógica.')
    cliente = Superlogica(*tokens)
    condominios = cliente.condominios()
    superlogica_atual = cliente
    sincronizacao_auto_executada = False
    salvar_tokens_superlogica(*tokens)
    salvar_cache_condominios(condominios)
    return juntar_vinculos(condominios)


@app.post('/api/superlogica/desconectar')
def desconectar_superlogica():
    global superlogica_atual, sincronizacao_auto_executada
    superlogica_atual = None
    sincronizacao_auto_executada = False
    limpar_tokens_superlogica()
    return {'configurado': False, 'persistido': False}


@app.get('/api/superlogica/condominios')
def condominios_superlogica():
    condominios = superlogica_conectada().condominios()
    salvar_cache_condominios(condominios)
    return juntar_vinculos(condominios)


@app.get('/api/superlogica/despesas')
def despesas_superlogica(condominio: int, inicio: date, fim: date, pagina: int = Query(1, ge=1)):
    if condominio <= 0 or fim < inicio:
        raise HTTPException(422, 'Selecione um condomínio e confira o período informado.')
    return superlogica_conectada().despesas(condominio, inicio, fim, pagina)


def gravar_matriculas_importadas(matriculas_api: dict[str, dict[str, str]]) -> dict:
    matriculas_inseridas = []
    detalhes_inseridas = []
    existentes = 0
    conflitos = []
    with closing(conectar()) as banco, banco:
        banco.execute('BEGIN IMMEDIATE')
        for matricula, candidatos in sorted(matriculas_api.items()):
            if len(candidatos) != 1:
                conflitos.append({'matricula': matricula, 'condominio': ', '.join(candidatos.values()),
                                  'mensagem': 'Matrícula encontrada em mais de um condomínio no Superlógica.'})
                continue
            codigo, nome = next(iter(candidatos.items()))
            local = banco.execute('''SELECT m.condominio, s.id_condominio FROM matriculas m
                LEFT JOIN vinculos_superlogica s ON s.matricula = m.matricula WHERE m.matricula = ?''', (matricula,)).fetchone()
            if local:
                if local['id_condominio'] == codigo or (
                    local['id_condominio'] is None and normalizar_nome(local['condominio']) == normalizar_nome(nome)
                ):
                    if local['condominio'] != nome:
                        banco.execute('UPDATE matriculas SET condominio = ? WHERE matricula = ?', (nome, matricula))
                    if local['id_condominio'] is None:
                        banco.execute(
                            'INSERT OR REPLACE INTO vinculos_superlogica (matricula, id_condominio) VALUES (?, ?)',
                            (matricula, codigo),
                        )
                    existentes += 1
                else:
                    conflitos.append({'matricula': matricula, 'condominio': nome,
                                      'mensagem': f'Já cadastrada localmente para {local["condominio"]}.'})
                continue
            banco.execute('INSERT INTO matriculas VALUES (?, ?)', (matricula, nome))
            banco.execute('INSERT INTO vinculos_superlogica VALUES (?, ?)', (matricula, codigo))
            matriculas_inseridas.append(matricula)
            detalhes_inseridas.append({'matricula': matricula, 'condominio': nome, 'id_condominio': codigo})
    return {
        'inseridas': len(matriculas_inseridas),
        'matriculas_inseridas': matriculas_inseridas,
        'detalhes_inseridas': detalhes_inseridas,
        'existentes': existentes,
        'conflitos': conflitos,
    }


def executar_sincronizacao(trabalho: dict, cliente: Superlogica, condominios: list[dict], periodo: PeriodoSincronizacao):
    def progresso(condominio_nome: str, indice: int, total: int, pagina: int):
        with TRAVA:
            trabalho.update(condominio=condominio_nome, indice=indice, total=total, pagina=pagina)

    def foi_cancelada() -> bool:
        with TRAVA:
            return bool(trabalho.get('cancelado'))

    try:
        matriculas_api, falhas, diagnostico_agua = coletar_matriculas_lote(
            cliente, condominios, periodo.inicio, periodo.fim, progresso, cancelado=foi_cancelada,
        )
        if foi_cancelada():
            with TRAVA:
                trabalho['cancelada'] = True
            return
        resultado = gravar_matriculas_importadas(matriculas_api)
        ids_com_matricula = {codigo for candidatos in matriculas_api.values() for codigo in candidatos}
        sem_matricula = [c['nome'] for c in condominios if c['id'] not in ids_com_matricula]
        with TRAVA:
            trabalho.update(
                resultado=resultado,
                falhas=falhas,
                diagnostico_agua=diagnostico_agua,
                sem_matricula=len(sem_matricula),
                sem_matricula_lista=sem_matricula[:50],
            )
    except (FalhaSuperlogica, sqlite3.Error) as erro:
        with TRAVA:
            trabalho['erro'] = str(erro) if isinstance(erro, FalhaSuperlogica) else 'Não foi possível atualizar o cadastro local.'
    finally:
        with TRAVA:
            trabalho['ativo'] = False


@app.post('/api/matriculas/sincronizar', status_code=202)
def iniciar_sincronizacao(periodo: PeriodoSincronizacao, tarefas: BackgroundTasks):
    global sincronizacao_atual
    if periodo.fim < periodo.inicio:
        raise HTTPException(422, 'A data final deve ser posterior ou igual à inicial.')
    cliente = superlogica_conectada()
    todos = cliente.condominios()
    if periodo.condominio == 0:
        condominios = todos
        if not condominios:
            raise HTTPException(404, 'Nenhum condomínio disponível no Superlógica.')
    else:
        condominio = next((item for item in todos if item['id'] == str(periodo.condominio)), None)
        if condominio is None:
            raise HTTPException(404, 'O condomínio selecionado não está disponível no Superlógica.')
        condominios = [condominio]
    with TRAVA:
        if sincronizacao_atual and sincronizacao_atual['ativo']:
            raise HTTPException(409, 'Já existe uma sincronização em andamento.')
        trabalho = {
            'ativo': True,
            'cancelado': False,
            'pagina': None,
            'indice': 1,
            'total': len(condominios),
            'condominio': condominios[0]['nome'],
        }
        sincronizacao_atual = trabalho
        tarefas.add_task(executar_sincronizacao, trabalho, cliente, condominios, periodo)
    return {'ativo': True}


@app.post('/api/matriculas/sincronizar/cancelar')
def cancelar_sincronizacao():
    with TRAVA:
        if not sincronizacao_atual or not sincronizacao_atual['ativo']:
            raise HTTPException(409, 'Não há nenhuma sincronização em andamento para cancelar.')
        sincronizacao_atual['cancelado'] = True
        return {'cancelando': True}


@app.post('/api/matriculas/sincronizar-auto')
def iniciar_sincronizacao_automatica(tarefas: BackgroundTasks):
    global sincronizacao_atual, sincronizacao_auto_executada
    cliente = superlogica_atual
    if cliente is None:
        return {'iniciada': False, 'ativo': False, 'motivo': 'desconectado'}
    with TRAVA:
        if sincronizacao_atual and sincronizacao_atual['ativo']:
            return {'iniciada': False, 'ativo': True, 'motivo': 'em_andamento'}
        if sincronizacao_auto_executada:
            return {'iniciada': False, 'ativo': False, 'motivo': 'ja_executada'}
    todos = cliente.condominios()
    salvar_cache_condominios(todos)
    if not todos:
        with TRAVA:
            sincronizacao_auto_executada = True
        return {'iniciada': False, 'ativo': False, 'motivo': 'sem_condominios'}
    hoje = date.today()
    periodo = PeriodoSincronizacao(
        condominio=0,
        inicio=hoje - timedelta(days=89),
        fim=hoje + timedelta(days=30),
    )
    with TRAVA:
        if sincronizacao_atual and sincronizacao_atual['ativo']:
            return {'iniciada': False, 'ativo': True, 'motivo': 'em_andamento'}
        sincronizacao_auto_executada = True
        trabalho = {
            'ativo': True,
            'automatica': True,
            'cancelado': False,
            'pagina': None,
            'indice': 1,
            'total': len(todos),
            'condominio': todos[0]['nome'],
        }
        sincronizacao_atual = trabalho
        tarefas.add_task(executar_sincronizacao, trabalho, cliente, todos, periodo)
    return {'iniciada': True, 'ativo': True, 'total': len(todos)}


@app.get('/api/matriculas/sincronizacao')
def estado_sincronizacao():
    with TRAVA:
        return dict(sincronizacao_atual) if sincronizacao_atual else None


def executar_filtro_sem_anexo(trabalho: dict, cliente: Superlogica, condominios: list[dict], mes: str):
    """Consulta despesas de água sem anexo e identifica matrículas locais a selecionar."""
    def progresso(condominio_nome: str, indice: int, total: int, pagina: int):
        with TRAVA:
            trabalho.update(condominio=condominio_nome, indice=indice, total=total, pagina=pagina)

    try:
        coleta = coletar_pendentes_sem_anexo(cliente, condominios, mes, progresso)
        matriculas_encontradas = coleta['matriculas_encontradas']
        if matriculas_encontradas:
            gravar_matriculas_importadas(matriculas_encontradas)

        with closing(conectar()) as banco:
            linhas = banco.execute('SELECT matricula, id_condominio FROM vinculos_superlogica').fetchall()
        vinculos_por_condominio: dict[str, list[str]] = {}
        for linha in linhas:
            vinculos_por_condominio.setdefault(linha['id_condominio'], []).append(linha['matricula'])
        for lista in vinculos_por_condominio.values():
            lista.sort()

        itens = coleta['itens']
        selecionar: set[str] = set()
        for item in itens:
            mats = item['matriculas'] or vinculos_por_condominio.get(str(item['id_condominio']), [])
            selecionar.update(mats)

        with TRAVA:
            trabalho.update(
                matriculas_selecionar=sorted(selecionar),
                total_despesas_sem_anexo=len(itens),
                campo_anexo_detectado=coleta['campo_anexo_detectado'],
                falhas=coleta['falhas'],
                itens=itens[:100],
            )
    except (FalhaSuperlogica, sqlite3.Error) as erro:
        with TRAVA:
            trabalho['erro'] = (
                str(erro)
                if isinstance(erro, FalhaSuperlogica)
                else 'Não foi possível consultar as despesas no Superlógica.'
            )
    finally:
        with TRAVA:
            trabalho['ativo'] = False


@app.post('/api/superlogica/sem-anexo', status_code=202)
def iniciar_filtro_sem_anexo(filtro: FiltroSemAnexo, tarefas: BackgroundTasks):
    global pendentes_anexo_atual
    cliente = superlogica_conectada()
    condominios = cliente.condominios()
    if not condominios:
        raise HTTPException(404, 'Nenhum condomínio disponível no Superlógica.')
    with TRAVA:
        if pendentes_anexo_atual and pendentes_anexo_atual['ativo']:
            raise HTTPException(409, 'Já existe uma consulta de despesas sem anexo em andamento.')
        trabalho = {
            'ativo': True,
            'pagina': None,
            'indice': 1,
            'total': len(condominios),
            'condominio': condominios[0]['nome'],
            'mes': filtro.mes,
        }
        pendentes_anexo_atual = trabalho
        tarefas.add_task(executar_filtro_sem_anexo, trabalho, cliente, condominios, filtro.mes)
    return {'ativo': True}


@app.get('/api/superlogica/sem-anexo')
def estado_filtro_sem_anexo():
    with TRAVA:
        return dict(pendentes_anexo_atual) if pendentes_anexo_atual else None


@app.get('/api/matriculas')
def matriculas():
    with closing(conectar()) as banco:
        linhas = banco.execute('''SELECT m.matricula, m.condominio, u.estado, u.mensagem, u.instante,
            u.competencia, u.vencimento, u.arquivo, u.faturas_vencidas,
            s.id_condominio, c.cnpj,
            CASE WHEN s.id_condominio IS NULL THEN 'local' ELSE 'superlogica' END AS origem
            FROM matriculas m LEFT JOIN ultima_captura u ON u.matricula = m.matricula
            LEFT JOIN vinculos_superlogica s ON s.matricula = m.matricula
            LEFT JOIN condominios c ON c.id_condominio = s.id_condominio
            ORDER BY m.condominio COLLATE NOCASE, m.matricula''')
        resultado = []
        for linha in linhas:
            item = dict(linha)
            bruto_vencidas = item.get('faturas_vencidas')
            if isinstance(bruto_vencidas, str) and bruto_vencidas.strip():
                try:
                    parsed = json.loads(bruto_vencidas)
                    item['faturas_vencidas'] = parsed if isinstance(parsed, list) else []
                except ValueError:
                    item['faturas_vencidas'] = []
            else:
                item['faturas_vencidas'] = []
            resultado.append(item)
        return resultado


def codigo_matricula(valor: str) -> str:
    try:
        return normalizar_matricula(valor)
    except ValueError as erro:
        raise HTTPException(422, str(erro)) from erro


@app.post('/api/matriculas', status_code=201)
def cadastrar(vinculo: Vinculo):
    matricula = codigo_matricula(vinculo.matricula)
    condominio = ' '.join(vinculo.condominio.split())
    if not condominio:
        raise HTTPException(422, 'Informe o nome do condomínio.')
    id_cond = (vinculo.id_condominio or '').strip()
    if id_cond and not re.fullmatch(r'[0-9]{1,20}', id_cond):
        raise HTTPException(422, 'ID de condomínio do Superlógica inválido.')
    try:
        with closing(conectar()) as banco, banco:
            banco.execute('INSERT INTO matriculas VALUES (?, ?)', (matricula, condominio))
            if id_cond:
                banco.execute(
                    'INSERT OR REPLACE INTO vinculos_superlogica (matricula, id_condominio) VALUES (?, ?)',
                    (matricula, id_cond),
                )
    except sqlite3.IntegrityError as erro:
        raise HTTPException(409, 'Esta matrícula já está cadastrada.') from erro
    resposta = {'matricula': matricula, 'condominio': condominio}
    if id_cond:
        resposta['id_condominio'] = id_cond
    return resposta


@app.post('/api/matriculas/{matricula}/pdf')
async def arquivar_pdf_manual(matricula: str, request: Request):
    codigo = codigo_matricula(matricula)
    with closing(conectar()) as banco:
        linha = banco.execute(
            'SELECT condominio FROM matriculas WHERE matricula = ?', (codigo,),
        ).fetchone()
    if not linha:
        raise HTTPException(404, 'Matrícula não encontrada no cadastro local.')
    condominio = linha['condominio']

    conteudo = await request.body()
    if not conteudo:
        raise HTTPException(422, 'Selecione um arquivo PDF para arquivar.')
    if len(conteudo) > MAX_BYTES:
        raise HTTPException(422, 'O PDF ultrapassa o limite de 15 MB.')

    destino = pasta_destino_atual()
    raiz = destino.resolve()
    with NamedTemporaryFile(suffix='.pdf', delete=False) as temp:
        caminho_temp = Path(temp.name)
    try:
        caminho_temp.write_bytes(conteudo)
        try:
            salvo = salvar_pdf(caminho_temp, destino, condominio, codigo)
        except ValueError as erro:
            raise HTTPException(422, str(erro)) from erro
        except OSError as erro:
            raise HTTPException(500, 'Não foi possível gravar o PDF na pasta de destino.') from erro
    finally:
        caminho_temp.unlink(missing_ok=True)

    arq_rel = salvo.relative_to(raiz).as_posix()
    meta = extrair_metadados_arquivo(salvo)
    sha = hashlib.sha256(salvo.read_bytes()).hexdigest()
    instante = datetime.now(UTC).isoformat(timespec='seconds')
    comp = meta.get('competencia')
    venc = meta.get('vencimento')
    vencidas = []
    if venc and venc < date.today().isoformat():
        vencidas.append({'referencia': comp, 'vencimento': venc, 'valor': None, 'atrasada': True})
    vencidas_json = json.dumps(vencidas, ensure_ascii=False) if vencidas else None
    mensagem = 'PDF validado e arquivado manualmente.'

    with closing(conectar()) as banco, banco:
        banco.execute(
            '''INSERT INTO ultima_captura
            (matricula, estado, mensagem, instante, competencia, vencimento, arquivo, faturas_vencidas)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (matricula) DO UPDATE SET
                estado = excluded.estado,
                mensagem = excluded.mensagem,
                instante = excluded.instante,
                competencia = excluded.competencia,
                vencimento = excluded.vencimento,
                arquivo = excluded.arquivo,
                faturas_vencidas = excluded.faturas_vencidas''',
            (codigo, 'salvo', mensagem, instante, comp, venc, arq_rel, vencidas_json),
        )
        banco.execute(
            '''INSERT INTO historico_faturas
            (matricula, condominio, tipo, competencia, vencimento, arquivo, sha256, baixado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
            (codigo, condominio, 'pdf', comp, venc, arq_rel, sha, instante),
        )

    return {
        'matricula': codigo,
        'condominio': condominio,
        'arquivo': arq_rel,
        'competencia': comp,
        'vencimento': venc,
        'faturas_vencidas': vencidas,
        'mensagem': mensagem,
    }


@app.delete('/api/matriculas/{matricula}', status_code=204)
def remover(matricula: str):
    with closing(conectar()) as banco, banco:
        codigo = codigo_matricula(matricula)
        resultado = banco.execute('DELETE FROM matriculas WHERE matricula = ?', (codigo,))
        if resultado.rowcount == 0:
            raise HTTPException(404, 'Matrícula não encontrada.')
        banco.execute('DELETE FROM vinculos_superlogica WHERE matricula = ?', (codigo,))


@app.get('/api/configuracao/pasta')
def obter_pasta_destino():
    return estado_pasta_destino()


@app.get('/api/configuracao/ia')
def obter_configuracao_ia():
    return estado_ia()


@app.put('/api/configuracao/ia')
def atualizar_configuracao_ia(dados: ConfiguracaoIA):
    global gemini_chave_atual
    chave = dados.api_key.get_secret_value().strip()
    if not re.fullmatch(r'[!-~]{10,256}', chave):
        raise HTTPException(422, 'Informe uma chave da API do Gemini válida.')
    try:
        validar_chave_gemini(chave)
    except ValueError as erro:
        raise HTTPException(422, str(erro)) from erro
    gemini_chave_atual = chave
    salvar_chave_gemini(chave)
    return estado_ia()


@app.delete('/api/configuracao/ia')
def remover_configuracao_ia():
    global gemini_chave_atual
    gemini_chave_atual = None
    limpar_chave_gemini()
    return estado_ia()


@app.put('/api/configuracao/pasta')
def atualizar_pasta_destino(dados: PastaDestino):
    return definir_pasta_destino(dados.pasta)


@app.post('/api/configuracao/pasta/escolher')
def escolher_pasta_destino():
    escolhida = escolher_pasta_windows(pasta_destino_atual())
    if escolhida:
        return {**definir_pasta_destino(escolhida), 'cancelado': False}
    return {**estado_pasta_destino(), 'cancelado': True}


@app.post('/api/configuracao/pasta/abrir')
def abrir_pasta_destino():
    if not hasattr(os, 'startfile'):
        raise HTTPException(503, 'Abertura de pasta disponível apenas no Windows.')
    pasta = pasta_destino_atual()
    try:
        pasta.mkdir(parents=True, exist_ok=True)
        os.startfile(str(pasta))
    except OSError as erro:
        raise HTTPException(503, 'Não foi possível abrir a pasta no Windows Explorer.') from erro
    return {'pasta': str(pasta)}


@app.post('/api/ciclo/resetar')
def resetar_ciclo(dados: ResetCiclo):
    global busca_atual
    with TRAVA:
        if busca_atual and busca_atual['ativo']:
            raise HTTPException(409, 'Aguarde ou cancele a busca em andamento antes de resetar o ciclo.')

    destino = pasta_destino_atual()
    resultado = resetar_pasta_para_mes(destino, dados.mes)

    with TRAVA:
        busca_atual = None

    instante = datetime.now(UTC).isoformat(timespec='seconds')
    mes_br = formatar_mes_br(dados.mes)

    with closing(conectar()) as banco, banco:
        banco.execute('DELETE FROM ultima_captura')
        banco.execute(
            '''INSERT INTO configuracoes (chave, valor) VALUES ('ciclo_atual', ?)
            ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor''',
            (dados.mes,),
        )
        cadastradas = {
            linha['matricula'] for linha in banco.execute('SELECT matricula FROM matriculas').fetchall()
        }
        mantidos_por_mat: dict[str, dict] = {}
        for item in resultado['mantidos']:
            mat = item.get('matricula')
            if not mat or mat not in cadastradas:
                continue
            atual = mantidos_por_mat.get(mat)
            if atual is None or (atual['tipo'] != 'pdf' and item['tipo'] == 'pdf'):
                mantidos_por_mat[mat] = item

        for mat, item in mantidos_por_mat.items():
            eh_pdf = item['tipo'] == 'pdf'
            estado = 'salvo' if eh_pdf else 'em_dia'
            mensagem = (
                f'PDF mantido para o ciclo {mes_br}.'
                if eh_pdf
                else f'Comprovante em dia mantido para o ciclo {mes_br}.'
            )
            banco.execute(
                '''INSERT INTO ultima_captura
                (matricula, estado, mensagem, instante, competencia, vencimento, arquivo)
                VALUES (?, ?, ?, ?, ?, ?, ?)''',
                (
                    mat,
                    estado,
                    mensagem,
                    instante,
                    item.get('competencia'),
                    item.get('vencimento'),
                    item.get('arquivo'),
                ),
            )

    return {
        'mes': dados.mes,
        'arquivados': resultado['arquivados'],
        'mantidos': len(resultado['mantidos']),
        'erros': resultado['erros'],
    }


@app.get('/api/captura')
def situacao_captura():
    estado = sessao_portal.estado()
    ativa = disponivel()
    if estado['sessao_aberta'] and estado['autenticado']:
        modo = 'segundo_plano'
        mensagem = 'Portal autenticado em segundo plano. Pode minimizar a janela do Edge e clicar em Buscar faturas.'
    elif estado['sessao_aberta']:
        modo = 'aguardando_login'
        mensagem = 'Faça login na janela da Agência Virtual que foi aberta. Depois você pode minimizá-la.'
    elif estado['disponivel']:
        modo = 'pronto_para_abrir'
        mensagem = (
            'Clique em Buscar faturas para abrir o portal minimizado em segundo plano. '
            'Use Abrir portal apenas para o primeiro login ou se precisar entrar novamente.'
        )
    elif ativa:
        modo = 'edge_legado'
        mensagem = 'A busca automatiza a Agência Virtual na sessão aberta do Edge.'
    else:
        modo = 'indisponivel'
        mensagem = 'A captura pela sessão do Edge precisa rodar no Windows ou com Playwright.'
    return {
        'disponivel': ativa,
        'sessao_aberta': estado['sessao_aberta'],
        'autenticado': estado['autenticado'],
        'modo': modo,
        'mensagem': mensagem,
    }


@app.post('/api/portal/abrir')
def abrir_portal(acao: AcaoPortal | None = None):
    qtd = acao.navegadores if acao is not None else 1
    try:
        sessao_portal.abrir()
        if qtd > 1:
            for extra in pool_portal.sessoes(qtd)[1:]:
                extra.abrir()
    except CapturaPendente as erro:
        raise HTTPException(503, str(erro)) from erro
    return situacao_captura()


@app.post('/api/portal/esconder')
def esconder_portal():
    try:
        sessao_portal.esconder()
        for extra in pool_portal.abertas()[1:]:
            if extra.estado().get('sessao_aberta'):
                try:
                    extra.esconder()
                except Exception:
                    pass
    except CapturaPendente as erro:
        raise HTTPException(503, str(erro)) from erro
    return situacao_captura()


@app.post('/api/portal/fechar')
def fechar_portal():
    sessao_portal.fechar()
    for extra in pool_portal.abertas()[1:]:
        try:
            extra.fechar()
        except Exception:
            pass
    return situacao_captura()


def _formatar_alvo_busca(alvo: dict | None) -> tuple[str, str | None, str | None]:
    if not alvo:
        return f'Janela {formatar_janela_referencias(referencias_permitidas())} (fallback)', None, None
    ultima_raw = alvo.get('ultima_ref_paga') or alvo.get('ultimo_venc_pago')
    referencia_raw = alvo.get('proxima_ref') or alvo.get('proximo_venc')
    ultima_paga = formatar_mes_br(ultima_raw) if ultima_raw else None
    referencia_alvo = (
        formatar_janela_referencias(expandir_meses_adiante(referencia_raw))
        if referencia_raw
        else None
    )
    partes = []
    if ultima_paga:
        partes.append(f'Última paga: {ultima_paga}')
    if referencia_alvo:
        partes.append(f'Buscando: {referencia_alvo}')
    texto = ' · '.join(partes) if partes else f'Janela {formatar_janela_referencias(referencias_permitidas())} (fallback)'
    return texto, referencia_alvo, ultima_paga


def _processar_item_busca(
    item: dict,
    *,
    destino: Path,
    raiz: Path,
    vinculos_sl: dict[str, str],
    contagem_condominios: dict[str, int],
    sessao_worker=None,
) -> None:
    alvo = None
    id_condominio = vinculos_sl.get(item['matricula'])
    contagem = contagem_condominios.get(id_condominio, 0) if id_condominio else 0
    if superlogica_atual is not None and id_condominio:
        try:
            alvo = proxima_referencia_agua(
                superlogica_atual,
                int(id_condominio),
                item['matricula'],
                unica_matricula=(contagem == 1),
            )
        except Exception:
            alvo = None
    alvo_texto, referencia_alvo, ultima_paga = _formatar_alvo_busca(alvo)
    with TRAVA:
        item.update(
            estado='consultando',
            mensagem='Consultando a Agência Virtual…',
            alvo_texto=alvo_texto,
        )
    sessao_resumo = sessao_worker if sessao_worker is not None else sessao_portal
    try:
        ja_anexada = None
        if superlogica_atual is not None and id_condominio:
            try:
                ja_anexada = despesa_agua_ja_anexada(
                    superlogica_atual,
                    int(id_condominio),
                    item['matricula'],
                    unica_matricula=(contagem == 1),
                    alvo=alvo,
                )
            except Exception:
                ja_anexada = None

        mes_anexado = ja_anexada.get('mes') if isinstance(ja_anexada, dict) else None
        janela_minima = min(referencias_permitidas())
        anexada_no_ciclo_atual = bool(mes_anexado and mes_anexado >= janela_minima)
        ja_salvo = pdf_ja_salvo_no_periodo(
            destino,
            item['condominio'],
            item['matricula'],
            alvo=alvo,
        )
        alvo_consulta = alvo
        if anexada_no_ciclo_atual and isinstance(alvo, dict):
            prox_apos_anexo = proximo_mes(mes_anexado)
            alvo_consulta = {
                **alvo,
                'ultima_ref_paga': max(alvo.get('ultima_ref_paga') or '', mes_anexado),
                'ultimo_venc_pago': max(alvo.get('ultimo_venc_pago') or '', mes_anexado),
                'proxima_ref': prox_apos_anexo,
                'proximo_venc': prox_apos_anexo,
            }

        sessao_resumo.limpar_resumo(item['matricula'])
        if sessao_worker is not None:
            arquivos = capturar_fatura(
                item['matricula'], item['condominio'], destino, alvo=alvo_consulta, sessao=sessao_worker,
            )
        else:
            arquivos = capturar_fatura(item['matricula'], item['condominio'], destino, alvo=alvo_consulta)
        estado = 'salvo'
        nomes_arquivos = [arquivo.relative_to(raiz).as_posix() for arquivo in arquivos]
        nome_arquivo = nomes_arquivos[0]
        base_msg = 'PDF salvo.' if len(nomes_arquivos) == 1 else f'{len(nomes_arquivos)} PDFs salvos.'
        if anexada_no_ciclo_atual:
            mensagem = f'{base_msg} ({formatar_mes_br(mes_anexado)} já anexado no Superlógica.)'
        else:
            mensagem = base_msg
    except SemFaturas as resultado:
        if anexada_no_ciclo_atual:
            if ja_salvo:
                estado = 'salvo'
                nome_arquivo = ja_salvo.relative_to(raiz).as_posix()
                nomes_arquivos = [nome_arquivo]
            else:
                estado = 'em_dia'
                nome_arquivo = None
                nomes_arquivos = []
            mensagem = (
                f'Já possui arquivo anexado no Superlógica ({formatar_mes_br(mes_anexado)}). '
                'Sem novas faturas futuras no portal.'
            )
        elif ja_salvo:
            estado = 'salvo'
            mensagem = 'PDF já salvo na pasta do condomínio. Sem novas faturas futuras no portal.'
            nome_arquivo = ja_salvo.relative_to(raiz).as_posix()
            nomes_arquivos = [nome_arquivo]
        else:
            try:
                arquivo_txt = salvar_txt_em_dia(
                    destino,
                    item['condominio'],
                    item['matricula'],
                    detalhe=str(resultado),
                    referencia_alvo=referencia_alvo,
                    ultima_paga=ultima_paga,
                )
            except (ValueError, OSError):
                estado, mensagem, nome_arquivo, nomes_arquivos = (
                    'pendente',
                    'Não foi possível gravar o TXT na pasta local.',
                    None,
                    [],
                )
            else:
                nome_arquivo = arquivo_txt.relative_to(raiz).as_posix()
                estado, mensagem, nomes_arquivos = 'em_dia', str(resultado), [nome_arquivo]
    except (CapturaPendente, ValueError, OSError) as erro:
        mensagem = str(erro) if not isinstance(erro, OSError) else 'Não foi possível gravar o PDF na pasta local.'
        estado, nome_arquivo, nomes_arquivos = 'pendente', None, []
    except Exception:
        estado, mensagem, nome_arquivo, nomes_arquivos = (
            'pendente',
            'Erro inesperado ao consultar esta matrícula.',
            None,
            [],
        )
    instante = datetime.now(UTC).isoformat(timespec='seconds')
    hoje_iso = date.today().isoformat()
    registros_historico: list[tuple] = []
    competencia_item = (ja_anexada.get('mes') if isinstance(ja_anexada, dict) else None) or (
        alvo.get('proxima_ref') if isinstance(alvo, dict) else None
    )
    vencimento_item = None
    resumo_portal = sessao_resumo.ultimo_resumo(item['matricula'])
    vencidas_item: list[dict] = [
        dict(v) for v in ((resumo_portal or {}).get('vencidas') or ())
    ]
    pares_vencidos_vistos = {
        (v.get('referencia'), v.get('vencimento')) for v in vencidas_item
    }
    pares_baixados: set[tuple[str | None, str | None]] = set()

    if estado in {'salvo', 'em_dia'} and nomes_arquivos:
        for indice_arq, arq_rel in enumerate(nomes_arquivos):
            caminho_arq = (raiz / arq_rel).resolve()
            if not caminho_arq.is_relative_to(raiz) or not caminho_arq.is_file():
                continue
            try:
                meta_arq = extrair_metadados_arquivo(caminho_arq)
                sha = hashlib.sha256(caminho_arq.read_bytes()).hexdigest()
            except (OSError, ValueError):
                continue
            comp_arq = meta_arq.get('competencia')
            venc_arq = meta_arq.get('vencimento')
            if meta_arq['tipo'] == 'pdf':
                pares_baixados.add((comp_arq, venc_arq))
                if venc_arq and venc_arq < hoje_iso and (comp_arq, venc_arq) not in pares_vencidos_vistos:
                    pares_vencidos_vistos.add((comp_arq, venc_arq))
                    vencidas_item.append({
                        'referencia': comp_arq,
                        'vencimento': venc_arq,
                        'valor': None,
                        'atrasada': True,
                    })
            if indice_arq == 0:
                competencia_item = comp_arq or competencia_item
                vencimento_item = venc_arq
            registros_historico.append((
                item['matricula'],
                item['condominio'],
                meta_arq['tipo'],
                comp_arq,
                venc_arq,
                arq_rel,
                sha,
                instante,
            ))

    if estado == 'salvo' and vencidas_item:
        nao_baixadas = [
            v for v in vencidas_item
            if (v.get('referencia'), v.get('vencimento')) not in pares_baixados
        ]
        ultima_raw = (alvo or {}).get('ultima_ref_paga') or (alvo or {}).get('ultimo_venc_pago')
        alvos_alerta = nao_baixadas or vencidas_item
        if nao_baixadas or (
            ultima_raw and any(v.get('referencia') and v['referencia'] <= ultima_raw for v in vencidas_item)
        ):
            detalhe_venc = '; '.join(formatar_resumo_fatura(v) for v in alvos_alerta[:4])
            if len(alvos_alerta) > 4:
                detalhe_venc += '…'
            rot = '1 fatura vencida' if len(alvos_alerta) == 1 else f'{len(alvos_alerta)} faturas vencidas'
            if ultima_paga and ultima_raw and any(
                v.get('referencia') and v['referencia'] <= ultima_raw for v in alvos_alerta
            ):
                mensagem = (
                    f'{mensagem} Divergência Superlógica × Portal: consta paga até {ultima_paga} '
                    f'no Superlógica, mas há {rot} em atraso no portal ({detalhe_venc}).'
                )
            elif ultima_paga:
                mensagem = (
                    f'{mensagem} Última paga no Superlógica: {ultima_paga} · '
                    f'Atenção: {rot} em atraso no portal ({detalhe_venc}).'
                )
            else:
                mensagem = f'{mensagem} Atenção: {rot} no portal ({detalhe_venc}).'

    cartoes_portal = [
        dict(c) for c in ((resumo_portal or {}).get('cartoes') or ())
        if isinstance(c, dict)
    ]
    outras_abertas = [
        c for c in cartoes_portal
        if (c.get('referencia'), c.get('vencimento')) not in pares_baixados
        and not c.get('atrasada')
    ]
    if outras_abertas and 'em aberto no portal' not in mensagem:
        mensagem = f'{mensagem} {formatar_faturas_abertas_aviso(outras_abertas)}'

    vencidas_json = json.dumps(vencidas_item, ensure_ascii=False) if vencidas_item else None

    with TRAVA:
        item.update(
            estado=estado,
            mensagem=mensagem,
            arquivo=nome_arquivo,
            arquivos=nomes_arquivos,
            instante=instante,
            alvo_texto=alvo_texto,
            faturas_vencidas=vencidas_item,
        )
        with closing(conectar()) as banco, banco:
            banco.execute(
                '''INSERT INTO ultima_captura
                (matricula, estado, mensagem, instante, competencia, vencimento, arquivo, faturas_vencidas)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (matricula) DO UPDATE SET
                    estado = excluded.estado,
                    mensagem = excluded.mensagem,
                    instante = excluded.instante,
                    competencia = excluded.competencia,
                    vencimento = excluded.vencimento,
                    arquivo = excluded.arquivo,
                    faturas_vencidas = excluded.faturas_vencidas''',
                (
                    item['matricula'],
                    estado,
                    mensagem,
                    instante,
                    competencia_item,
                    vencimento_item,
                    nome_arquivo,
                    vencidas_json,
                ),
            )
            for reg_hist in registros_historico:
                banco.execute(
                    '''INSERT INTO historico_faturas
                    (matricula, condominio, tipo, competencia, vencimento, arquivo, sha256, baixado_em)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                    reg_hist,
                )


def executar_busca(trabalho: dict):
    try:
        destino = pasta_destino_atual()
        raiz = destino.resolve()
        with closing(conectar()) as banco:
            linhas_sl = banco.execute('SELECT matricula, id_condominio FROM vinculos_superlogica').fetchall()
        vinculos_sl = {linha['matricula']: linha['id_condominio'] for linha in linhas_sl}
        contagem_condominios: dict[str, int] = {}
        for id_cond in vinculos_sl.values():
            contagem_condominios[id_cond] = contagem_condominios.get(id_cond, 0) + 1

        with TRAVA:
            trabalho['raiz'] = str(raiz)

        qtd_navegadores = max(1, min(MAX_NAVEGADORES_PARALELOS, int(trabalho.get('navegadores') or 1)))
        itens = trabalho['itens']

        if qtd_navegadores <= 1 or len(itens) <= 1:
            for indice_item, item in enumerate(itens):
                with TRAVA:
                    if trabalho.get('cancelado'):
                        for restante in itens[indice_item:]:
                            if restante.get('estado') == 'aguardando':
                                restante.update(
                                    estado='pendente',
                                    mensagem='Cancelado pelo usuário.',
                                    arquivo=None,
                                    arquivos=[],
                                )
                        break
                _processar_item_busca(
                    item,
                    destino=destino,
                    raiz=raiz,
                    vinculos_sl=vinculos_sl,
                    contagem_condominios=contagem_condominios,
                    sessao_worker=None,
                )
        else:
            sessoes = pool_portal.sessoes(min(qtd_navegadores, len(itens)))
            fila: queue.Queue[dict] = queue.Queue()
            for item in itens:
                fila.put(item)

            def consumir(sessao_atual):
                while True:
                    with TRAVA:
                        if trabalho.get('cancelado'):
                            return
                    try:
                        item_atual = fila.get_nowait()
                    except queue.Empty:
                        return
                    try:
                        _processar_item_busca(
                            item_atual,
                            destino=destino,
                            raiz=raiz,
                            vinculos_sl=vinculos_sl,
                            contagem_condominios=contagem_condominios,
                            sessao_worker=sessao_atual,
                        )
                    finally:
                        fila.task_done()

            with ThreadPoolExecutor(max_workers=len(sessoes)) as executor:
                futuros = [executor.submit(consumir, sessao_atual) for sessao_atual in sessoes]
                for futuro in futuros:
                    futuro.result()

            with TRAVA:
                if trabalho.get('cancelado'):
                    for restante in itens:
                        if restante.get('estado') == 'aguardando':
                            restante.update(
                                estado='pendente',
                                mensagem='Cancelado pelo usuário.',
                                arquivo=None,
                                arquivos=[],
                            )
    finally:
        with TRAVA:
            trabalho['ativo'] = False


@app.post('/api/buscas', status_code=202)
def buscar(busca: Busca, tarefas: BackgroundTasks):
    global busca_atual
    if not disponivel():
        raise HTTPException(503, 'A captura pela sessão do Edge precisa rodar no Windows.')
    codigos = list(dict.fromkeys(codigo_matricula(valor) for valor in busca.matriculas))
    with closing(conectar()) as banco:
        existentes = {linha['matricula']: linha['condominio'] for linha in banco.execute('SELECT matricula, condominio FROM matriculas')}
    if any(codigo not in existentes for codigo in codigos):
        raise HTTPException(422, 'Atualize a lista e selecione matrículas cadastradas.')
    with TRAVA:
        if busca_atual and busca_atual['ativo']:
            raise HTTPException(409, 'Já existe uma busca em andamento nesta sessão.')
        if controlador_operacao.esta_ativa():
            raise HTTPException(409, 'Já existe uma rodada da Operação Automática em andamento.')
        trabalho = {
            'id': uuid4().hex, 'ativo': True, 'cancelado': False,
            'navegadores': busca.navegadores,
            'itens': [{'matricula': codigo, 'condominio': existentes[codigo], 'estado': 'aguardando', 'mensagem': 'Na fila.'}
                      for codigo in codigos],
        }
        busca_atual = trabalho
        tarefas.add_task(executar_busca, trabalho)
        return {'id': trabalho['id']}


@app.post('/api/buscas/cancelar')
def cancelar_busca():
    with TRAVA:
        if not busca_atual or not busca_atual['ativo']:
            raise HTTPException(409, 'Não há nenhuma busca em andamento para cancelar.')
        busca_atual['cancelado'] = True
        return {'cancelando': True}


@app.get('/api/buscas/atual')
def consulta_atual():
    with TRAVA:
        if not busca_atual:
            return None
        return {**busca_atual, 'itens': [dict(item) for item in busca_atual['itens']]}


def _resolver_arquivo_busca(busca_id: str, matricula: str, indice: int = 0) -> Path | None:
    with TRAVA:
        if not busca_atual or busca_atual['id'] != busca_id:
            return None
        item = next((item for item in busca_atual['itens'] if item['matricula'] == matricula), None)
        lista = (item.get('arquivos') or ([item['arquivo']] if item.get('arquivo') else [])) if item else []
        arquivo = lista[indice] if indice < len(lista) else None
        raiz_str = busca_atual.get('raiz')
    if not arquivo:
        return None
    raiz = Path(raiz_str or PASTA_FATURAS).resolve()
    caminho = (raiz / arquivo).resolve()
    if not caminho.is_relative_to(raiz) or not caminho.is_file():
        return None
    return caminho


@app.get('/api/buscas/{busca_id}/{matricula}/pdf')
def fatura_salva(busca_id: str, matricula: str, indice: int = Query(0, ge=0)):
    caminho = _resolver_arquivo_busca(busca_id, matricula, indice)
    if not caminho or caminho.suffix.lower() != '.pdf':
        raise HTTPException(404, 'PDF não localizado.')
    return FileResponse(caminho, media_type='application/pdf', filename=caminho.name)


@app.get('/api/buscas/{busca_id}/{matricula}/txt')
def comprovante_em_dia(busca_id: str, matricula: str):
    caminho = _resolver_arquivo_busca(busca_id, matricula, 0)
    if not caminho or caminho.suffix.lower() != '.txt':
        raise HTTPException(404, 'Comprovante não localizado.')
    return FileResponse(caminho, media_type='text/plain; charset=utf-8', filename=caminho.name)


_PADRAO_MAT_ARQUIVO = re.compile(r'(?<!\d)(\d{6,15})(?!\d)')


@app.get('/api/faturas')
def listar_faturas_salvas(
    q: str = Query('', max_length=120),
    incluir_historico: bool = Query(True),
    tipo: str = Query('todos', pattern=r'^(todos|pdf|txt)$'),
):
    raiz = pasta_destino_atual().resolve()
    termos = normalizar_nome(q).split() if q.strip() else []
    itens: list[dict] = []
    if raiz.is_dir():
        for caminho in raiz.rglob('*'):
            try:
                if caminho.is_symlink() or not caminho.is_file():
                    continue
                sufixo = caminho.suffix.lower()
                if sufixo not in {'.pdf', '.txt'}:
                    continue
                tipo_arq = 'pdf' if sufixo == '.pdf' else 'txt'
                if tipo != 'todos' and tipo_arq != tipo:
                    continue
                resolvido = caminho.resolve()
                if not resolvido.is_relative_to(raiz):
                    continue
                rel = resolvido.relative_to(raiz)
                partes = rel.parts
                condominio = partes[0] if len(partes) > 1 else 'Raiz'
                eh_historico = any(p.lower() == 'historico' for p in partes[1:-1])
                if eh_historico and not incluir_historico:
                    continue
                mats = _PADRAO_MAT_ARQUIVO.findall(caminho.stem)
                matricula = mats[-1] if mats else None
                if termos:
                    alvo_busca = normalizar_nome(f'{condominio} {caminho.name} {matricula or ""}')
                    if not all(t in alvo_busca for t in termos):
                        continue
                meta = extrair_metadados_arquivo(resolvido)
                info = resolvido.stat()
                itens.append({
                    'condominio': condominio,
                    'nome': caminho.name,
                    'caminho_rel': rel.as_posix(),
                    'tipo': tipo_arq,
                    'matricula': matricula,
                    'competencia': meta.get('competencia'),
                    'vencimento': meta.get('vencimento'),
                    'historico': eh_historico,
                    'tamanho_bytes': info.st_size,
                    'modificado_em': datetime.fromtimestamp(info.st_mtime, UTC).isoformat(timespec='seconds'),
                })
            except (OSError, ValueError):
                continue

    itens.sort(
        key=lambda it: (
            it['historico'],
            it['condominio'].lower(),
            '' if it['vencimento'] is None else it['vencimento'],
            it['modificado_em'],
        ),
    )
    # Dentro de cada condomínio, exibir mais recentes primeiro
    itens.sort(
        key=lambda it: (
            it['historico'],
            it['condominio'].lower(),
            -(int(it['vencimento'].replace('-', '')) if it['vencimento'] and len(it['vencimento']) == 10 else 0),
            it['nome'].lower(),
        )
    )
    total = len(itens)
    limite = 300
    return {
        'total': total,
        'limite_atingido': total > limite,
        'itens': itens[:limite],
    }


@app.get('/api/faturas/arquivo')
def abrir_fatura_salva(
    caminho: str = Query(..., min_length=1, max_length=500),
    baixar: bool = Query(False),
):
    raiz = pasta_destino_atual().resolve()
    alvo = (raiz / caminho).resolve()
    if not alvo.is_relative_to(raiz) or alvo.is_symlink() or not alvo.is_file():
        raise HTTPException(404, 'Arquivo não encontrado.')
    sufixo = alvo.suffix.lower()
    if sufixo not in {'.pdf', '.txt'}:
        raise HTTPException(404, 'Tipo de arquivo não suportado.')
    media = 'application/pdf' if sufixo == '.pdf' else 'text/plain; charset=utf-8'
    disposicao = 'attachment' if baixar else 'inline'
    return FileResponse(
        alvo,
        media_type=media,
        filename=alvo.name,
        content_disposition_type=disposicao,
    )


def pasta_relatorios_operacao() -> Path:
    pasta = DADOS / 'relatorios'
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


@app.get('/api/operacao/status')
def status_operacao():
    rodada_id = controlador_operacao.rodada_ativa_id()
    rodada_atual = obter_rodada(conectar, rodada_id)
    return {
        'ativa': controlador_operacao.esta_ativa(),
        'busca_manual_ativa': bool(busca_atual and busca_atual.get('ativo')),
        'rodada_atual': rodada_atual,
        'config': carregar_config_operacao(conectar),
        'historico': listar_historico_rodadas(conectar, limite=15),
        'memoria': listar_memoria_operacional(conectar, limite=100),
        'rotulos_estado': ROTULOS_ESTADO,
        'pasta_saida': str(pasta_destino_atual()),
        'pasta_relatorios': str(pasta_relatorios_operacao()),
    }


@app.get('/api/operacao/config')
def obter_config_operacao():
    return carregar_config_operacao(conectar)


@app.put('/api/operacao/config')
def atualizar_config_operacao(config: ConfigOperacao):
    atualizacao = {k: v for k, v in config.model_dump().items() if v is not None}
    salva = salvar_config_operacao(conectar, atualizacao)
    registrar_evento(
        conectar,
        'configuracao',
        f'Configuração atualizada: lote={salva["lote_inicial"]}..{salva["lote_max"]}, '
        f'horarios={",".join(salva["horarios"])}, agendamento={"ativo" if salva["agendamento_ativo"] else "desligado"}.',
    )
    return salva


@app.post('/api/operacao/planejar')
def planejar_operacao(pedido: PlanejamentoOperacao | None = None):
    dados = pedido or PlanejamentoOperacao()
    matriculas_norm = None
    if dados.matriculas:
        matriculas_norm = [codigo_matricula(m) for m in dados.matriculas]
    rodada = criar_planejamento(
        conectar,
        superlogica_cliente=superlogica_atual,
        destino_faturas=pasta_destino_atual(),
        mes_referencia=dados.mes,
        matriculas_filtro=matriculas_norm,
        modo=dados.modo,
        limite_lote=dados.limite_lote,
        navegadores=dados.navegadores,
    )
    gerar_relatorios_rodada(conectar, rodada['id'], pasta_relatorios_operacao())
    return obter_rodada(conectar, rodada['id'])


def _disparar_execucao_operacao(rodada_id: str) -> None:
    controlador_operacao.executar_rodada(
        rodada_id,
        conectar_fn=conectar,
        capturar_fn=capturar_fatura,
        sessao_portal_obj=sessao_portal,
        destino_faturas=pasta_destino_atual(),
        pasta_relatorios=pasta_relatorios_operacao(),
    )


@app.post('/api/operacao/iniciar', status_code=202)
def iniciar_operacao(pedido: InicioOperacao, tarefas: BackgroundTasks):
    if not disponivel():
        raise HTTPException(503, 'A captura pela sessão do Edge precisa rodar no Windows.')
    cfg = carregar_config_operacao(conectar)
    if pedido.modo == 'automatico' and not cfg.get('piloto_aprovado'):
        raise HTTPException(
            403,
            'O modo automático completo exige aprovação prévia do piloto (até 3 matrículas) nas configurações.',
        )
    with TRAVA:
        if busca_atual and busca_atual.get('ativo'):
            raise HTTPException(409, 'Já existe uma busca manual em andamento. Aguarde ou cancele antes de iniciar.')
        if controlador_operacao.esta_ativa():
            raise HTTPException(409, 'Já existe uma rodada da Operação Automática em execução.')

    if pedido.rodada_id:
        rodada = obter_rodada(conectar, pedido.rodada_id)
        if not rodada:
            raise HTTPException(404, 'Rodada planejada não encontrada.')
        if rodada['modo'] == 'automatico' and not cfg.get('piloto_aprovado'):
            raise HTTPException(403, 'Aprove o piloto antes de executar uma rodada automática completa.')
        rodada_id = rodada['id']
    else:
        matriculas_norm = [codigo_matricula(m) for m in pedido.matriculas] if pedido.matriculas else None
        rodada = criar_planejamento(
            conectar,
            superlogica_cliente=superlogica_atual,
            destino_faturas=pasta_destino_atual(),
            mes_referencia=pedido.mes,
            matriculas_filtro=matriculas_norm,
            modo=pedido.modo,
            limite_lote=pedido.limite_lote,
            navegadores=pedido.navegadores,
        )
        rodada_id = rodada['id']

    try:
        controlador_operacao.reservar(rodada_id)
    except RuntimeError as erro:
        raise HTTPException(409, str(erro)) from erro

    tarefas.add_task(_disparar_execucao_operacao, rodada_id)
    return {'rodada_id': rodada_id, 'status': 'em_execucao'}


@app.post('/api/operacao/pausar')
def pausar_operacao():
    if not controlador_operacao.solicitar_pausa():
        raise HTTPException(409, 'Não há nenhuma rodada da Operação Automática em execução para pausar.')
    return {'pausando': True}


@app.post('/api/operacao/retomar', status_code=202)
def retomar_operacao(rodada_id: str | None = None, tarefas: BackgroundTasks = None):
    if not disponivel():
        raise HTTPException(503, 'A captura pela sessão do Edge precisa rodar no Windows.')
    with TRAVA:
        if busca_atual and busca_atual.get('ativo'):
            raise HTTPException(409, 'Já existe uma busca manual em andamento.')
        if controlador_operacao.esta_ativa():
            raise HTTPException(409, 'Já existe uma rodada em execução.')

    rodada = obter_rodada(conectar, rodada_id)
    if not rodada:
        raise HTTPException(404, 'Nenhuma rodada encontrada para retomar.')
    if rodada['status'] not in {'pausada', 'planejada'}:
        raise HTTPException(409, f'A rodada está com status "{rodada["status"]}" e não pode ser retomada.')
    cfg = carregar_config_operacao(conectar)
    if rodada['modo'] == 'automatico' and not cfg.get('piloto_aprovado'):
        raise HTTPException(403, 'Aprove o piloto antes de retomar uma rodada automática completa.')

    try:
        controlador_operacao.reservar(rodada['id'])
    except RuntimeError as erro:
        raise HTTPException(409, str(erro)) from erro

    registrar_evento(conectar, 'retomada', f'Retomada solicitada para a rodada {rodada["id"][:12]}.', rodada_id=rodada['id'])
    tarefas.add_task(_disparar_execucao_operacao, rodada['id'])
    return {'rodada_id': rodada['id'], 'status': 'em_execucao'}


@app.post('/api/operacao/cancelar')
def cancelar_operacao():
    if controlador_operacao.solicitar_cancelamento():
        return {'cancelando': True}
    rodada = obter_rodada(conectar)
    if rodada and rodada['status'] in {'planejada', 'pausada'}:
        agora = datetime.now(UTC).isoformat(timespec='seconds')
        with closing(conectar()) as banco, banco:
            banco.execute(
                "UPDATE operacao_rodadas SET status = 'cancelada', atualizada_em = ?, finalizada_em = ? WHERE id = ?",
                (agora, agora, rodada['id']),
            )
        registrar_evento(conectar, 'cancelamento', 'Rodada cancelada pelo usuário.', rodada_id=rodada['id'])
        return {'cancelando': True}
    raise HTTPException(409, 'Não há rodada ativa, planejada ou pausada para cancelar.')


@app.get('/api/operacao/rodadas/{rodada_id}')
def detalhe_rodada_operacao(rodada_id: str):
    rodada = obter_rodada(conectar, rodada_id)
    if not rodada:
        raise HTTPException(404, 'Rodada não encontrada.')
    return rodada


@app.get('/api/operacao/rodadas/{rodada_id}/relatorio/{formato}')
def baixar_relatorio_operacao(rodada_id: str, formato: str):
    if formato not in {'html', 'csv'}:
        raise HTTPException(422, 'Formato inválido. Use html ou csv.')
    rodada = obter_rodada(conectar, rodada_id)
    if not rodada:
        raise HTTPException(404, 'Rodada não encontrada.')
    pasta = pasta_relatorios_operacao().resolve()
    nome = rodada.get(f'relatorio_{formato}')
    if not nome:
        caminho_html, caminho_csv = gerar_relatorios_rodada(conectar, rodada_id, pasta)
        caminho = caminho_html if formato == 'html' else caminho_csv
    else:
        caminho = (pasta / nome).resolve()
        if not caminho.is_relative_to(pasta) or not caminho.is_file():
            caminho_html, caminho_csv = gerar_relatorios_rodada(conectar, rodada_id, pasta)
            caminho = caminho_html if formato == 'html' else caminho_csv
    media = 'text/html; charset=utf-8' if formato == 'html' else 'text/csv; charset=utf-8'
    return FileResponse(caminho, media_type=media, filename=caminho.name)


@app.post('/api/operacao/backup')
def criar_backup_portavel():
    """Gera backup consistente do SQLite sem exportar tokens/chaves sensíveis."""
    pasta_bkp = DADOS / 'backups'
    pasta_bkp.mkdir(parents=True, exist_ok=True)
    carimbo = datetime.now().strftime('%Y-%m-%d_%H%M%S')
    destino_bkp = pasta_bkp / f'sinai_portavel_{carimbo}.sqlite3'
    with closing(conectar()) as origem, closing(sqlite3.connect(destino_bkp)) as destino:
        origem.backup(destino)
        with destino:
            destino.execute(
                'DELETE FROM configuracoes WHERE chave IN (?, ?, ?)',
                (_CHAVE_APP_TOKEN, _CHAVE_ACCESS_TOKEN, _CHAVE_GEMINI_API),
            )
    registrar_evento(
        conectar,
        'backup',
        f'Backup portável gerado sem credenciais: {destino_bkp.name}.',
    )
    return {'arquivo': str(destino_bkp.resolve()), 'nome': destino_bkp.name}
