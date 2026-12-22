import base64
import json
import re
from urllib import error, request

MODELO_GEMINI = 'gemini-2.5-flash'
URL_BASE_GEMINI = 'https://generativelanguage.googleapis.com/v1beta/models'
_ACOES_PERMITIDAS = frozenset({'clicar_texto', 'pressionar_escape', 'navegar_faturas', 'nenhuma'})
_ESTADOS_TELA = frozenset({'carregando', 'bloqueado', 'com_faturas', 'faturas_em_dia', 'login', 'erro'})
_TEXTOS_PROIBIDOS = re.compile(
    r'(?:ativar\s+fatura|fatura\s+por\s+e-?mail|pagar|pix|copiar|sair|desconectar|excluir|remover|cancelar\s+conta|trocar\s+senha)',
    re.IGNORECASE,
)


def validar_chave_gemini(api_key: str, *, timeout: float = 10.0) -> bool:
    """Valida a chave da API do Google Gemini sem colocá-la na URL."""
    chave = (api_key or '').strip()
    if not chave:
        raise ValueError('Chave da API do Gemini inválida ou sem permissão.')
    req = request.Request(
        f'{URL_BASE_GEMINI}/{MODELO_GEMINI}',
        headers={'x-goog-api-key': chave},
        method='GET',
    )
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except error.HTTPError as erro:
        if erro.code in {400, 401, 403}:
            raise ValueError('Chave da API do Gemini inválida ou sem permissão.') from erro
        raise ValueError('Não foi possível validar a chave com a API do Google Gemini.') from erro
    except (OSError, ValueError) as erro:
        raise ValueError('Não foi possível validar a chave com a API do Google Gemini.') from erro


def _extrair_json_resposta(bruto: dict) -> dict | None:
    try:
        texto = bruto['candidates'][0]['content']['parts'][0]['text']
    except (KeyError, IndexError, TypeError):
        return None
    if not isinstance(texto, str):
        return None
    limpo = texto.strip()
    if limpo.startswith('```'):
        limpo = re.sub(r'^```(?:json)?\s*|\s*```$', '', limpo, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        dados = json.loads(limpo)
    except ValueError:
        return None
    return dados if isinstance(dados, dict) else None


def _formatar_botoes(botoes_visiveis: list[str]) -> str:
    botoes_limpos = [
        ' '.join(str(b).split())[:60]
        for b in botoes_visiveis[:40]
        if str(b).strip()
    ]
    return '\n'.join(f'- {b}' for b in botoes_limpos) or '(nenhum botão listado)'


def _chamar_gemini_json(
    api_key: str,
    screenshot_png: bytes,
    prompt: str,
    *,
    max_output_tokens: int = 180,
    timeout: float = 15.0,
) -> dict | None:
    chave = (api_key or '').strip()
    if not chave or not screenshot_png:
        return None

    payload = {
        'contents': [
            {
                'parts': [
                    {'text': prompt},
                    {
                        'inline_data': {
                            'mime_type': 'image/png',
                            'data': base64.b64encode(screenshot_png).decode('ascii'),
                        }
                    },
                ]
            }
        ],
        'generationConfig': {
            'responseMimeType': 'application/json',
            'temperature': 0.0,
            'maxOutputTokens': max_output_tokens,
        },
    }
    req = request.Request(
        f'{URL_BASE_GEMINI}/{MODELO_GEMINI}:generateContent',
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Content-Type': 'application/json',
            'x-goog-api-key': chave,
        },
        method='POST',
    )
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            bruto = json.loads(resp.read().decode('utf-8'))
    except (error.URLError, OSError, ValueError):
        return None
    return _extrair_json_resposta(bruto)


def _sanitizar_acao(dados: dict) -> tuple[str, str]:
    acao = str(dados.get('acao') or '').strip()
    if acao not in _ACOES_PERMITIDAS:
        return 'nenhuma', ''
    texto = ' '.join(str(dados.get('texto') or '').split())
    if acao == 'clicar_texto':
        if not texto or len(texto) > 80 or _TEXTOS_PROIBIDOS.search(texto):
            return 'nenhuma', ''
        return acao, texto
    return acao, ''


def analisar_bloqueio_tela(
    api_key: str,
    screenshot_png: bytes,
    botoes_visiveis: list[str],
    contexto: str,
    *,
    timeout: float = 15.0,
) -> dict | None:
    """Consulta o Gemini Vision para destravar popups/banners desconhecidos na Agência Virtual."""
    lista_botoes = _formatar_botoes(botoes_visiveis)
    prompt = (
        'Você é um assistente de recuperação de tela da Agência Virtual da Águas do Rio.\n'
        'Analise a captura de tela e indique APENAS como fechar um popup, banner ou modal que '
        'esteja bloqueando a consulta de faturas, sem sair da conta, sem ativar promoções/e-mail e sem pagar nada.\n'
        f'Contexto atual: {contexto}\n'
        f'Botões visíveis:\n{lista_botoes}\n\n'
        'Responda SOMENTE em JSON com as chaves exatas:\n'
        '{"acao": "clicar_texto" | "pressionar_escape" | "navegar_faturas" | "nenhuma", '
        '"texto": "texto exato do botão apenas se acao=clicar_texto", "motivo": "explicação curta"}'
    )
    dados = _chamar_gemini_json(api_key, screenshot_png, prompt, max_output_tokens=180, timeout=timeout)
    if not dados:
        return None

    acao_bruta = str(dados.get('acao') or '').strip()
    if acao_bruta not in _ACOES_PERMITIDAS:
        return None
    acao, texto = _sanitizar_acao(dados)
    if acao_bruta == 'clicar_texto' and acao == 'nenhuma':
        return None
    motivo = ' '.join(str(dados.get('motivo') or '').split())[:200]
    return {'acao': acao, 'texto': texto, 'motivo': motivo}


def inspecionar_tela_portal(
    api_key: str,
    screenshot_png: bytes,
    botoes_visiveis: list[str],
    matricula: str,
    contexto: str,
    *,
    timeout: float = 15.0,
) -> dict | None:
    """Identifica visualmente o estado atual da Agência Virtual antes de pular uma matrícula."""
    lista_botoes = _formatar_botoes(botoes_visiveis)
    prompt = (
        'Você é um assistente de conferência visual da Agência Virtual da Águas do Rio.\n'
        f'Analise a captura de tela atual para a matrícula {matricula} e informe o estado real da página.\n'
        'Estados possíveis:\n'
        '- "carregando": tela ainda carregando, spinner, esqueleto ou área principal em branco;\n'
        '- "bloqueado": popup, aviso ou banner na frente impedindo interação (indique acao e texto para fechar, sem ativar promoções nem sair da conta);\n'
        '- "com_faturas": já aparecem cartões de fatura ou botão "EMITIR 2ª VIA" visível;\n'
        f'- "faturas_em_dia": aparece claramente "Faturas em dia!" ou "Você não possui faturas em aberto" para a matrícula {matricula};\n'
        '- "login": redirecionou para tela de login ou autenticação;\n'
        '- "erro": mensagem de erro explícita ou matrícula não localizada.\n'
        f'Contexto: {contexto}\n'
        f'Botões visíveis:\n{lista_botoes}\n\n'
        'Responda SOMENTE em JSON com as chaves exatas:\n'
        '{"estado": "carregando"|"bloqueado"|"com_faturas"|"faturas_em_dia"|"login"|"erro", '
        '"acao": "clicar_texto"|"pressionar_escape"|"navegar_faturas"|"nenhuma", '
        '"texto": "texto exato do botão apenas se acao=clicar_texto", "motivo": "explicação curta"}'
    )
    dados = _chamar_gemini_json(api_key, screenshot_png, prompt, max_output_tokens=200, timeout=timeout)
    if not dados:
        return None

    estado = str(dados.get('estado') or '').strip()
    if estado not in _ESTADOS_TELA:
        return None
    acao, texto = _sanitizar_acao(dados)
    motivo = ' '.join(str(dados.get('motivo') or '').split())[:200]
    return {'estado': estado, 'acao': acao, 'texto': texto, 'motivo': motivo}
