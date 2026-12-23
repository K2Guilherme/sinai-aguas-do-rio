import calendar
import json
import os
import re
from datetime import date, datetime, timedelta
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from sinai.faturas import extrair_competencias_texto, normalizar_matricula, proximo_mes, sem_acentos


BASE = 'https://api.superlogica.net/v2/condor/'
TAMANHO = 50
LIMITE_BYTES = 8 * 1024 * 1024


class FalhaSuperlogica(Exception):
    def __init__(self, status: int, mensagem: str, *, interromper: bool = False):
        super().__init__(mensagem)
        self.status = status
        self.interromper = interromper


class SemRedirecionamento(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def texto(dados: dict, *chaves: str) -> str | None:
    for chave in chaves:
        valor = dados.get(chave)
        if isinstance(valor, (str, int, float)) and not isinstance(valor, bool):
            if limpo := str(valor).strip():
                return limpo
    return None


def normalizar_nome(nome: str) -> str:
    return ' '.join(re.findall(r'[a-z0-9]+', sem_acentos(nome).lower()))


def data_iso(valor: str | None) -> str | None:
    if not valor:
        return None
    parte = valor.split(' ')[0].split('T')[0]
    for formato in ('%m/%d/%Y', '%Y-%m-%d'):
        try:
            return datetime.strptime(parte, formato).date().isoformat()
        except ValueError:
            continue
    return None


CAMPOS_DESCRITIVOS = (
    'tipo_consumo', 'st_tipo_consumo', 'tipo_leitura', 'st_nome_for', 'st_fantasia_for',
    'st_nome_fav', 'st_descricao_cont', 'st_descricao_des', 'st_complemento_des', 'tipo', 'fornecedor',
    'st_complemento_pdes', 'st_observacao_des', 'st_observacaointerna_des', 'st_nome_con',
    'st_fantasia_con', 'fornecedor_formatado', 'apropriacao', 'st_historico_des',
    'st_observacao_pdes', 'st_complemento_apro', 'st_complemento_cond', 'st_observacao_cond',
)
CAMPOS_TEXTO_MATRICULA = (
    'st_complemento_pdes', 'st_observacao_des', 'st_observacaointerna_des', 'st_descricao_des',
    'st_complemento_des', 'st_historico_des', 'st_documento_des', 'st_notafiscal_des',
    'st_numerodocumento_des', 'st_referencia_des', 'st_observacao_pdes', 'st_complemento_apro',
    'st_complemento_cond', 'st_observacao_cond',
)
PALAVRAS_AGUA = re.compile(r'\b(?:agua|aguas|esgoto|aegea|aguasdorio|cedae|hidrometro|saneamento)\b')
PALAVRAS_AGUA_FORTE = re.compile(r'\b(?:aguas\s+do\s+rio|aguasdorio|cedae|aegea|esgoto|saneamento|hidrometro)\b')
PALAVRAS_FALSO_AGUA = re.compile(
    r'\b(?:'
    r'bomba[s]?\s+(?:d\s*|de\s+)?agua|'
    r'caixa[s]?\s+(?:d\s*|de\s+)?agua|'
    r'cisterna|'
    r'agua\s+mineral|'
    r'galao\s+(?:de\s+)?agua|'
    r'filtro\s+(?:de\s+)?agua|'
    r'bebedouro|'
    r'manutencao\s+(?:das?\s+)?bomba[s]?|'
    r'limpeza\s+(?:de\s+|da\s+)?caixa'
    r')\b'
)
PALAVRAS_OUTRO = re.compile(r'\b(?:gas|energia|eletrica)\b')
CHAVES_MATRICULA = ('matricula', 'hidrometro', 'medidor', 'instalacao')
CHAVES_ANINHADAS = re.compile(r'consum|medic|fornecedor|apropriac|agua|parcela|iten|detalhe|conta|rateio|despesa')
CHAVE_INDICA_AGUA = re.compile(r'(?:agua|aguas|esgoto|hidrometro|saneamento|aegea|aguasdorio|cedae)\b')
NUMERO_MATRICULA = r'([0-9]{1,3}(?:\.[0-9]{3})+|[0-9]{3,15})(\s*[~–.-]\s*[0-9])?(?![0-9,]|/[0-9]|\.[0-9])'
PADRAO_MATRICULA_PURA_AGUA = re.compile(
    r'^\s*([0-9]{8,10})(\s*[~–.-]\s*[0-9])?(?=\s*(?:$|/|cnpj|cpf))'
)
PADRAO_MATRICULA_LIVRE = re.compile(
    r'\b('
    r'matricul[a-z]*\.?|matric\.?|matri\.?|matr\.?|mat\.?|mtr\.?|mt\.?|'
    r'hidrometro|instalacao|inscricao|'
    r'(?:cod(?:\.\s*|\s+)|codigo\s+)(?:do\s+)?cliente|ligacao'
    r')(?:\b|(?<=\.))'
    r'(\s+(?:de|da)\s+agua)?'
    r'(?:[:#\-/\s]*(?:num(?:ero)?|n(?:\.?[º°o])?)\.?(?=[:#\-/\s0-9]))?'
    r'[:#\-/\s]*'
    + NUMERO_MATRICULA
)
PADRAO_NUMERO_SEGURO = re.compile(r'(?<![0-9/,.])' + NUMERO_MATRICULA)
PADRAO_NUMERO_EXATO = re.compile(NUMERO_MATRICULA)


def _normalizar_candidato(base: str, digito: str | None) -> str | None:
    candidato = f"{base.replace('.', '')}{digito or ''}"
    try:
        return normalizar_matricula(candidato)
    except ValueError:
        return None


def _extrair_de_chave_estruturada(valor: str | int) -> set[str]:
    bruto = str(valor).strip()
    if not bruto:
        return set()
    if m := PADRAO_NUMERO_EXATO.fullmatch(bruto):
        normalizada = _normalizar_candidato(m.group(1), m.group(2))
        return {normalizada} if normalizada else set()
    trecho = sem_acentos(bruto).lower()
    encontrados = set()
    for match in PADRAO_MATRICULA_LIVRE.finditer(trecho):
        if normalizada := _normalizar_candidato(match.group(3), match.group(4)):
            encontrados.add(normalizada)
    if not encontrados:
        for match in PADRAO_NUMERO_SEGURO.finditer(trecho):
            if normalizada := _normalizar_candidato(match.group(1), match.group(2)):
                encontrados.add(normalizada)
    return encontrados


def _chaves_seguras(itens: list[dict], limite: int) -> list[str]:
    return sorted({
        chave
        for item in itens
        for chave in item
        if re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_]{0,63}', chave)
    })[:limite]


def eh_contexto_agua(dados: dict, contexto_agua: bool = False) -> bool:
    if not isinstance(dados, dict):
        return False
    contexto = ' '.join(str(dados.get(k, '')) for k in CAMPOS_DESCRITIVOS)
    palavras = normalizar_nome(contexto)
    if PALAVRAS_AGUA_FORTE.search(palavras):
        return True
    if PALAVRAS_FALSO_AGUA.search(palavras):
        return False
    explicit_agua = bool(PALAVRAS_AGUA.search(palavras))
    explicit_outro = bool(PALAVRAS_OUTRO.search(palavras))
    return explicit_agua or (contexto_agua and not explicit_outro)


def matriculas_agua(dados, contexto_agua: bool = False) -> set[str]:
    if isinstance(dados, list):
        return set().union(*(matriculas_agua(item, contexto_agua) for item in dados))
    if not isinstance(dados, dict):
        return set()
    agua = eh_contexto_agua(dados, contexto_agua)
    resultado = set()
    for chave in CAMPOS_TEXTO_MATRICULA:
        trecho = sem_acentos(texto(dados, chave) or '').lower()
        if not trecho:
            continue
        trecho_indica_agua = bool(PALAVRAS_AGUA.search(normalizar_nome(trecho)))
        for match in PADRAO_MATRICULA_LIVRE.finditer(trecho):
            rotulo, de_agua, base, digito = match.groups()
            if agua or trecho_indica_agua or de_agua or rotulo == 'hidrometro':
                if normalizada := _normalizar_candidato(base, digito):
                    resultado.add(normalizada)
        if agua and chave in ('st_complemento_apro', 'st_complemento_pdes'):
            if puro := PADRAO_MATRICULA_PURA_AGUA.match(trecho):
                if normalizada := _normalizar_candidato(puro.group(1), puro.group(2)):
                    resultado.add(normalizada)
    for chave, valor in dados.items():
        nome = normalizar_nome(re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', chave))
        indica_agua = bool(CHAVE_INDICA_AGUA.search(nome))
        if any(termo in nome for termo in CHAVES_MATRICULA) and (agua or indica_agua):
            for numero in valor if isinstance(valor, list) else [valor]:
                if isinstance(numero, (str, int)) and not isinstance(numero, bool):
                    resultado.update(_extrair_de_chave_estruturada(numero))
        elif isinstance(valor, (dict, list)) and CHAVES_ANINHADAS.search(nome):
            resultado.update(matriculas_agua(valor, agua or indica_agua))
    return resultado


PADRAO_SITUACAO_LIQUIDADA = re.compile(r'\b(?:liquid\w*|pag[ao]s?|baixad\w*)\b')
PADRAO_SITUACAO_NAO_LIQUIDADA = re.compile(r'\b(?:cancel\w*|estorn\w*|abert\w*|pendent\w*|a\s+pagar)\b')
CHAVES_IGNORAR_ANEXO = {'numero', 'tipo', 'st_documento_des', 'st_notafiscal'}
TERMOS_IGNORAR_ANEXO = ('numerodocumento', 'notafiscal', 'tipodocumento')
TERMOS_CAMPO_ANEXO = ('anexo', 'anexos', 'arquivo', 'arquivos', 'comprovante')
VALORES_ANEXO_TRUE = {'1', 's', 'sim', 'true', 'com'}
VALORES_ANEXO_FALSE = {'', '0', 'n', 'nao', 'false', 'sem', 'null', 'none'}
TERMOS_VALOR_ARQUIVO = ('url', 'link', 'caminho', 'nome', 'arquivo', 'anexo')


def _avaliar_valor_anexo(nome: str, chave_lower: str, valor) -> bool | None:
    if valor is None:
        return False
    if isinstance(valor, (list, dict)):
        return len(valor) > 0
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, (int, float)):
        return valor > 0
    if isinstance(valor, str):
        limpo = sem_acentos(valor).strip().lower()
        if limpo in VALORES_ANEXO_TRUE:
            return True
        if limpo in VALORES_ANEXO_FALSE:
            return False
        if limpo and any(termo in nome or termo in chave_lower for termo in TERMOS_VALOR_ARQUIVO):
            return True
    return None


def tem_anexo_despesa(dados: dict) -> bool | None:
    """Detecta se uma despesa possui anexo com base nas chaves retornadas pela API."""
    if not isinstance(dados, dict):
        return None
    reconhecido_falso = False
    for chave, valor in dados.items():
        if not isinstance(chave, str):
            continue
        chave_lower = chave.lower()
        nome = normalizar_nome(re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', chave))
        compacto = nome.replace(' ', '')
        if (
            chave_lower in CHAVES_IGNORAR_ANEXO
            or nome in {'numero', 'tipo'}
            or any(termo in chave_lower or termo in compacto for termo in TERMOS_IGNORAR_ANEXO)
        ):
            continue
        if not any(termo in nome for termo in TERMOS_CAMPO_ANEXO):
            continue
        avaliado = _avaliar_valor_anexo(nome, chave_lower, valor)
        if avaliado is True:
            return True
        if avaliado is False:
            reconhecido_falso = True
    return False if reconhecido_falso else None


def despesa(dados: dict) -> dict:
    fornecedor = dados.get('fornecedor')
    favorecido = texto(fornecedor, 'st_nome_for', 'st_fantasia_for', 'nome') if isinstance(fornecedor, dict) else texto(dados, 'fornecedor')
    descricao = texto(dados, 'st_complemento_pdes', 'st_descricao_des', 'st_complemento_des', 'st_descricao_cont', 'descricao')
    data_liquidacao = data_iso(texto(dados, 'dt_liquidacao_pdes', 'dt_liquidacao_des'))
    situacao = texto(dados, 'st_status_des', 'situacao', 'status') or (
        'Liquidada' if data_liquidacao else None
    )
    situacao_norm = sem_acentos(situacao or '').lower()
    liquidada = (
        bool(data_liquidacao) or bool(PADRAO_SITUACAO_LIQUIDADA.search(situacao_norm))
    ) and not bool(PADRAO_SITUACAO_NAO_LIQUIDADA.search(situacao_norm))
    partes_texto_ref = [
        parte
        for parte in (
            descricao,
            texto(dados, 'st_observacao_des'),
            texto(dados, 'st_observacaointerna_des'),
            texto(dados, 'st_historico_des'),
            texto(dados, 'st_referencia_des'),
        )
        if parte
    ]
    return {
        'id': texto(dados, 'id_despesa_des', 'id'),
        'descricao': descricao,
        'favorecido': favorecido or texto(dados, 'st_nome_for', 'st_fantasia_for', 'st_nome_fav', 'st_nome_con', 'st_fantasia_con', 'beneficiario'),
        'vencimento': data_iso(texto(dados, 'dt_vencimento_pdes', 'dt_vencimento_des', 'vencimento')),
        'competencia': data_iso(texto(dados, 'dt_competencia_des', 'competencia')),
        'data_liquidacao': data_liquidacao,
        'valor': texto(dados, 'vl_valor_pdes', 'vl_valor_des', 'vl_valorbruto_des', 'valor'),
        'situacao': situacao,
        'liquidada': liquidada,
        'eh_agua': eh_contexto_agua(dados),
        'matriculas': sorted(matriculas_agua(dados)),
        'referencias_texto': sorted(extrair_competencias_texto(' '.join(partes_texto_ref))),
        'tem_anexo': tem_anexo_despesa(dados),
    }


class Superlogica:
    def __init__(self, app_token: str, access_token: str):
        self._tokens = (app_token, access_token)
        self._opener = build_opener(SemRedirecionamento())
        self._catalogo: tuple[float, list[dict]] | None = None

    def _get(self, rota: str, params: dict) -> list[dict]:
        req = Request(BASE + rota + '?' + urlencode(params), headers={
            'Accept': 'application/json', 'Content-Type': 'application/json',
            'app_token': self._tokens[0], 'access_token': self._tokens[1],
        })
        try:
            with self._opener.open(req, timeout=12) as resposta:
                if resposta.status == 204:
                    return []
                corpo = resposta.read(LIMITE_BYTES + 1)
        except HTTPError as erro:
            if erro.code in (401, 403):
                raise FalhaSuperlogica(502, 'O Superlógica recusou os tokens ou a permissão para esta consulta.',
                                        interromper=erro.code == 401) from None
            if erro.code == 429:
                raise FalhaSuperlogica(503, 'O Superlógica limitou as consultas. Tente novamente em instantes.',
                                        interromper=True) from None
            raise FalhaSuperlogica(502, f'O Superlógica devolveu HTTP {erro.code} para esta consulta.') from None
        except (URLError, TimeoutError, OSError):
            raise FalhaSuperlogica(502, 'Não foi possível conectar ao Superlógica.') from None

        try:
            if len(corpo) > LIMITE_BYTES:
                raise ValueError
            dados = json.loads(corpo)
            if isinstance(dados, dict):
                dados = dados.get('data')
            if not isinstance(dados, list) or any(not isinstance(item, dict) for item in dados):
                raise ValueError
        except (ValueError, UnicodeError):
            raise FalhaSuperlogica(502, 'O Superlógica retornou uma resposta diferente da lista esperada.') from None
        return dados

    def condominios(self) -> list[dict]:
        catalogo = self._catalogo
        if catalogo and catalogo[0] > monotonic():
            return catalogo[1]
        vistos = {}
        for pagina in range(1, 301):
            dados = self._get('condominios/get', {'id': -1, 'ignorarCondominioModelo': 1,
                                                   'itensPorPagina': TAMANHO, 'pagina': pagina})
            if not dados:
                break
            anteriores = len(vistos)
            for registro in dados:
                codigo = texto(registro, 'id_condominio_cond')
                nome = texto(registro, 'st_nome_cond', 'st_fantasia_cond')
                if not codigo or not codigo.isascii() or not codigo.isdecimal() or not nome:
                    raise FalhaSuperlogica(502, 'O Superlógica retornou um condomínio sem identificador ou nome reconhecível.')
                vistos[codigo] = {
                    'id': codigo,
                    'nome': nome,
                    'cnpj': texto(registro, 'st_cpf_cond', 'st_cnpj_cond', 'cnpj'),
                    'matriculas': sorted(matriculas_agua(registro)),
                }
            if anteriores == len(vistos):
                break
        else:
            raise FalhaSuperlogica(502, 'A lista de condomínios excedeu o limite da consulta local.')

        registros = sorted(vistos.values(), key=lambda item: (normalizar_nome(item['nome']), int(item['id'])))
        self._catalogo = (monotonic() + 300, registros)
        return registros

    def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
        dados = self._get('despesas/index', {'idCondominio': condominio, 'comStatus': 'todas', 'filtrarpor': 'vencimento',
                                             'dtInicio': inicio.strftime('%m/%d/%Y'), 'dtFim': fim.strftime('%m/%d/%Y'),
                                             'itensPorPagina': TAMANHO, 'pagina': pagina})
        despesas = [despesa(item) for item in dados]
        sem_matricula = [
            bruto
            for bruto, item in zip(dados, despesas)
            if item['eh_agua'] and not item['matriculas']
        ]
        resultado = {
            'despesas': despesas,
            'tem_proxima': len(dados) == TAMANHO,
            'pagina': pagina,
            'despesas_agua_sem_matricula': len(sem_matricula),
            'campos_agua_sem_matricula': _chaves_seguras(sem_matricula, 40),
        }
        if despesas and not any(item['descricao'] for item in despesas):
            resultado['campos_recebidos'] = _chaves_seguras(dados, 150)
        return resultado


def cliente_do_ambiente() -> Superlogica | None:
    app_token = os.getenv('SUPERLOGICA_APP_TOKEN', '').strip()
    access_token = os.getenv('SUPERLOGICA_ACCESS_TOKEN', '').strip()
    if app_token and access_token:
        return Superlogica(app_token, access_token)
    return None


def proxima_referencia_agua(
    cliente: Superlogica,
    id_condominio: int,
    matricula: str,
    *,
    unica_matricula: bool = False,
    hoje: date | None = None,
) -> dict | None:
    matricula_norm = normalizar_matricula(matricula)
    base = hoje or date.today()
    inicio = base - timedelta(days=180)
    fim = base + timedelta(days=30)

    pagas_agua: list[dict] = []
    ids_vistos: set[str] = set()
    for pagina in range(1, 11):
        try:
            resposta = cliente.despesas(id_condominio, inicio, fim, pagina)
        except FalhaSuperlogica:
            return None
        itens = resposta.get('despesas') or []
        ids_pagina = {item['id'] for item in itens if item.get('id')}
        if itens and ids_pagina and ids_pagina.issubset(ids_vistos):
            break
        ids_vistos.update(ids_pagina)
        for item in itens:
            if item.get('eh_agua') and item.get('liquidada'):
                pagas_agua.append(item)
        if not itens or not resposta.get('tem_proxima'):
            break

    com_matricula = [
        item for item in pagas_agua
        if matricula_norm in (item.get('matriculas') or ())
    ]
    if com_matricula:
        elegiveis = com_matricula
    elif unica_matricula:
        elegiveis = [
            item for item in pagas_agua
            if not (item.get('matriculas') or ())
        ]
    else:
        return None

    candidatos: list[tuple[tuple[str, str, str], str | None, str | None]] = []
    for item in elegiveis:
        competencia = item.get('competencia') or ''
        refs_texto = item.get('referencias_texto') or []
        vencimento = item.get('vencimento') or ''
        ref_paga = (
            competencia[:7]
            if len(competencia) >= 7
            else (max(refs_texto) if refs_texto else (vencimento[:7] if len(vencimento) >= 7 else None))
        )
        venc_pago = vencimento[:7] if len(vencimento) >= 7 else None
        if not ref_paga and not venc_pago:
            continue
        chave_ordem = (ref_paga or '', venc_pago or '', item.get('data_liquidacao') or '')
        candidatos.append((chave_ordem, ref_paga, venc_pago))

    if not candidatos:
        return None

    _, ultima_ref_paga, ultimo_venc_pago = max(candidatos, key=lambda c: c[0])
    return {
        'ultima_ref_paga': ultima_ref_paga,
        'ultimo_venc_pago': ultimo_venc_pago,
        'proxima_ref': proximo_mes(ultima_ref_paga) if ultima_ref_paga else None,
        'proximo_venc': proximo_mes(ultimo_venc_pago) if ultimo_venc_pago else None,
    }


def despesa_agua_ja_anexada(
    cliente: Superlogica,
    id_condominio: int,
    matricula: str,
    *,
    unica_matricula: bool = False,
    alvo: dict | None = None,
    hoje: date | None = None,
) -> dict | None:
    matricula_norm = normalizar_matricula(matricula)
    mes_alvo = (alvo.get('proximo_venc') or alvo.get('proxima_ref')) if alvo else None
    if not mes_alvo:
        mes_alvo = (hoje or date.today()).strftime('%Y-%m')
    ano, mes = (int(p) for p in mes_alvo.split('-'))
    inicio = date(ano, mes, 1)
    fim = date(ano, mes, calendar.monthrange(ano, mes)[1])

    ids_vistos: set[str] = set()
    todas_agua: list[dict] = []
    for pagina in range(1, 11):
        try:
            resposta = cliente.despesas(id_condominio, inicio, fim, pagina)
        except FalhaSuperlogica:
            return None
        itens = resposta.get('despesas') or []
        ids_pagina = {item['id'] for item in itens if item.get('id')}
        if itens and ids_pagina and ids_pagina.issubset(ids_vistos):
            break
        ids_vistos.update(ids_pagina)
        for item in itens:
            if item.get('eh_agua') is True:
                todas_agua.append(item)
        if not itens or not resposta.get('tem_proxima'):
            break

    exatas = [it for it in todas_agua if matricula_norm in (it.get('matriculas') or ())]
    if exatas:
        anexada = next((it for it in exatas if it.get('tem_anexo') is True), None)
        if anexada:
            return {
                'mes': mes_alvo,
                'descricao': anexada.get('descricao'),
                'vencimento': anexada.get('vencimento'),
            }
        return None

    genericas = [it for it in todas_agua if not (it.get('matriculas') or ())]
    if unica_matricula and genericas and all(it.get('tem_anexo') is True for it in genericas):
        return {
            'mes': mes_alvo,
            'descricao': genericas[0].get('descricao'),
            'vencimento': genericas[0].get('vencimento'),
        }
    return None
