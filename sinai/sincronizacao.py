import calendar
from datetime import date
from typing import Callable

from sinai.superlogica import FalhaSuperlogica, Superlogica


def _percorrer_despesas(
    cliente: Superlogica,
    condominio: dict,
    indice: int,
    total: int,
    inicio: date,
    fim: date,
    progresso: Callable[[str, int, int, int], None],
    ao_receber_pagina: Callable[[dict], None],
    falhas: list[dict],
    cancelado: Callable[[], bool] | None = None,
) -> None:
    codigo, nome = str(condominio['id']), condominio['nome']
    paginas_vistas = set()
    try:
        for pagina in range(1, 301):
            if cancelado and cancelado():
                return
            progresso(nome, indice, total, pagina)
            dados = cliente.despesas(int(codigo), inicio, fim, pagina)
            despesas = dados['despesas']
            ids = tuple(item['id'] for item in despesas)
            if ids and all(ids):
                if ids in paginas_vistas:
                    raise FalhaSuperlogica(502, 'A API repetiu uma página de despesas.')
                paginas_vistas.add(ids)
            ao_receber_pagina(dados)
            if not dados['tem_proxima']:
                break
        else:
            raise FalhaSuperlogica(502, 'O período excedeu o limite de páginas de despesas.')
    except FalhaSuperlogica as erro:
        if erro.interromper:
            raise
        falhas.append({'condominio': nome, 'mensagem': str(erro)})


def coletar_matriculas_lote(
    cliente: Superlogica,
    condominios: list[dict],
    inicio: date,
    fim: date,
    progresso: Callable[[str, int, int, int], None],
    cancelado: Callable[[], bool] | None = None,
) -> tuple[dict[str, dict[str, str]], list[dict], list[dict]]:
    total = len(condominios)
    matriculas_api: dict[str, dict[str, str]] = {}
    falhas: list[dict] = []
    diagnostico_agua: list[dict] = []
    for indice, condominio in enumerate(condominios, start=1):
        if cancelado and cancelado():
            break
        codigo, nome = condominio['id'], condominio['nome']
        encontrados = set(condominio.get('matriculas', ()))
        sem_matricula = 0
        campos_sem_matricula: set[str] = set()

        def processar_pagina(dados: dict):
            nonlocal sem_matricula
            for item in dados['despesas']:
                encontrados.update(item['matriculas'])
            sem_matricula += int(dados.get('despesas_agua_sem_matricula', 0))
            campos_sem_matricula.update(dados.get('campos_agua_sem_matricula', ()))

        _percorrer_despesas(
            cliente, condominio, indice, total, inicio, fim, progresso, processar_pagina, falhas, cancelado=cancelado
        )
        if cancelado and cancelado():
            break
        for matricula in encontrados:
            matriculas_api.setdefault(matricula, {})[codigo] = nome
        if sem_matricula > 0:
            diagnostico_agua.append({
                'condominio': nome,
                'despesas': sem_matricula,
                'campos': sorted(campos_sem_matricula)[:40],
            })
    return matriculas_api, falhas, diagnostico_agua


def coletar_matriculas(
    cliente: Superlogica, condominio: dict, inicio: date, fim: date, progresso: Callable[[int], None],
) -> tuple[dict[str, dict[str, str]], list[dict]]:
    matriculas_api, falhas, _ = coletar_matriculas_lote(
        cliente,
        [condominio],
        inicio,
        fim,
        lambda _nome, _indice, _total, pagina: progresso(pagina),
    )
    return matriculas_api, falhas


def coletar_pendentes_sem_anexo(
    cliente: Superlogica,
    condominios: list[dict],
    mes_referencia: str,
    progresso: Callable[[str, int, int, int], None],
) -> dict:
    """Coleta despesas de água sem anexo confirmado no mês de referência."""
    ano, mes = (int(p) for p in mes_referencia.split('-'))
    inicio = date(ano, mes, 1)
    fim = date(ano, mes, calendar.monthrange(ano, mes)[1])

    total = len(condominios)
    itens: list[dict] = []
    matriculas_encontradas: dict[str, dict[str, str]] = {}
    campo_anexo_detectado = False
    falhas: list[dict] = []

    for indice, condominio in enumerate(condominios, start=1):
        codigo, nome = str(condominio['id']), condominio['nome']

        def processar_pagina(dados: dict):
            nonlocal campo_anexo_detectado
            for item in dados['despesas']:
                if not item.get('eh_agua'):
                    continue
                tem_anexo = item.get('tem_anexo')
                if tem_anexo is not None:
                    campo_anexo_detectado = True
                if tem_anexo is not True:
                    itens.append({
                        'id_condominio': codigo,
                        'condominio': nome,
                        'matriculas': list(item['matriculas']),
                        'descricao': item['descricao'],
                        'vencimento': item['vencimento'],
                        'valor': item['valor'],
                        'situacao': item['situacao'],
                        'tem_anexo': tem_anexo,
                    })
                    for mat in item['matriculas']:
                        matriculas_encontradas.setdefault(mat, {})[codigo] = nome

        _percorrer_despesas(
            cliente, condominio, indice, total, inicio, fim, progresso, processar_pagina, falhas
        )

    return {
        'itens': itens,
        'matriculas_encontradas': matriculas_encontradas,
        'campo_anexo_detectado': campo_anexo_detectado,
        'falhas': falhas,
    }
