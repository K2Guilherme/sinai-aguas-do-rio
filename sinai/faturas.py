import re
import unicodedata
from dataclasses import dataclass
from datetime import date

import pymupdf


MAX_BYTES = 15 * 1024 * 1024
MATRICULA = r"[0-9]{3,15}(?:\s*[~–.-]\s*[0-9])?"
REFERENCIA = r"(?:0?[1-9]|1[0-2])[/.-](?:19|20)[0-9]{2}"
DATA_COMPLETA = r"(?:0?[1-9]|[12][0-9]|3[01])[/.-](?:0?[1-9]|1[0-2])[/.-](?:19|20)[0-9]{2}"


def sem_acentos(texto: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFKD', texto) if not unicodedata.combining(c))


def normalizar_matricula(valor: str) -> str:
    if not re.fullmatch(MATRICULA, valor.strip()):
        raise ValueError('Informe uma matrícula numérica, com ou sem dígito separado por hífen.')
    return re.split(r'[~–.-]', valor.strip(), maxsplit=1)[0].strip()


@dataclass(frozen=True)
class Leitura:
    matriculas: frozenset[str]
    competencia: str | None
    concessionaria_identificada: bool
    vencimento: str | None = None

    @property
    def mes_vencimento(self) -> str | None:
        return self.vencimento[:7] if self.vencimento else None


def candidatos(pagina, rotulo: str, padrao: str) -> set[str]:
    texto = sem_acentos(pagina.get_text()).lower()
    direto = re.findall(rf'\b{rotulo}\b[^\S\n]*[:#]?[^\S\n]*({padrao})(?![0-9/])', texto)
    encontrados = set(direto)
    palavras = pagina.get_text('words')
    for x0, y0, x1, y1, palavra, *_ in palavras:
        if sem_acentos(palavra).lower().strip(':') != rotulo:
            continue
        largura = max(x1 - x0, 24)
        abaixo = [
            (pos_y, abs(pos_x - x0), valor)
            for pos_x, pos_y, _, _, valor, *_ in palavras
            if y0 + (y1 - y0) * 0.55 <= pos_y <= y1 + 13
            and (x0 + x1) / 2 - largura <= pos_x <= x1 + 6
            and re.fullmatch(padrao, valor)
        ]
        if abaixo:
            encontrados.add(min(abaixo)[2])
    return encontrados


def ler_pdf(conteudo: bytes) -> Leitura:
    if not conteudo.startswith(b'%PDF-'):
        raise ValueError('O arquivo não é um PDF válido.')
    try:
        with pymupdf.open(stream=conteudo, filetype='pdf') as pdf:
            if pdf.needs_pass or pdf.is_repaired or not 1 <= pdf.page_count <= 20:
                raise ValueError('Use um PDF íntegro, sem senha e com até 20 páginas.')
            matriculas, referencias, vencimentos = set(), set(), set()
            identificada = False
            for pagina in pdf:
                texto = sem_acentos(pagina.get_text()).lower()
                identificada |= bool(re.search(r'\baguas\s+do\s+rio\b|\baguasdorio\.(?:com|net)\b', texto))
                matriculas.update(normalizar_matricula(m) for m in candidatos(pagina, 'matricula', MATRICULA))
                referencias.update(candidatos(pagina, 'referencia', REFERENCIA))
                vencimentos.update(candidatos(pagina, 'vencimento', DATA_COMPLETA))
    except (pymupdf.FileDataError, RuntimeError) as erro:
        raise ValueError('Não foi possível ler o PDF. Baixe o arquivo original novamente.') from erro

    competencias = set()
    for referencia in referencias:
        mes, ano = re.split(r'[/.-]', referencia)
        competencias.add(f'{ano}-{int(mes):02}')
    competencia = next(iter(competencias)) if len(competencias) == 1 else None

    datas_vencimento = set()
    for data_br in vencimentos:
        dia, mes, ano = re.split(r'[/.-]', data_br)
        try:
            datas_vencimento.add(date(int(ano), int(mes), int(dia)).isoformat())
        except ValueError:
            continue
    vencimento = next(iter(datas_vencimento)) if len(datas_vencimento) == 1 else None
    return Leitura(frozenset(matriculas), competencia, identificada, vencimento)


MESES_PT = {
    'jan': 1, 'janeiro': 1,
    'fev': 2, 'fevereiro': 2,
    'mar': 3, 'marco': 3,
    'abr': 4, 'abril': 4,
    'mai': 5, 'maio': 5,
    'jun': 6, 'junho': 6,
    'jul': 7, 'julho': 7,
    'ago': 8, 'agosto': 8,
    'set': 9, 'setembro': 9,
    'out': 10, 'outubro': 10,
    'nov': 11, 'novembro': 11,
    'dez': 12, 'dezembro': 12,
}
PADRAO_REF_NUMERICA = re.compile(r'(?<![0-9/.-])(0?[1-9]|1[0-2])[/.-]((?:19|20)[0-9]{2})(?![0-9/.-])')
PADRAO_REF_EXTENSO = re.compile(
    r'(?:(\d{1,2})\s*(?:de\s+|[/.\-\s]))?'
    r'\b(janeiro|jan|fevereiro|fev|marco|mar|abril|abr|maio|mai|junho|jun|'
    r'julho|jul|agosto|ago|setembro|set|outubro|out|novembro|nov|dezembro|dez)\b'
    r'(?:\s*(?:de|[/.\-\s])\s*)+((?:19|20)[0-9]{2})(?!\d)'
)
PADRAO_REF_EXTENSO_ANO2 = re.compile(
    r'(?:(\d{1,2})\s*(?:de\s+|[/.\-\s]))?'
    r'\b(janeiro|jan|fevereiro|fev|marco|mar|abril|abr|maio|mai|junho|jun|'
    r'julho|jul|agosto|ago|setembro|set|outubro|out|novembro|nov|dezembro|dez)\b'
    r'\s*[/.-]\s*([0-9]{2})(?!\d)'
)


MESES_ADIANTE = 2


def expandir_meses_adiante(aaaa_mm: str, meses_adiante: int = MESES_ADIANTE) -> tuple[str, ...]:
    atual = aaaa_mm.strip()
    resultado = [atual]
    for _ in range(max(0, meses_adiante)):
        atual = proximo_mes(atual)
        resultado.append(atual)
    return tuple(resultado)


def referencias_permitidas(hoje: date | None = None) -> tuple[str, ...]:
    base = hoje or date.today()
    ano, mes = base.year, base.month
    ant_ano, ant_mes = (ano - 1, 12) if mes == 1 else (ano, mes - 1)
    atual = f'{ano:04d}-{mes:02d}'
    return (f'{ant_ano:04d}-{ant_mes:02d}', *expandir_meses_adiante(atual, MESES_ADIANTE))


def alvo_referencias_e_vencimentos(
    alvo: dict | None,
    *,
    hoje: date | None = None,
    meses_adiante: int = MESES_ADIANTE,
) -> tuple[set[str] | None, set[str] | None]:
    if not alvo:
        return None, None
    base = hoje or date.today()
    mes_hoje = f'{base.year:04d}-{base.month:02d}'
    futuros_hoje = set(expandir_meses_adiante(mes_hoje, meses_adiante))
    ultima_ref = alvo.get('ultima_ref_paga')
    ultimo_venc = alvo.get('ultimo_venc_pago')

    alvo_refs: set[str] | None = None
    if alvo.get('proxima_ref'):
        alvo_refs = set(expandir_meses_adiante(alvo['proxima_ref'], meses_adiante))
        alvo_refs.update(m for m in futuros_hoje if not ultima_ref or m > ultima_ref)

    alvo_vencs: set[str] | None = None
    if alvo.get('proximo_venc'):
        alvo_vencs = set(expandir_meses_adiante(alvo['proximo_venc'], meses_adiante))
        alvo_vencs.update(m for m in futuros_hoje if not ultimo_venc or m > ultimo_venc)

    return alvo_refs, alvo_vencs


def formatar_janela_referencias(permitidas: tuple[str, ...]) -> str:
    if not permitidas:
        return ''
    partes = [f'{ref[5:7]}/{ref[:4]}' for ref in (permitidas[0], permitidas[-1])]
    return partes[0] if len(permitidas) == 1 else f'{partes[0]} a {partes[1]}'


def extrair_competencias_texto(texto: str) -> set[str]:
    normalizado = sem_acentos(texto).lower()
    encontradas = {
        f'{ano}-{int(mes):02}'
        for mes, ano in PADRAO_REF_NUMERICA.findall(normalizado)
    }
    for dia, mes_nome, ano in PADRAO_REF_EXTENSO.findall(normalizado):
        if dia:
            continue
        encontradas.add(f'{ano}-{MESES_PT[mes_nome]:02}')
    for dia, mes_nome, ano2 in PADRAO_REF_EXTENSO_ANO2.findall(normalizado):
        if dia:
            continue
        ano_num = int(ano2)
        ano_completo = 2000 + ano_num if ano_num <= 79 else 1900 + ano_num
        encontradas.add(f'{ano_completo:04d}-{MESES_PT[mes_nome]:02}')
    return encontradas


PADRAO_VENCIMENTO_TEXTO = re.compile(
    r'\bvencimento\b[^\S\n]*[:#-]?\s*(?:0?[1-9]|[12][0-9]|3[01])[/.-](0?[1-9]|1[0-2])[/.-]((?:19|20)[0-9]{2})(?![0-9/.-])'
)
PADRAO_DATA_CARD = re.compile(
    r'(?<![0-9/.-])(?:0?[1-9]|[12][0-9]|3[01])[/.-](0?[1-9]|1[0-2])[/.-]((?:19|20)[0-9]{2})(?![0-9/.-])'
)
_PADRAO_VENC_COMPLETA = re.compile(
    r'\bvencimento\b[^\S\n]*[:#-]?\s*(0?[1-9]|[12][0-9]|3[01])[/.-](0?[1-9]|1[0-2])[/.-]((?:19|20)[0-9]{2})(?![0-9/.-])'
)
_PADRAO_DATA_COMPLETA = re.compile(
    r'(?<![0-9/.-])(0?[1-9]|[12][0-9]|3[01])[/.-](0?[1-9]|1[0-2])[/.-]((?:19|20)[0-9]{2})(?![0-9/.-])'
)
_PADRAO_VALOR_CARD = re.compile(r'R\$\s*(?:[0-9]{1,3}(?:\.[0-9]{3})*|[0-9]+),[0-9]{2}')
PADRAO_DIA_MES_CARD = re.compile(
    r'\b(?:0?[1-9]|[12][0-9]|3[01])\s+de\s+'
    r'(janeiro|jan|fevereiro|fev|marco|mar|abril|abr|maio|mai|junho|jun|'
    r'julho|jul|agosto|ago|setembro|set|outubro|out|novembro|nov|dezembro|dez)\b'
)


def _resolver_ano_mes(mes: int, base: date) -> str:
    candidatos_ano = [base.year - 1, base.year, base.year + 1]
    base_meses = base.year * 12 + base.month
    melhor_ano = min(candidatos_ano, key=lambda ano: abs((ano * 12 + mes) - base_meses))
    return f'{melhor_ano}-{mes:02}'


def extrair_meses_cartao(texto: str, *, hoje: date | None = None) -> set[str]:
    normalizado = sem_acentos(texto).lower()
    base = hoje or date.today()
    base_meses = base.year * 12 + base.month

    def adicionar_data(dia_s: str, mes_s: str, ano_s: str) -> None:
        dia_i, mes_i, ano_i = int(dia_s), int(mes_s), int(ano_s)
        meses.add(f'{ano_s}-{mes_i:02}')
        if (
            1 <= dia_i <= 12
            and abs((ano_i * 12 + mes_i) - base_meses) > 3
            and abs((ano_i * 12 + dia_i) - base_meses) <= 3
        ):
            meses.add(f'{ano_s}-{dia_i:02}')

    meses: set[str] = set()
    for dia, mes, ano in _PADRAO_VENC_COMPLETA.findall(normalizado):
        adicionar_data(dia, mes, ano)
    meses.update(extrair_competencias_texto(texto))
    if not meses:
        for dia, mes, ano in _PADRAO_DATA_COMPLETA.findall(normalizado):
            adicionar_data(dia, mes, ano)
    if not meses:
        for mes_nome in PADRAO_DIA_MES_CARD.findall(normalizado):
            meses.add(_resolver_ano_mes(MESES_PT[mes_nome], base))
    return meses


def extrair_resumo_cartao(texto: str, *, hoje: date | None = None) -> dict:
    """Extrai referência, vencimento, valor e flag de atraso de um card de fatura."""
    normalizado = sem_acentos(texto).lower()
    competencias = sorted(extrair_competencias_texto(texto))
    referencia = competencias[0] if competencias else None

    vencimento = None
    for padrao in (_PADRAO_VENC_COMPLETA, _PADRAO_DATA_COMPLETA):
        for dia, mes, ano in padrao.findall(normalizado):
            try:
                vencimento = date(int(ano), int(mes), int(dia)).isoformat()
                break
            except ValueError:
                continue
        if vencimento:
            break

    m_valor = _PADRAO_VALOR_CARD.search(texto)
    valor = ' '.join(m_valor.group(0).split()) if m_valor else None

    base = hoje or date.today()
    atrasada = bool(re.search(r'\b(?:atrasad[ao]|vencid[ao])\b', normalizado))
    if not atrasada and vencimento:
        try:
            atrasada = date.fromisoformat(vencimento) < base
        except ValueError:
            pass

    return {
        'referencia': referencia,
        'vencimento': vencimento,
        'valor': valor,
        'atrasada': atrasada,
        'meses': extrair_meses_cartao(texto, hoje=hoje),
    }


def formatar_resumo_fatura(resumo: dict) -> str:
    """Formata referência, vencimento e valor de uma fatura para exibição humana."""
    partes = []
    if resumo.get('referencia'):
        partes.append(f"REF {formatar_mes_br(resumo['referencia'])}")
    if resumo.get('vencimento'):
        venc = str(resumo['vencimento'])
        if len(venc) == 10 and venc[4] == '-' and venc[7] == '-':
            partes.append(f'Venc. {venc[8:10]}/{venc[5:7]}/{venc[:4]}')
        else:
            partes.append(f'Venc. {venc}')
    if resumo.get('valor'):
        partes.append(str(resumo['valor']))
    return ' · '.join(partes) if partes else 'Fatura vencida'


def fatura_no_periodo(leitura: Leitura, permitidas: set[str]) -> bool:
    return (
        (leitura.mes_vencimento is not None and leitura.mes_vencimento in permitidas)
        or (leitura.competencia is not None and leitura.competencia in permitidas)
    )


def proximo_mes(aaaa_mm: str) -> str:
    ano_str, mes_str = aaaa_mm.strip().split('-', 1)
    ano, mes = int(ano_str), int(mes_str)
    if not 1 <= mes <= 12:
        raise ValueError(f'Mês inválido: {aaaa_mm}')
    if mes == 12:
        return f'{ano + 1:04d}-01'
    return f'{ano:04d}-{mes + 1:02d}'


def formatar_mes_br(aaaa_mm: str) -> str:
    ano_str, mes_str = aaaa_mm.strip().split('-', 1)
    ano, mes = int(ano_str), int(mes_str)
    if not 1 <= mes <= 12:
        raise ValueError(f'Mês inválido: {aaaa_mm}')
    return f'{mes:02d}/{ano:04d}'


def fatura_corresponde_alvo(
    leitura: Leitura,
    alvo_refs: set[str] | None,
    alvo_vencs: set[str] | None,
    permitidas: set[str],
    *,
    hoje: date | None = None,
) -> bool:
    if alvo_refs or alvo_vencs:
        if alvo_refs and leitura.competencia:
            if leitura.competencia in alvo_refs:
                return True
            if hoje is not None and leitura.vencimento and leitura.vencimento >= hoje.isoformat():
                if (alvo_vencs and leitura.mes_vencimento in alvo_vencs) or (
                    leitura.mes_vencimento in alvo_refs
                ):
                    return True
            return False
        if alvo_vencs and leitura.mes_vencimento:
            return leitura.mes_vencimento in alvo_vencs
        if alvo_refs and leitura.mes_vencimento:
            return leitura.mes_vencimento in alvo_refs
        return False
    return fatura_no_periodo(leitura, permitidas)
