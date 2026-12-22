import os
import re
import shutil
from datetime import date, datetime
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile

from sinai.faturas import (
    MAX_BYTES,
    fatura_corresponde_alvo,
    formatar_janela_referencias,
    ler_pdf,
    normalizar_matricula,
    referencias_permitidas,
)


def _nome_pasta_condominio(condominio: str) -> str:
    condominio = ' '.join(condominio.split())
    nome = re.sub(r'[<>:"/\\|?*\x00-\x1f]', ' ', condominio)
    nome = ' '.join(nome.split())[:70].strip(' .')
    if not nome:
        raise ValueError('Informe o nome do condomínio.')
    if PureWindowsPath(nome).is_reserved():
        nome = f'Condomínio {nome}'
    return nome


def pasta_condominio(destino: Path, condominio: str) -> tuple[str, Path]:
    nome = _nome_pasta_condominio(condominio)
    raiz = destino.resolve()
    pasta = (raiz / nome).resolve()
    if pasta.parent != raiz:
        raise ValueError('A pasta do condomínio precisa ficar dentro da pasta de faturas.')
    pasta.mkdir(parents=True, exist_ok=True)
    return nome, pasta


def pdf_ja_salvo_no_periodo(
    destino: Path,
    condominio: str,
    matricula: str,
    *,
    alvo: dict | None = None,
    hoje: date | None = None,
) -> Path | None:
    matricula = normalizar_matricula(matricula)
    raiz = destino.resolve()
    pasta = (raiz / _nome_pasta_condominio(condominio)).resolve()
    if not pasta.is_dir() or pasta.parent != raiz:
        return None

    permitidas = set(referencias_permitidas(hoje))
    alvo_refs = {alvo['proxima_ref']} if alvo and alvo.get('proxima_ref') else None
    alvo_vencs = {alvo['proximo_venc']} if alvo and alvo.get('proximo_venc') else None

    candidatos: list[tuple[int, Path]] = []
    for caminho in pasta.glob('*.pdf'):
        try:
            if caminho.is_symlink():
                continue
            info = caminho.stat()
            if not caminho.is_file() or not (0 < info.st_size <= MAX_BYTES):
                continue
            candidatos.append((info.st_mtime_ns, caminho))
        except OSError:
            continue
    candidatos.sort(key=lambda item: item[0], reverse=True)

    for _, caminho in candidatos:
        try:
            conteudo = caminho.read_bytes()
            if not (0 < len(conteudo) <= MAX_BYTES):
                continue
            leitura = ler_pdf(conteudo)
        except (ValueError, OSError):
            continue
        if (
            leitura.concessionaria_identificada
            and leitura.matriculas == {matricula}
            and fatura_corresponde_alvo(leitura, alvo_refs, alvo_vencs, permitidas)
        ):
            return caminho
    return None


def pdfs_salvos_da_matricula(
    destino: Path,
    condominio: str,
    matricula: str,
) -> list[dict]:
    """Lista os PDFs já salvos na pasta do condomínio para a matrícula informada."""
    matricula = normalizar_matricula(matricula)
    raiz = destino.resolve()
    pasta = (raiz / _nome_pasta_condominio(condominio)).resolve()
    if not pasta.is_dir() or pasta.parent != raiz:
        return []

    padrao_mat = re.compile(rf'(?<!\d){re.escape(matricula)}(?!\d)')
    encontrados: list[dict] = []
    for caminho in sorted(pasta.glob('*.pdf')):
        try:
            if caminho.is_symlink():
                continue
            info = caminho.stat()
            if not caminho.is_file() or not (0 < info.st_size <= MAX_BYTES):
                continue
        except OSError:
            continue

        meta = extrair_metadados_arquivo(caminho)
        comp = meta.get('competencia')
        venc = meta.get('vencimento')
        confirmada = bool(padrao_mat.search(caminho.name))
        if not confirmada or (comp is None and venc is None):
            try:
                leitura = ler_pdf(caminho.read_bytes())
            except (ValueError, OSError):
                continue
            if not (leitura.concessionaria_identificada and leitura.matriculas == {matricula}):
                continue
            comp = comp or leitura.competencia
            venc = venc or leitura.vencimento
        encontrados.append({
            'caminho': caminho,
            'competencia': comp,
            'vencimento': venc,
        })
    return encontrados


def encontrar_pdf_ja_salvo(salvos_pasta: list[dict], resumo_card: dict) -> Path | None:
    """Retorna o Path do PDF já salvo na pasta que corresponde ao cartão do portal, se existir."""
    if not salvos_pasta or not resumo_card:
        return None
    card_ref = resumo_card.get('referencia')
    card_venc = resumo_card.get('vencimento')
    if not card_ref and not card_venc:
        return None

    vencs_candidatos: set[str] = set()
    if card_venc:
        vencs_candidatos.add(card_venc)
        # Trata também eventual data invertida MM/DD/YYYY (ex.: 2027-10-01 <-> 2027-01-10)
        partes = card_venc.split('-')
        if len(partes) == 3:
            ano_s, mes_s, dia_s = partes
            try:
                vencs_candidatos.add(date(int(ano_s), int(dia_s), int(mes_s)).isoformat())
            except ValueError:
                pass

    for item in salvos_pasta:
        item_comp = item.get('competencia')
        item_venc = item.get('vencimento')
        if vencs_candidatos and item_venc and item_venc in vencs_candidatos:
            if not card_ref or not item_comp or item_comp == card_ref:
                return item['caminho']
        elif card_ref and not card_venc and item_comp == card_ref:
            return item['caminho']
    return None


def _gravar_atomico(arquivo: Path, conteudo: bytes) -> None:
    with NamedTemporaryFile(dir=arquivo.parent, suffix='.tmp', delete=False) as temporario:
        caminho_temporario = Path(temporario.name)
    try:
        caminho_temporario.write_bytes(conteudo)
        os.replace(caminho_temporario, arquivo)
    finally:
        caminho_temporario.unlink(missing_ok=True)


def salvar_pdf(origem: Path, destino: Path, condominio: str, matricula: str) -> Path:
    matricula = normalizar_matricula(matricula)
    nome, pasta = pasta_condominio(destino, condominio)
    with origem.open('rb') as entrada:
        conteudo = entrada.read(MAX_BYTES + 1)
    if len(conteudo) > MAX_BYTES:
        raise ValueError('A fatura ultrapassa o limite de 15 MB.')
    leitura = ler_pdf(conteudo)
    if not leitura.concessionaria_identificada:
        raise ValueError('A Águas do Rio não foi identificada no texto do PDF. Confira o arquivo manualmente.')
    if leitura.matriculas != {matricula}:
        raise ValueError('O PDF não confirma a matrícula informada. Confira o documento manualmente.')

    ref_parte = f'REF {leitura.competencia[5:7]}-{leitura.competencia[:4]}' if leitura.competencia else None
    venc_parte = (
        f'VENC {leitura.vencimento[8:10]}-{leitura.vencimento[5:7]}-{leitura.vencimento[:4]}'
        if leitura.vencimento
        else None
    )
    if ref_parte or venc_parte:
        base_nome = ' - '.join([nome, *[p for p in (ref_parte, venc_parte) if p], matricula])
    else:
        base_nome = f'{nome} - sem-referencia - {matricula}'
    indice = 1
    while True:
        sufixo = '' if indice == 1 else f' ({indice})'
        candidato = pasta / f'{base_nome}{sufixo}.pdf'
        if not candidato.exists():
            _gravar_atomico(candidato, conteudo)
            return candidato
        if candidato.is_file():
            with candidato.open('rb') as existente:
                if existente.read(MAX_BYTES + 1) == conteudo:
                    return candidato
        indice += 1


def salvar_txt_em_dia(
    destino: Path,
    condominio: str,
    matricula: str,
    detalhe: str = 'Sem faturas em aberto.',
    *,
    hoje: date | None = None,
    instante: datetime | None = None,
    referencia_alvo: str | None = None,
    ultima_paga: str | None = None,
) -> Path:
    matricula = normalizar_matricula(matricula)
    condominio_limpo = ' '.join(condominio.split())
    nome, pasta = pasta_condominio(destino, condominio_limpo)
    agora = instante or datetime.now()
    base = hoje or agora.date()
    referencia_atual = base.strftime('%m-%Y')
    janela = formatar_janela_referencias(referencias_permitidas(base))
    detalhe_limpo = ' '.join(detalhe.split()) or 'Sem faturas em aberto.'
    linhas = [
        'Sinai Connect - Comprovante de consulta (Faturas em dia)',
        f'Condomínio: {condominio_limpo}',
        f'Matrícula: {matricula}',
        'Situação: Faturas em dia',
        f'Detalhe: {detalhe_limpo}',
    ]
    if referencia_alvo:
        linhas.append(f'Referência alvo: {referencia_alvo}')
    if ultima_paga:
        linhas.append(f'Última paga (Superlógica): {ultima_paga}')
    linhas.extend([
        f'Período verificado: {janela}',
        f'Consultado em: {agora.strftime("%d/%m/%Y %H:%M:%S")}',
    ])
    conteudo = ('\n'.join(linhas) + '\n').encode('utf-8')
    arquivo = pasta / f'{nome} - {referencia_atual} - {matricula} - EM DIA.txt'
    _gravar_atomico(arquivo, conteudo)
    return arquivo


_RE_MES_ARQUIVO = re.compile(r'^(?:19|20)[0-9]{2}-(?:0[1-9]|1[0-2])$')
_RE_REF_NOME = re.compile(r'\bREF\s+(0[1-9]|1[0-2])-((?:19|20)\d{2})\b', re.IGNORECASE)
_RE_VENC_NOME = re.compile(
    r'\bVENC\s+(0[1-9]|[12]\d|3[01])-(0[1-9]|1[0-2])-((?:19|20)\d{2})\b',
    re.IGNORECASE,
)
_RE_LEGADO_ISO = re.compile(r' - ((?:19|20)\d{2})-(0[1-9]|1[0-2]) - ')
_RE_LEGADO_BR = re.compile(r' - (0[1-9]|1[0-2])-((?:19|20)\d{2}) - ')
_RE_MAT_PDF = re.compile(r'\s-\s(\d{3,15})(?:\s*\(\d+\))?\.pdf$', re.IGNORECASE)
_RE_TXT_EM_DIA = re.compile(
    r' - (0[1-9]|1[0-2])-((?:19|20)\d{2}) - (\d{3,15}) - EM DIA\.txt$',
    re.IGNORECASE,
)


def extrair_metadados_arquivo(caminho: Path) -> dict:
    """Extrai tipo, competência, vencimento e matrícula de um PDF ou TXT salvo."""
    sufixo = caminho.suffix.lower()
    nome = caminho.name

    if sufixo == '.txt':
        competencia = None
        matricula = None
        m = _RE_TXT_EM_DIA.search(nome)
        if m:
            competencia = f'{m.group(2)}-{m.group(1)}'
            matricula = m.group(3)
        else:
            m_leg = _RE_LEGADO_BR.search(nome) or _RE_LEGADO_ISO.search(nome)
            if m_leg:
                p1, p2 = m_leg.group(1), m_leg.group(2)
                competencia = f'{p1}-{p2}' if len(p1) == 4 else f'{p2}-{p1}'
        return {
            'tipo': 'em_dia',
            'competencia': competencia,
            'vencimento': None,
            'matricula': matricula,
        }

    if sufixo != '.pdf':
        raise ValueError(f'Extensão não suportada: {sufixo}')

    competencia = None
    vencimento = None
    matricula = None

    m_ref = _RE_REF_NOME.search(nome)
    if m_ref:
        competencia = f'{m_ref.group(2)}-{m_ref.group(1)}'
    else:
        m_iso = _RE_LEGADO_ISO.search(nome)
        if m_iso:
            competencia = f'{m_iso.group(1)}-{m_iso.group(2)}'
        else:
            m_br = _RE_LEGADO_BR.search(nome)
            if m_br:
                competencia = f'{m_br.group(2)}-{m_br.group(1)}'

    m_venc = _RE_VENC_NOME.search(nome)
    if m_venc:
        try:
            date(int(m_venc.group(3)), int(m_venc.group(2)), int(m_venc.group(1)))
            vencimento = f'{m_venc.group(3)}-{m_venc.group(2)}-{m_venc.group(1)}'
        except ValueError:
            vencimento = None

    m_mat = _RE_MAT_PDF.search(nome)
    if m_mat:
        matricula = m_mat.group(1)

    if competencia is None or vencimento is None or matricula is None:
        try:
            tamanho = caminho.stat().st_size
            if 0 < tamanho <= MAX_BYTES:
                leitura = ler_pdf(caminho.read_bytes())
                if competencia is None:
                    competencia = leitura.competencia
                if vencimento is None:
                    vencimento = leitura.vencimento
                if matricula is None and len(leitura.matriculas) == 1:
                    matricula = next(iter(leitura.matriculas))
        except (OSError, ValueError):
            pass

    return {
        'tipo': 'pdf',
        'competencia': competencia,
        'vencimento': vencimento,
        'matricula': matricula,
    }


def arquivo_eh_do_ciclo(meta: dict, mes_alvo: str) -> bool:
    """Verifica se o arquivo já pertence ao mês do ciclo alvo ou posterior."""
    comp = meta.get('competencia')
    venc = meta.get('vencimento')
    if meta.get('tipo') == 'pdf':
        if comp and comp >= mes_alvo:
            return True
        if venc and venc[:7] >= mes_alvo:
            return True
        return False
    if meta.get('tipo') == 'em_dia':
        return bool(comp and comp >= mes_alvo)
    return False


def _mover_sem_sobrescrever(origem: Path, pasta_destino: Path) -> Path:
    pasta_destino.mkdir(parents=True, exist_ok=True)
    indice = 1
    while True:
        nome_arq = origem.name if indice == 1 else f'{origem.stem} ({indice}){origem.suffix}'
        destino_final = pasta_destino / nome_arq
        if not destino_final.exists():
            shutil.move(str(origem), str(destino_final))
            return destino_final
        indice += 1


def resetar_pasta_para_mes(destino: Path, mes_alvo: str) -> dict:
    """Move arquivos de ciclos anteriores para Historico/ e preserva os do ciclo alvo."""
    if not _RE_MES_ARQUIVO.fullmatch(mes_alvo):
        raise ValueError('Informe o mês alvo no formato AAAA-MM.')

    if not destino.exists():
        return {'mes': mes_alvo, 'arquivados': 0, 'mantidos': [], 'erros': []}

    raiz = destino.resolve()
    arquivados = 0
    mantidos: list[dict] = []
    erros: list[str] = []

    for pasta in sorted(raiz.iterdir(), key=lambda p: p.name.lower()):
        if not pasta.is_dir() or pasta.is_symlink() or pasta.name.lower() == 'historico':
            continue
        for caminho in sorted(pasta.iterdir(), key=lambda p: p.name.lower()):
            if not caminho.is_file() or caminho.is_symlink():
                continue
            if caminho.suffix.lower() not in {'.pdf', '.txt'}:
                continue
            try:
                meta = extrair_metadados_arquivo(caminho)
                if arquivo_eh_do_ciclo(meta, mes_alvo):
                    mantidos.append({
                        'matricula': meta['matricula'],
                        'condominio': pasta.name,
                        'arquivo': caminho.relative_to(raiz).as_posix(),
                        'tipo': meta['tipo'],
                        'competencia': meta['competencia'],
                        'vencimento': meta['vencimento'],
                    })
                else:
                    comp = meta.get('competencia')
                    venc = meta.get('vencimento')
                    submes = comp or (venc[:7] if venc else 'anteriores')
                    _mover_sem_sobrescrever(caminho, pasta / 'Historico' / submes)
                    arquivados += 1
            except (OSError, ValueError) as erro:
                erros.append(f'{caminho.name}: {erro}')

    return {
        'mes': mes_alvo,
        'arquivados': arquivados,
        'mantidos': mantidos,
        'erros': erros,
    }
