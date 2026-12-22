"""Motor local de Operação Automática do Sinai Connect.

Gerencia conciliação somente leitura com o Superlógica (agrupada por condomínio),
fila persistente em SQLite com pausar/retomar/cancelar, autoajustes seguros,
memória operacional por matrícula e geração de relatórios HTML e CSV.

Nunca escreve nem anexa arquivos automaticamente no Superlógica.
"""
from __future__ import annotations

import csv
import html
import io
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Event, Lock
from time import sleep
from typing import Callable
from uuid import uuid4

from sinai.arquivo import (
    extrair_metadados_arquivo,
    pdfs_salvos_da_matricula,
    salvar_txt_em_dia,
)
from sinai.faturas import (
    formatar_mes_br,
    formatar_resumo_fatura,
    ler_pdf,
    proximo_mes,
    referencias_permitidas,
)
from sinai.sessao_portal import CapturaPendente, SemFaturas


ESTADOS_TAREFA = (
    'pago',
    'anexado',
    'baixado_validado',
    'aguardando_anexo',
    'nao_localizado',
    'em_dia_confirmado',
    'divergencia',
    'falha_consulta',
    'autenticacao_necessaria',
)

ROTULOS_ESTADO = {
    'pago': 'Pago',
    'anexado': 'Anexado no Superlógica',
    'baixado_validado': 'Baixado e validado',
    'aguardando_anexo': 'Aguardando anexo',
    'nao_localizado': 'Não localizado',
    'em_dia_confirmado': 'Em dia confirmado',
    'divergencia': 'Divergência',
    'falha_consulta': 'Falha de consulta',
    'autenticacao_necessaria': 'Autenticação necessária',
}

ESTADOS_FINAIS = {
    'pago',
    'anexado',
    'baixado_validado',
    'em_dia_confirmado',
    'divergencia',
    'nao_localizado',
}

CONFIG_PADRAO = {
    'agendamento_ativo': False,
    'horarios': ['08:30', '14:00'],
    'lote_inicial': 5,
    'lote_max': 15,
    'navegadores': 1,
    'max_tentativas': 2,
    'espera_base_seg': 2.0,
    'piloto_max_matriculas': 3,
    'piloto_aprovado': False,
}

_CHAVE_CONFIG = 'operacao_config'
_PADRAO_HORARIO = re.compile(r'^(?:[01]\d|2[0-3]):[0-5]\d$')
_PADRAO_VALOR_NUM = re.compile(r'([0-9]{1,3}(?:\.[0-9]{3})*,[0-9]{2}|[0-9]+\.[0-9]{2})')


def _agora_iso() -> str:
    return datetime.now(UTC).isoformat(timespec='seconds')


def _normalizar_valor_float(valor: str | float | int | None) -> float | None:
    if valor is None:
        return None
    if isinstance(valor, (int, float)):
        return round(float(valor), 2)
    texto = str(valor).strip()
    if not texto:
        return None
    m = _PADRAO_VALOR_NUM.search(texto)
    if not m:
        return None
    bruto = m.group(1)
    if ',' in bruto:
        bruto = bruto.replace('.', '').replace(',', '.')
    try:
        return round(float(bruto), 2)
    except ValueError:
        return None


def _formatar_valor_brl(valor: str | float | int | None) -> str | None:
    num = _normalizar_valor_float(valor)
    if num is None:
        return str(valor).strip() if valor else None
    formatado = f'{num:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
    return f'R$ {formatado}'


def garantir_tabelas_operacao(banco: sqlite3.Connection) -> None:
    """Migração não destrutiva das tabelas da Operação Automática."""
    banco.execute(
        '''CREATE TABLE IF NOT EXISTS operacao_rodadas (
            id TEXT PRIMARY KEY,
            modo TEXT NOT NULL,
            status TEXT NOT NULL,
            mes_referencia TEXT NOT NULL,
            limite_lote INTEGER NOT NULL DEFAULT 5,
            navegadores INTEGER NOT NULL DEFAULT 1,
            total_tarefas INTEGER NOT NULL DEFAULT 0,
            concluidas INTEGER NOT NULL DEFAULT 0,
            criada_em TEXT NOT NULL,
            iniciada_em TEXT,
            atualizada_em TEXT NOT NULL,
            finalizada_em TEXT,
            motivo_pausa TEXT,
            relatorio_html TEXT,
            relatorio_csv TEXT
        )'''
    )
    banco.execute(
        '''CREATE TABLE IF NOT EXISTS operacao_tarefas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rodada_id TEXT NOT NULL REFERENCES operacao_rodadas(id) ON DELETE CASCADE,
            chave_tarefa TEXT NOT NULL,
            id_condominio TEXT,
            condominio TEXT NOT NULL,
            matricula TEXT NOT NULL,
            despesa_id TEXT,
            ultima_ref_paga TEXT,
            ultima_ref_anexada TEXT,
            anexo_status TEXT NOT NULL DEFAULT 'desconhecido',
            referencia_esperada TEXT,
            vencimento_esperado TEXT,
            valor_esperado TEXT,
            status TEXT NOT NULL,
            motivo TEXT NOT NULL DEFAULT '',
            tentativas INTEGER NOT NULL DEFAULT 0,
            max_tentativas INTEGER NOT NULL DEFAULT 2,
            proxima_tentativa_em TEXT,
            caminho_local TEXT,
            referencia_pdf TEXT,
            vencimento_pdf TEXT,
            valor_portal TEXT,
            atualizada_em TEXT NOT NULL,
            UNIQUE(rodada_id, chave_tarefa)
        )'''
    )
    banco.execute(
        'CREATE INDEX IF NOT EXISTS idx_operacao_tarefas_rodada ON operacao_tarefas (rodada_id, status)'
    )
    banco.execute(
        '''CREATE TABLE IF NOT EXISTS operacao_memoria (
            matricula TEXT PRIMARY KEY,
            sucessos INTEGER NOT NULL DEFAULT 0,
            falhas INTEGER NOT NULL DEFAULT 0,
            falhas_consecutivas INTEGER NOT NULL DEFAULT 0,
            ultima_estrategia TEXT,
            ultimo_status TEXT,
            ultimo_erro TEXT,
            atualizada_em TEXT NOT NULL
        )'''
    )
    banco.execute(
        '''CREATE TABLE IF NOT EXISTS operacao_eventos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rodada_id TEXT,
            tipo TEXT NOT NULL,
            detalhe TEXT NOT NULL,
            criado_em TEXT NOT NULL
        )'''
    )
    banco.execute(
        'CREATE INDEX IF NOT EXISTS idx_operacao_eventos_rodada ON operacao_eventos (rodada_id, id DESC)'
    )


def carregar_config_operacao(conectar_fn: Callable[[], sqlite3.Connection]) -> dict:
    cfg = dict(CONFIG_PADRAO)
    with closing(conectar_fn()) as banco:
        linha = banco.execute(
            'SELECT valor FROM configuracoes WHERE chave = ?', (_CHAVE_CONFIG,)
        ).fetchone()
    if linha and linha['valor']:
        try:
            salva = json.loads(linha['valor'])
            if isinstance(salva, dict):
                cfg.update(salva)
        except ValueError:
            pass
    return normalizar_config_operacao(cfg)


def normalizar_config_operacao(dados: dict) -> dict:
    horarios_raw = dados.get('horarios')
    horarios: list[str] = []
    if isinstance(horarios_raw, list):
        for item in horarios_raw:
            h = str(item).strip()
            if _PADRAO_HORARIO.fullmatch(h) and h not in horarios:
                horarios.append(h)
    if not horarios:
        horarios = list(CONFIG_PADRAO['horarios'])

    lote_inicial = max(1, min(50, int(dados.get('lote_inicial', CONFIG_PADRAO['lote_inicial']))))
    lote_max = max(lote_inicial, min(100, int(dados.get('lote_max', CONFIG_PADRAO['lote_max']))))
    navegadores = max(1, min(3, int(dados.get('navegadores', CONFIG_PADRAO['navegadores']))))
    max_tentativas = max(1, min(5, int(dados.get('max_tentativas', CONFIG_PADRAO['max_tentativas']))))
    espera_base = max(0.2, min(30.0, float(dados.get('espera_base_seg', CONFIG_PADRAO['espera_base_seg']))))
    piloto_max = max(1, min(3, int(dados.get('piloto_max_matriculas', 3))))
    piloto_aprovado = bool(dados.get('piloto_aprovado', False))
    agendamento_ativo = bool(dados.get('agendamento_ativo', False)) and piloto_aprovado
    return {
        'agendamento_ativo': agendamento_ativo,
        'horarios': horarios[:6],
        'lote_inicial': lote_inicial,
        'lote_max': lote_max,
        'navegadores': navegadores,
        'max_tentativas': max_tentativas,
        'espera_base_seg': round(espera_base, 2),
        'piloto_max_matriculas': piloto_max,
        'piloto_aprovado': piloto_aprovado,
    }


def salvar_config_operacao(conectar_fn: Callable[[], sqlite3.Connection], atualizacao: dict) -> dict:
    atual = carregar_config_operacao(conectar_fn)
    atual.update(atualizacao)
    normalizada = normalizar_config_operacao(atual)
    with closing(conectar_fn()) as banco, banco:
        banco.execute(
            '''INSERT INTO configuracoes (chave, valor) VALUES (?, ?)
            ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor''',
            (_CHAVE_CONFIG, json.dumps(normalizada, ensure_ascii=False)),
        )
    return normalizada


def registrar_evento(
    conectar_fn: Callable[[], sqlite3.Connection],
    tipo: str,
    detalhe: str,
    *,
    rodada_id: str | None = None,
) -> None:
    with closing(conectar_fn()) as banco, banco:
        banco.execute(
            'INSERT INTO operacao_eventos (rodada_id, tipo, detalhe, criado_em) VALUES (?, ?, ?, ?)',
            (rodada_id, tipo, detalhe[:500], _agora_iso()),
        )


def _mes_despesa(item: dict) -> tuple[str | None, str | None]:
    refs_txt = item.get('referencias_texto') or []
    comp = (
        refs_txt[-1]
        if refs_txt
        else (
            item['competencia'][:7]
            if item.get('competencia')
            else (item['vencimento'][:7] if item.get('vencimento') else None)
        )
    )
    venc = item['vencimento'][:7] if item.get('vencimento') else None
    return comp, venc


def _despesa_corresponde_matricula(item: dict, matricula: str, *, unica_matricula: bool) -> bool:
    mats = item.get('matriculas') or []
    if mats:
        return matricula in mats
    return unica_matricula


def conciliar_condominio_somente_leitura(
    cliente,
    id_condominio: int,
    matriculas_condominio: list[dict],
    *,
    mes_alvo: str,
    hoje: date | None = None,
    max_paginas: int = 8,
) -> dict[str, dict]:
    """Consulta despesas de um condomínio uma única vez (somente leitura) e concilia suas matrículas.

    Separa última referência paga de última referência anexada e nunca assume
    ausência de retorno ou erro como ausência de anexo ou quitação.
    """
    base = hoje or date.today()
    inicio = base - timedelta(days=180)
    fim = base + timedelta(days=75)
    unica_matricula = len(matriculas_condominio) == 1

    despesas_agua: list[dict] = []
    consulta_falhou = False
    motivo_falha = ''
    if cliente is None:
        consulta_falhou = True
        motivo_falha = 'Superlógica não conectado.'
    else:
        for pagina in range(1, max_paginas + 1):
            try:
                lote = cliente.despesas(id_condominio, inicio, fim, pagina)
            except Exception as erro:
                consulta_falhou = True
                motivo_falha = f'Falha ao consultar despesas no Superlógica ({type(erro).__name__}).'
                break
            itens = lote.get('despesas') or []
            for item in itens:
                if item.get('eh_agua'):
                    despesas_agua.append(item)
            if not lote.get('tem_proxima') or not itens:
                break

    resultado: dict[str, dict] = {}
    for reg in matriculas_condominio:
        mat = reg['matricula']
        if consulta_falhou:
            resultado[mat] = {
                'despesa_id': None,
                'ultima_ref_paga': None,
                'ultimo_venc_pago': None,
                'ultima_ref_anexada': None,
                'anexo_status': 'desconhecido',
                'referencia_esperada': mes_alvo,
                'vencimento_esperado': None,
                'valor_esperado': None,
                'liquidada_no_mes': False,
                'motivo_conciliacao': motivo_falha,
            }
            continue

        relacionadas = [
            d for d in despesas_agua
            if _despesa_corresponde_matricula(d, mat, unica_matricula=unica_matricula)
        ]
        if not relacionadas:
            resultado[mat] = {
                'despesa_id': None,
                'ultima_ref_paga': None,
                'ultimo_venc_pago': None,
                'ultima_ref_anexada': None,
                'anexo_status': 'desconhecido',
                'referencia_esperada': mes_alvo,
                'vencimento_esperado': None,
                'valor_esperado': None,
                'liquidada_no_mes': False,
                'motivo_conciliacao': 'Nenhuma despesa de água retornada pelo Superlógica na janela; anexo desconhecido.',
            }
            continue

        pagas: list[tuple[str, str | None, str | None, dict]] = []
        anexadas: list[tuple[str, dict]] = []
        for item in relacionadas:
            comp, venc = _mes_despesa(item)
            if item.get('liquidada'):
                chave_ord = comp or venc or (item.get('data_liquidacao') or '')[:7]
                if chave_ord:
                    pagas.append((chave_ord, comp, venc, item))
            if item.get('tem_anexo') is True:
                chave_anx = comp or venc
                if chave_anx:
                    anexadas.append((chave_anx, item))

        ultima_ref_paga = None
        ultimo_venc_pago = None
        if pagas:
            pagas.sort(key=lambda t: (t[0], t[3].get('data_liquidacao') or ''))
            _, comp_paga, venc_pago, _ = pagas[-1]
            ultima_ref_paga = comp_paga or venc_pago
            ultimo_venc_pago = venc_pago or comp_paga

        ultima_ref_anexada = None
        if anexadas:
            anexadas.sort(key=lambda t: t[0])
            ultima_ref_anexada = anexadas[-1][0]

        ref_esperada = proximo_mes(ultima_ref_paga) if ultima_ref_paga else mes_alvo
        venc_alvo_mes = proximo_mes(ultimo_venc_pago) if ultimo_venc_pago else mes_alvo
        meses_candidatos = {ref_esperada, venc_alvo_mes, mes_alvo}

        despesa_alvo = None
        for item in sorted(
            relacionadas,
            key=lambda d: (d.get('vencimento') or '', d.get('competencia') or ''),
            reverse=True,
        ):
            comp, venc = _mes_despesa(item)
            if (comp and comp in meses_candidatos) or (venc and venc in meses_candidatos):
                despesa_alvo = item
                break

        if despesa_alvo is not None:
            tem_anexo = despesa_alvo.get('tem_anexo')
            if tem_anexo is True:
                anexo_status = 'anexado'
            elif tem_anexo is False:
                anexo_status = 'sem_anexo'
            else:
                anexo_status = 'desconhecido'
            liquidada_no_mes = bool(despesa_alvo.get('liquidada'))
            despesa_id = despesa_alvo.get('id')
            vencimento_esperado = despesa_alvo.get('vencimento')
            valor_esperado = _formatar_valor_brl(despesa_alvo.get('valor'))
        else:
            anexo_status = 'desconhecido'
            liquidada_no_mes = False
            despesa_id = None
            vencimento_esperado = None
            valor_esperado = None

        resultado[mat] = {
            'despesa_id': despesa_id,
            'ultima_ref_paga': ultima_ref_paga,
            'ultimo_venc_pago': ultimo_venc_pago,
            'ultima_ref_anexada': ultima_ref_anexada,
            'anexo_status': anexo_status,
            'referencia_esperada': ref_esperada,
            'vencimento_esperado': vencimento_esperado,
            'valor_esperado': valor_esperado,
            'liquidada_no_mes': liquidada_no_mes,
            'motivo_conciliacao': '',
        }
    return resultado


def chave_estavel_tarefa(matricula: str, referencia_esperada: str | None, despesa_id: str | None) -> str:
    ref_limpa = (referencia_esperada or 'sem_ref').strip()
    desp_limpa = (despesa_id or 'sem_despesa').strip()
    return f'{matricula}:{ref_limpa}:{desp_limpa}'


def criar_planejamento(
    conectar_fn: Callable[[], sqlite3.Connection],
    *,
    superlogica_cliente,
    destino_faturas: Path,
    mes_referencia: str | None = None,
    matriculas_filtro: list[str] | None = None,
    modo: str = 'planejamento',
    limite_lote: int | None = None,
    navegadores: int | None = None,
    hoje: date | None = None,
) -> dict:
    """Planeja a rodada em modo somente leitura, agrupando consultas por condomínio."""
    base = hoje or date.today()
    mes_ref = mes_referencia or f'{base.year:04d}-{base.month:02d}'
    cfg = carregar_config_operacao(conectar_fn)
    lote_cfg = max(1, min(100, int(limite_lote or cfg['lote_inicial'])))
    nav_cfg = max(1, min(3, int(navegadores or cfg['navegadores'])))
    max_tent = cfg['max_tentativas']

    with closing(conectar_fn()) as banco:
        linhas = banco.execute(
            '''SELECT m.matricula, m.condominio, v.id_condominio
            FROM matriculas m
            LEFT JOIN vinculos_superlogica v ON v.matricula = m.matricula
            ORDER BY m.condominio COLLATE NOCASE, m.matricula'''
        ).fetchall()

    registros = [dict(linha) for linha in linhas]
    if matriculas_filtro:
        conjunto = set(matriculas_filtro)
        registros = [r for r in registros if r['matricula'] in conjunto]
    if modo == 'piloto':
        registros = registros[: cfg['piloto_max_matriculas']]

    por_condominio: dict[str, list[dict]] = {}
    sem_vinculo: list[dict] = []
    for reg in registros:
        id_c = reg.get('id_condominio')
        if id_c and str(id_c).isdigit():
            por_condominio.setdefault(str(id_c), []).append(reg)
        else:
            sem_vinculo.append(reg)

    conciliado: dict[str, dict] = {}
    for id_cond_str, regs_condo in por_condominio.items():
        conciliado.update(
            conciliar_condominio_somente_leitura(
                superlogica_cliente,
                int(id_cond_str),
                regs_condo,
                mes_alvo=mes_ref,
                hoje=base,
            )
        )
    for reg in sem_vinculo:
        conciliado[reg['matricula']] = {
            'despesa_id': None,
            'ultima_ref_paga': None,
            'ultimo_venc_pago': None,
            'ultima_ref_anexada': None,
            'anexo_status': 'desconhecido',
            'referencia_esperada': mes_ref,
            'vencimento_esperado': None,
            'valor_esperado': None,
            'liquidada_no_mes': False,
            'motivo_conciliacao': 'Matrícula sem vínculo no Superlógica; usará janela de fallback.',
        }

    raiz = destino_faturas.resolve()
    agora = _agora_iso()
    rodada_id = uuid4().hex
    tarefas_criar: list[dict] = []

    for reg in registros:
        mat = reg['matricula']
        condo = reg['condominio']
        info = conciliado[mat]
        ref_esp = info['referencia_esperada'] or mes_ref
        venc_esp = info['vencimento_esperado']
        val_esp = info['valor_esperado']

        pdfs_existentes = pdfs_salvos_da_matricula(destino_faturas, condo, mat)
        pdf_match = None
        for pdf_info in pdfs_existentes:
            comp_p = pdf_info.get('competencia')
            venc_p = pdf_info.get('vencimento')
            if (comp_p and comp_p == ref_esp) or (venc_esp and venc_p and venc_p == venc_esp):
                pdf_match = pdf_info
                break

        caminho_rel = None
        ref_pdf = None
        venc_pdf = None
        if pdf_match is not None:
            caminho_rel = pdf_match['caminho'].resolve().relative_to(raiz).as_posix()
            ref_pdf = pdf_match.get('competencia')
            venc_pdf = pdf_match.get('vencimento')

        anexo_status = info['anexo_status']
        if info['liquidada_no_mes'] and anexo_status == 'anexado':
            status = 'pago'
            motivo = f'Despesa já liquidada e anexada no Superlógica ({formatar_mes_br(ref_esp)}).'
        elif anexo_status == 'anexado':
            status = 'anexado'
            motivo = f'Despesa já possui anexo no Superlógica ({formatar_mes_br(ref_esp)}).'
        elif pdf_match is not None:
            status = 'baixado_validado'
            motivo = 'PDF validado já presente na pasta do condomínio (pronto para anexação).'
        else:
            status = 'aguardando_anexo'
            if anexo_status == 'desconhecido' and info['motivo_conciliacao']:
                motivo = f"Aguardando consulta no portal. {info['motivo_conciliacao']}"
            elif anexo_status == 'desconhecido':
                motivo = 'Status de anexo não confirmado na API; programado para conferência no portal.'
            else:
                motivo = f'Sem anexo no Superlógica para {formatar_mes_br(ref_esp)}; programado para captura.'

        tarefas_criar.append({
            'rodada_id': rodada_id,
            'chave_tarefa': chave_estavel_tarefa(mat, ref_esp, info['despesa_id']),
            'id_condominio': reg.get('id_condominio'),
            'condominio': condo,
            'matricula': mat,
            'despesa_id': info['despesa_id'],
            'ultima_ref_paga': info['ultima_ref_paga'],
            'ultima_ref_anexada': info['ultima_ref_anexada'],
            'anexo_status': anexo_status,
            'referencia_esperada': ref_esp,
            'vencimento_esperado': venc_esp,
            'valor_esperado': val_esp,
            'status': status,
            'motivo': motivo,
            'tentativas': 0,
            'max_tentativas': max_tent,
            'caminho_local': caminho_rel,
            'referencia_pdf': ref_pdf,
            'vencimento_pdf': venc_pdf,
            'valor_portal': None,
            'atualizada_em': agora,
        })

    concluidas_iniciais = sum(1 for t in tarefas_criar if t['status'] in ESTADOS_FINAIS)
    with closing(conectar_fn()) as banco, banco:
        banco.execute(
            '''INSERT INTO operacao_rodadas
            (id, modo, status, mes_referencia, limite_lote, navegadores, total_tarefas, concluidas, criada_em, atualizada_em)
            VALUES (?, ?, 'planejada', ?, ?, ?, ?, ?, ?, ?)''',
            (
                rodada_id,
                modo,
                mes_ref,
                lote_cfg,
                nav_cfg,
                len(tarefas_criar),
                concluidas_iniciais,
                agora,
                agora,
            ),
        )
        for t in tarefas_criar:
            banco.execute(
                '''INSERT INTO operacao_tarefas
                (rodada_id, chave_tarefa, id_condominio, condominio, matricula, despesa_id,
                 ultima_ref_paga, ultima_ref_anexada, anexo_status, referencia_esperada,
                 vencimento_esperado, valor_esperado, status, motivo, tentativas, max_tentativas,
                 caminho_local, referencia_pdf, vencimento_pdf, valor_portal, atualizada_em)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                (
                    t['rodada_id'], t['chave_tarefa'], t['id_condominio'], t['condominio'],
                    t['matricula'], t['despesa_id'], t['ultima_ref_paga'], t['ultima_ref_anexada'],
                    t['anexo_status'], t['referencia_esperada'], t['vencimento_esperado'],
                    t['valor_esperado'], t['status'], t['motivo'], t['tentativas'],
                    t['max_tentativas'], t['caminho_local'], t['referencia_pdf'],
                    t['vencimento_pdf'], t['valor_portal'], t['atualizada_em'],
                ),
            )

    registrar_evento(
        conectar_fn,
        'planejamento',
        f'Planejamento ({modo}) criado para {formatar_mes_br(mes_ref)}: {len(tarefas_criar)} matrícula(s), '
        f'{len(por_condominio)} condomínio(s) consultado(s) em lote no Superlógica.',
        rodada_id=rodada_id,
    )
    return obter_rodada(conectar_fn, rodada_id)


def gerar_relatorios_rodada(
    conectar_fn: Callable[[], sqlite3.Connection],
    rodada_id: str,
    pasta_relatorios: Path,
) -> tuple[Path, Path]:
    """Gera relatório HTML e CSV da rodada (sem qualquer credencial)."""
    rodada = obter_rodada(conectar_fn, rodada_id)
    if rodada is None:
        raise ValueError('Rodada não encontrada.')
    pasta_relatorios.mkdir(parents=True, exist_ok=True)
    caminho_csv = pasta_relatorios / f'operacao_{rodada_id[:12]}.csv'
    caminho_html = pasta_relatorios / f'operacao_{rodada_id[:12]}.html'

    colunas = [
        'condominio', 'matricula', 'despesa_id', 'ultima_ref_paga', 'ultima_ref_anexada',
        'referencia', 'vencimento', 'valor', 'status', 'motivo', 'tentativas', 'caminho_local',
    ]
    buf_csv = io.StringIO()
    escritor = csv.DictWriter(buf_csv, fieldnames=colunas, delimiter=';')
    escritor.writeheader()
    for t in rodada['tarefas']:
        escritor.writerow({
            'condominio': t['condominio'],
            'matricula': t['matricula'],
            'despesa_id': t.get('despesa_id') or '',
            'ultima_ref_paga': t.get('ultima_ref_paga') or '',
            'ultima_ref_anexada': t.get('ultima_ref_anexada') or '',
            'referencia': t.get('referencia_pdf') or t.get('referencia_esperada') or '',
            'vencimento': t.get('vencimento_pdf') or t.get('vencimento_esperado') or '',
            'valor': t.get('valor_portal') or t.get('valor_esperado') or '',
            'status': t['status'],
            'motivo': t.get('motivo') or '',
            'tentativas': t.get('tentativas') or 0,
            'caminho_local': t.get('caminho_local') or '',
        })
    caminho_csv.write_text(buf_csv.getvalue(), encoding='utf-8-sig')

    contagem = rodada['resumo_estados']
    validados = [t for t in rodada['tarefas'] if t['status'] == 'baixado_validado']
    revisao = [
        t for t in rodada['tarefas']
        if t['status'] in {'divergencia', 'falha_consulta', 'nao_localizado', 'autenticacao_necessaria'}
    ]

    def _linhas_html(lista: list[dict]) -> str:
        if not lista:
            return '<tr><td colspan="10">Nenhum registro nesta seção.</td></tr>'
        out = []
        for t in lista:
            ref = t.get('referencia_pdf') or t.get('referencia_esperada') or '-'
            venc = t.get('vencimento_pdf') or t.get('vencimento_esperado') or '-'
            val = t.get('valor_portal') or t.get('valor_esperado') or '-'
            st = t['status']
            rot = ROTULOS_ESTADO.get(st, st)
            out.append(
                '<tr>'
                f'<td>{html.escape(t["condominio"])}</td>'
                f'<td><code>{html.escape(t["matricula"])}</code></td>'
                f'<td>{html.escape(t.get("despesa_id") or "-")}</td>'
                f'<td>{html.escape(ref)}</td>'
                f'<td>{html.escape(venc)}</td>'
                f'<td>{html.escape(val)}</td>'
                f'<td><span class="st st-{html.escape(st)}">{html.escape(rot)}</span></td>'
                f'<td>{html.escape(t.get("motivo") or "")}</td>'
                f'<td>{int(t.get("tentativas") or 0)}</td>'
                f'<td><code>{html.escape(t.get("caminho_local") or "-")}</code></td>'
                '</tr>'
            )
        return '\n'.join(out)

    cards = '\n'.join(
        f'<div class="card"><span>{html.escape(ROTULOS_ESTADO.get(st, st))}</span>'
        f'<strong>{int(contagem.get(st, 0))}</strong></div>'
        for st in ESTADOS_TAREFA
    )
    doc_html = f'''<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <title>Relatório Operação Automática · {html.escape(rodada["mes_referencia"])}</title>
  <style>
    body {{ font-family: "Segoe UI", Arial, sans-serif; margin: 24px; color: #16221e; background: #f5f7f6; }}
    h1, h2 {{ margin: 0 0 10px; }}
    .meta {{ color: #4b5d56; margin-bottom: 18px; font-size: 0.92rem; }}
    .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin-bottom: 22px; }}
    .card {{ background: #fff; border: 1px solid #d5dfda; border-radius: 8px; padding: 12px; }}
    .card span {{ display: block; font-size: 0.78rem; color: #54665f; text-transform: uppercase; }}
    .card strong {{ font-size: 1.4rem; }}
    table {{ width: 100%; border-collapse: collapse; background: #fff; margin-bottom: 24px; font-size: 0.88rem; }}
    th, td {{ border: 1px solid #dbe3df; padding: 8px 10px; text-align: left; vertical-align: top; }}
    th {{ background: #eaf1ee; }}
    .st {{ display: inline-block; padding: 2px 8px; border-radius: 99px; font-weight: 600; font-size: 0.78rem; }}
    .st-baixado_validado, .st-pago, .st-anexado, .st-em_dia_confirmado {{ background: #dff4ea; color: #0f5c3a; }}
    .st-divergencia, .st-falha_consulta, .st-autenticacao_necessaria {{ background: #fde6e4; color: #9c1f1a; }}
    .st-aguardando_anexo, .st-nao_localizado {{ background: #fef3d9; color: #7c5206; }}
  </style>
</head>
<body>
  <h1>Relatório Operação Automática — Sinai Connect</h1>
  <p class="meta">Rodada: <code>{html.escape(rodada["id"])}</code> · Modo: {html.escape(rodada["modo"])} ·
    Status: {html.escape(rodada["status"])} · Mês: {html.escape(rodada["mes_referencia"])} ·
    Gerado em: {html.escape(_agora_iso())}</p>
  <div class="cards">{cards}</div>

  <h2>1. PDFs Validados Prontos para Anexação Manual ({len(validados)})</h2>
  <table>
    <thead><tr><th>Condomínio</th><th>Matrícula</th><th>Despesa</th><th>Referência</th><th>Vencimento</th><th>Valor</th><th>Status</th><th>Motivo</th><th>Tent.</th><th>Caminho local</th></tr></thead>
    <tbody>{_linhas_html(validados)}</tbody>
  </table>

  <h2>2. Divergências e Pendências para Revisão ({len(revisao)})</h2>
  <table>
    <thead><tr><th>Condomínio</th><th>Matrícula</th><th>Despesa</th><th>Referência</th><th>Vencimento</th><th>Valor</th><th>Status</th><th>Motivo</th><th>Tent.</th><th>Caminho local</th></tr></thead>
    <tbody>{_linhas_html(revisao)}</tbody>
  </table>

  <h2>3. Lista Completa da Rodada ({len(rodada["tarefas"])})</h2>
  <table>
    <thead><tr><th>Condomínio</th><th>Matrícula</th><th>Despesa</th><th>Referência</th><th>Vencimento</th><th>Valor</th><th>Status</th><th>Motivo</th><th>Tent.</th><th>Caminho local</th></tr></thead>
    <tbody>{_linhas_html(rodada["tarefas"])}</tbody>
  </table>
</body>
</html>'''
    caminho_html.write_text(doc_html, encoding='utf-8')

    with closing(conectar_fn()) as banco, banco:
        banco.execute(
            'UPDATE operacao_rodadas SET relatorio_html = ?, relatorio_csv = ?, atualizada_em = ? WHERE id = ?',
            (caminho_html.name, caminho_csv.name, _agora_iso(), rodada_id),
        )
    registrar_evento(
        conectar_fn,
        'relatorio',
        f'Relatórios gerados: {caminho_html.name} e {caminho_csv.name}.',
        rodada_id=rodada_id,
    )
    return caminho_html, caminho_csv


def obter_rodada(conectar_fn: Callable[[], sqlite3.Connection], rodada_id: str | None = None) -> dict | None:
    with closing(conectar_fn()) as banco:
        if rodada_id:
            rodada_row = banco.execute(
                'SELECT * FROM operacao_rodadas WHERE id = ?', (rodada_id,)
            ).fetchone()
        else:
            rodada_row = banco.execute(
                'SELECT * FROM operacao_rodadas ORDER BY criada_em DESC LIMIT 1'
            ).fetchone()
        if not rodada_row:
            return None
        rodada = dict(rodada_row)
        tarefas = [
            dict(r)
            for r in banco.execute(
                'SELECT * FROM operacao_tarefas WHERE rodada_id = ? ORDER BY id',
                (rodada['id'],),
            ).fetchall()
        ]
        eventos = [
            dict(r)
            for r in banco.execute(
                'SELECT * FROM operacao_eventos WHERE rodada_id = ? ORDER BY id DESC LIMIT 40',
                (rodada['id'],),
            ).fetchall()
        ]

    contagem = Counter(t['status'] for t in tarefas)
    resumo = {st: int(contagem.get(st, 0)) for st in ESTADOS_TAREFA}
    rodada['tarefas'] = tarefas
    rodada['eventos'] = eventos
    rodada['resumo_estados'] = resumo
    return rodada


def listar_historico_rodadas(conectar_fn: Callable[[], sqlite3.Connection], limite: int = 15) -> list[dict]:
    with closing(conectar_fn()) as banco:
        linhas = banco.execute(
            'SELECT * FROM operacao_rodadas ORDER BY criada_em DESC LIMIT ?',
            (max(1, min(50, limite)),),
        ).fetchall()
    return [dict(r) for r in linhas]


def listar_memoria_operacional(conectar_fn: Callable[[], sqlite3.Connection], limite: int = 100) -> list[dict]:
    with closing(conectar_fn()) as banco:
        linhas = banco.execute(
            '''SELECT * FROM operacao_memoria
            ORDER BY falhas_consecutivas DESC, falhas DESC, atualizada_em DESC
            LIMIT ?''',
            (max(1, min(500, limite)),),
        ).fetchall()
    return [dict(r) for r in linhas]


def _registrar_memoria_matricula(
    conectar_fn: Callable[[], sqlite3.Connection],
    matricula: str,
    *,
    sucesso: bool,
    estrategia: str,
    status: str,
    erro: str = '',
) -> None:
    agora = _agora_iso()
    with closing(conectar_fn()) as banco, banco:
        atual = banco.execute(
            'SELECT sucessos, falhas, falhas_consecutivas FROM operacao_memoria WHERE matricula = ?',
            (matricula,),
        ).fetchone()
        sucessos = (atual['sucessos'] if atual else 0) + (1 if sucesso else 0)
        falhas = (atual['falhas'] if atual else 0) + (0 if sucesso else 1)
        consec = 0 if sucesso else ((atual['falhas_consecutivas'] if atual else 0) + 1)
        banco.execute(
            '''INSERT INTO operacao_memoria
            (matricula, sucessos, falhas, falhas_consecutivas, ultima_estrategia, ultimo_status, ultimo_erro, atualizada_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (matricula) DO UPDATE SET
                sucessos = excluded.sucessos,
                falhas = excluded.falhas,
                falhas_consecutivas = excluded.falhas_consecutivas,
                ultima_estrategia = excluded.ultima_estrategia,
                ultimo_status = excluded.ultimo_status,
                ultimo_erro = excluded.ultimo_erro,
                atualizada_em = excluded.atualizada_em''',
            (matricula, sucessos, falhas, consec, estrategia, status, erro[:300] or None, agora),
        )


def _classificar_erro_portal(mensagem: str) -> str:
    txt = mensagem.lower()
    if any(termo in txt for termo in ('precisa de login', 'entre na sua conta', 'autentica', 'captcha')):
        return 'autenticacao_necessaria'
    if 'não foi encontrado' in txt or 'nao foi encontrado' in txt or 'não foi localizada' in txt:
        return 'nao_localizado'
    if any(termo in txt for termo in ('divergência', 'divergencia', 'fatura vencida', 'faturas vencidas', 'em atraso')):
        return 'divergencia'
    return 'falha_consulta'


def _validar_pdf_contra_tarefa(caminho_pdf: Path, tarefa: dict) -> tuple[str, str, str | None, str | None]:
    """Valida integridade, matrícula, referência e vencimento do PDF baixado sem alterá-lo."""
    try:
        conteudo = caminho_pdf.read_bytes()
        leitura = ler_pdf(conteudo)
    except (OSError, ValueError) as erro:
        return 'divergencia', f'PDF inválido ou ilegível na validação: {erro}', None, None

    if not leitura.concessionaria_identificada:
        return 'divergencia', 'PDF não confirmou a concessionária Águas do Rio.', leitura.competencia, leitura.vencimento
    if leitura.matriculas != {tarefa['matricula']}:
        return (
            'divergencia',
            f'Matrícula divergente no PDF ({", ".join(sorted(leitura.matriculas)) or "ausente"}).',
            leitura.competencia,
            leitura.vencimento,
        )

    ref_esp = tarefa.get('referencia_esperada')
    venc_esp = tarefa.get('vencimento_esperado')
    divergencias: list[str] = []
    if ref_esp and leitura.competencia and leitura.competencia != ref_esp:
        # Aceita quando o vencimento casa com o mês esperado ou mês futuro já liberado
        if not (leitura.mes_vencimento and leitura.mes_vencimento >= ref_esp):
            divergencias.append(
                f'referência do PDF ({formatar_mes_br(leitura.competencia)}) difere da esperada ({formatar_mes_br(ref_esp)})'
            )
    if venc_esp and leitura.vencimento and leitura.vencimento[:7] != venc_esp[:7]:
        # Sinaliza apenas se o mês do vencimento divergir da despesa específica
        if leitura.competencia != ref_esp:
            divergencias.append(
                f'vencimento do PDF ({leitura.vencimento}) difere do esperado na despesa ({venc_esp})'
            )
    if divergencias:
        return (
            'divergencia',
            'PDF baixado enviado para revisão: ' + '; '.join(divergencias) + '.',
            leitura.competencia,
            leitura.vencimento,
        )
    return (
        'baixado_validado',
        'PDF validado (integridade, matrícula e competência conferidas) e pronto para anexação.',
        leitura.competencia,
        leitura.vencimento,
    )


class ControladorOperacao:
    """Controla a execução segura (iniciar/pausar/retomar/cancelar) sem concorrência."""

    def __init__(self):
        self._lock = Lock()
        self._ativa = False
        self._rodada_ativa_id: str | None = None
        self._pausar_ev = Event()
        self._cancelar_ev = Event()

    def esta_ativa(self) -> bool:
        with self._lock:
            return self._ativa

    def rodada_ativa_id(self) -> str | None:
        with self._lock:
            return self._rodada_ativa_id if self._ativa else None

    def reservar(self, rodada_id: str) -> None:
        with self._lock:
            if self._ativa:
                raise RuntimeError('Já existe uma rodada da Operação Automática em execução.')
            self._ativa = True
            self._rodada_ativa_id = rodada_id
            self._pausar_ev.clear()
            self._cancelar_ev.clear()

    def liberar(self) -> None:
        with self._lock:
            self._ativa = False
            self._rodada_ativa_id = None

    def solicitar_pausa(self) -> bool:
        with self._lock:
            if not self._ativa:
                return False
            self._pausar_ev.set()
            return True

    def solicitar_cancelamento(self) -> bool:
        with self._lock:
            if not self._ativa:
                return False
            self._cancelar_ev.set()
            return True

    def executar_rodada(
        self,
        rodada_id: str,
        *,
        conectar_fn: Callable[[], sqlite3.Connection],
        capturar_fn: Callable,
        sessao_portal_obj,
        destino_faturas: Path,
        pasta_relatorios: Path,
        dormir_fn: Callable[[float], None] = sleep,
    ) -> dict:
        """Executa ou retoma uma rodada persistida com checkpoints, backoff e pausa segura."""
        try:
            cfg = carregar_config_operacao(conectar_fn)
            rodada = obter_rodada(conectar_fn, rodada_id)
            if rodada is None:
                raise ValueError('Rodada não encontrada.')

            agora = _agora_iso()
            with closing(conectar_fn()) as banco, banco:
                banco.execute(
                    '''UPDATE operacao_rodadas
                    SET status = 'em_execucao', iniciada_em = COALESCE(iniciada_em, ?),
                        motivo_pausa = NULL, atualizada_em = ?
                    WHERE id = ?''',
                    (agora, agora, rodada_id),
                )
            registrar_evento(conectar_fn, 'inicio', f'Execução iniciada/retomada (lote={rodada["limite_lote"]}).', rodada_id=rodada_id)

            raiz = destino_faturas.resolve()
            lote_efetivo = int(rodada['limite_lote'] or cfg['lote_inicial'])
            sucessos_seguidos = 0
            falhas_sistemicas = 0
            pausou_motivo: str | None = None
            cancelou = False

            while True:
                if self._cancelar_ev.is_set():
                    cancelou = True
                    break
                if self._pausar_ev.is_set():
                    pausou_motivo = 'Pausado pelo usuário.'
                    break

                with closing(conectar_fn()) as banco:
                    pendentes = [
                        dict(r)
                        for r in banco.execute(
                            '''SELECT * FROM operacao_tarefas
                            WHERE rodada_id = ?
                              AND status IN ('aguardando_anexo', 'falha_consulta', 'autenticacao_necessaria')
                              AND tentativas < max_tentativas
                            ORDER BY tentativas ASC, id ASC
                            LIMIT ?''',
                            (rodada_id, lote_efetivo),
                        ).fetchall()
                    ]
                if not pendentes:
                    break

                falha_no_lote = False
                for tarefa in pendentes:
                    if self._cancelar_ev.is_set():
                        cancelou = True
                        break
                    if self._pausar_ev.is_set():
                        pausou_motivo = 'Pausado pelo usuário.'
                        break

                    tentativa_atual = int(tarefa['tentativas']) + 1
                    if tentativa_atual > 1:
                        espera = min(30.0, cfg['espera_base_seg'] * (2 ** (tentativa_atual - 2)))
                        registrar_evento(
                            conectar_fn,
                            'autoajuste_backoff',
                            f'Retentativa {tentativa_atual}/{tarefa["max_tentativas"]} para {tarefa["matricula"]} '
                            f'após espera de {espera:.1f}s.',
                            rodada_id=rodada_id,
                        )
                        dormir_fn(espera)

                    alvo = None
                    if tarefa.get('ultima_ref_paga') or tarefa.get('referencia_esperada'):
                        alvo = {
                            'ultima_ref_paga': tarefa.get('ultima_ref_paga'),
                            'ultimo_venc_pago': tarefa.get('ultima_ref_paga'),
                            'proxima_ref': tarefa.get('referencia_esperada'),
                            'proximo_venc': tarefa.get('referencia_esperada'),
                        }

                    novo_status = 'falha_consulta'
                    motivo = ''
                    caminho_rel = tarefa.get('caminho_local')
                    ref_pdf = tarefa.get('referencia_pdf')
                    venc_pdf = tarefa.get('vencimento_pdf')
                    valor_portal = tarefa.get('valor_portal')

                    try:
                        sessao_portal_obj.limpar_resumo(tarefa['matricula'])
                        arquivos = capturar_fn(
                            tarefa['matricula'],
                            tarefa['condominio'],
                            destino_faturas,
                            alvo=alvo,
                        )
                        resumo = sessao_portal_obj.ultimo_resumo(tarefa['matricula']) or {}
                        vencidas_portal = resumo.get('vencidas') or []
                        if resumo.get('cartoes'):
                            valor_portal = resumo['cartoes'][0].get('valor') or valor_portal

                        if arquivos:
                            arq_principal = Path(arquivos[0]).resolve()
                            caminho_rel = (
                                arq_principal.relative_to(raiz).as_posix()
                                if arq_principal.is_relative_to(raiz)
                                else str(arq_principal)
                            )
                            st_val, mot_val, ref_pdf, venc_pdf = _validar_pdf_contra_tarefa(arq_principal, tarefa)
                            novo_status = st_val
                            motivo = mot_val
                            if vencidas_portal and novo_status == 'baixado_validado':
                                extra = '; '.join(formatar_resumo_fatura(v) for v in vencidas_portal[:3])
                                motivo = f'{motivo} Portal também lista vencida(s): {extra}.'
                            # Confere valor se ambos disponíveis
                            val_esp_num = _normalizar_valor_float(tarefa.get('valor_esperado'))
                            val_por_num = _normalizar_valor_float(valor_portal)
                            if (
                                novo_status == 'baixado_validado'
                                and val_esp_num is not None
                                and val_por_num is not None
                                and abs(val_esp_num - val_por_num) > 0.05
                            ):
                                novo_status = 'divergencia'
                                motivo = (
                                    f'Divergência de valor: Superlógica ({tarefa["valor_esperado"]}) '
                                    f'× Portal ({valor_portal}). Enviado para revisão.'
                                )
                        else:
                            novo_status = 'falha_consulta'
                            motivo = 'Portal não retornou PDF identificável.'
                    except SemFaturas as sem:
                        txt_sem = str(sem)
                        try:
                            arq_txt = salvar_txt_em_dia(
                                destino_faturas,
                                tarefa['condominio'],
                                tarefa['matricula'],
                                detalhe=txt_sem,
                                referencia_alvo=(
                                    formatar_mes_br(tarefa['referencia_esperada'])
                                    if tarefa.get('referencia_esperada')
                                    else None
                                ),
                                ultima_paga=(
                                    formatar_mes_br(tarefa['ultima_ref_paga'])
                                    if tarefa.get('ultima_ref_paga')
                                    else None
                                ),
                            )
                            caminho_rel = arq_txt.resolve().relative_to(raiz).as_posix()
                        except (OSError, ValueError):
                            pass
                        novo_status = 'em_dia_confirmado'
                        motivo = txt_sem
                    except CapturaPendente as erro_cap:
                        motivo = str(erro_cap)
                        novo_status = _classificar_erro_portal(motivo)
                        resumo = sessao_portal_obj.ultimo_resumo(tarefa['matricula']) or {}
                        if resumo.get('vencidas'):
                            valor_portal = resumo['vencidas'][0].get('valor') or valor_portal
                    except Exception as erro_gen:
                        motivo = f'Erro durante consulta: {erro_gen}'
                        novo_status = 'falha_consulta'

                    instante = _agora_iso()
                    with closing(conectar_fn()) as banco, banco:
                        banco.execute(
                            '''UPDATE operacao_tarefas
                            SET status = ?, motivo = ?, tentativas = ?, caminho_local = ?,
                                referencia_pdf = ?, vencimento_pdf = ?, valor_portal = ?, atualizada_em = ?
                            WHERE id = ?''',
                            (
                                novo_status,
                                motivo[:500],
                                tentativa_atual,
                                caminho_rel,
                                ref_pdf,
                                venc_pdf,
                                valor_portal,
                                instante,
                                tarefa['id'],
                            ),
                        )
                        concl = banco.execute(
                            'SELECT COUNT(*) FROM operacao_tarefas WHERE rodada_id = ? AND status IN '
                            "('pago','anexado','baixado_validado','em_dia_confirmado','divergencia','nao_localizado')",
                            (rodada_id,),
                        ).fetchone()[0]
                        banco.execute(
                            'UPDATE operacao_rodadas SET concluidas = ?, atualizada_em = ? WHERE id = ?',
                            (concl, instante, rodada_id),
                        )

                    sucesso_op = novo_status in {'baixado_validado', 'em_dia_confirmado', 'divergencia', 'nao_localizado'}
                    _registrar_memoria_matricula(
                        conectar_fn,
                        tarefa['matricula'],
                        sucesso=sucesso_op,
                        estrategia=f'lote_{lote_efetivo}',
                        status=novo_status,
                        erro='' if sucesso_op else motivo,
                    )

                    if novo_status == 'autenticacao_necessaria':
                        pausou_motivo = 'Autenticação humana necessária no portal da Águas do Rio (login/CAPTCHA).'
                        registrar_evento(conectar_fn, 'pausa_autenticacao', pausou_motivo, rodada_id=rodada_id)
                        break

                    if novo_status == 'falha_consulta':
                        falha_no_lote = True
                        falhas_sistemicas += 1
                        sucessos_seguidos = 0
                        if falhas_sistemicas >= 3:
                            pausou_motivo = (
                                'Pausa automática por 3 falhas consecutivas de consulta no portal. '
                                'Verifique a conexão/sessão antes de retomar.'
                            )
                            registrar_evento(conectar_fn, 'pausa_sistemica', pausou_motivo, rodada_id=rodada_id)
                            break
                    else:
                        falhas_sistemicas = 0
                        sucessos_seguidos += 1

                if cancelou or pausou_motivo:
                    break

                # Autoajuste seguro de tamanho do lote
                if falha_no_lote and lote_efetivo > 1:
                    novo_lote = max(1, lote_efetivo // 2)
                    registrar_evento(
                        conectar_fn,
                        'autoajuste_lote',
                        f'Redução automática do lote de {lote_efetivo} para {novo_lote} após falha temporária.',
                        rodada_id=rodada_id,
                    )
                    lote_efetivo = novo_lote
                    with closing(conectar_fn()) as banco, banco:
                        banco.execute(
                            'UPDATE operacao_rodadas SET limite_lote = ?, atualizada_em = ? WHERE id = ?',
                            (lote_efetivo, _agora_iso(), rodada_id),
                        )
                elif not falha_no_lote and sucessos_seguidos >= 3 and lote_efetivo < cfg['lote_max']:
                    novo_lote = min(cfg['lote_max'], lote_efetivo + 1)
                    registrar_evento(
                        conectar_fn,
                        'autoajuste_lote',
                        f'Aumento gradual do lote de {lote_efetivo} para {novo_lote} após sequência estável.',
                        rodada_id=rodada_id,
                    )
                    lote_efetivo = novo_lote
                    sucessos_seguidos = 0

            status_final = 'cancelada' if cancelou else ('pausada' if pausou_motivo else 'concluida')
            fim_iso = _agora_iso()
            with closing(conectar_fn()) as banco, banco:
                banco.execute(
                    '''UPDATE operacao_rodadas
                    SET status = ?, motivo_pausa = ?, atualizada_em = ?,
                        finalizada_em = CASE WHEN ? IN ('concluida','cancelada') THEN ? ELSE finalizada_em END
                    WHERE id = ?''',
                    (status_final, pausou_motivo, fim_iso, status_final, fim_iso, rodada_id),
                )
            registrar_evento(
                conectar_fn,
                status_final,
                pausou_motivo or f'Rodada finalizada com status {status_final}.',
                rodada_id=rodada_id,
            )
            gerar_relatorios_rodada(conectar_fn, rodada_id, pasta_relatorios)
            return obter_rodada(conectar_fn, rodada_id)
        finally:
            self.liberar()


controlador_operacao = ControladorOperacao()
