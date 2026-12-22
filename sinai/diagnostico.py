import json
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit


PORTAL = 'https://servicosonline.aguasdorio.com.br/entrar'
FATURAS = 'https://servicosonline.aguasdorio.com.br/faturas-segunda-via'
HOSTS = frozenset({'servicosonline.aguasdorio.com.br', 'api.aegea.com.br'})
SEGMENTOS_PUBLICOS = frozenset({
    'external', 'agencia-virtual', 'app', 'v1', 'entrar', 'login', 'auth', 'usuario',
    'matricula', 'matriculas', 'faturas', 'fatura', 'historico-faturas',
    'faturas-segunda-via', 'segunda-via', 'download', 'central-faturas',
    'fatura-eletronica', 'fatura-consolidada', 'imobiliaria', 'instrucoes',
})


def rota_publica(url: str) -> tuple[str, str] | None:
    partes = urlsplit(url)
    if partes.scheme != 'https' or partes.hostname not in HOSTS:
        return None
    segmentos = [parte if parte in SEGMENTOS_PUBLICOS else '{segmento}'
                 for parte in partes.path.split('/') if parte]
    return partes.hostname, '/' + '/'.join(segmentos)


def tipo_resposta(cabecalho: str) -> str:
    tipo = cabecalho.split(';', maxsplit=1)[0].strip().lower()
    return tipo if re.fullmatch(r'(application/(pdf|json|octet-stream)|text/html)', tipo) else 'outro'


def diagnosticar(saida: Path, *, somente_login: bool = False) -> None:
    from playwright.sync_api import Error, sync_playwright

    saida.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright, saida.open('x', encoding='utf-8') as relatorio:
        navegador = playwright.chromium.launch(channel='msedge', headless=False)
        contexto = navegador.new_context()
        pagina = contexto.new_page()
        houve_consulta_autenticada = False
        abriu_faturas = False

        def gravar(dados: dict) -> None:
            evento = {'utc': datetime.now(UTC).isoformat(timespec='milliseconds'), **dados}
            relatorio.write(json.dumps(evento, ensure_ascii=False) + '\n')
            relatorio.flush()

        def registrar(resposta) -> None:
            nonlocal houve_consulta_autenticada
            rota = rota_publica(resposta.url)
            if rota is None or resposta.request.resource_type not in {'document', 'fetch', 'xhr'}:
                return
            host, caminho = rota
            if somente_login and host == 'api.aegea.com.br' and 200 <= resposta.status < 300:
                caminho_real = urlsplit(resposta.url).path
                api = '/external/agencia-virtual/app/v1/'
                if caminho_real.startswith(api) and not caminho_real[len(api):].startswith('publico/'):
                    if not houve_consulta_autenticada and resposta.request.header_value('authorization'):
                        houve_consulta_autenticada = True
                        gravar({'evento': 'consulta autenticada observada'})
            gravar({
                'evento': 'resposta', 'host': host, 'rota': caminho,
                'metodo': resposta.request.method, 'status': resposta.status,
                'tipo': tipo_resposta(resposta.headers.get('content-type', '')),
            })

        def observar_aba(aba) -> None:
            aba.on('download', lambda _: gravar({'evento': 'download iniciado no navegador'}))

        contexto.on('response', registrar)
        contexto.on('page', observar_aba)
        observar_aba(pagina)
        gravar({'evento': 'inicio'})
        try:
            pagina.goto(PORTAL, wait_until='domcontentloaded', timeout=30_000)
            if somente_login:
                print('Faça o login na janela do Edge. A página de faturas será aberta automaticamente.')
            else:
                print('Faça o login na janela do Edge. Consulte duas matrículas e tente baixar uma fatura de cada.')
                print('O diagnóstico observa o download. Feche a janela do Edge para finalizar.')
            while navegador.is_connected() and contexto.pages:
                contexto.pages[0].wait_for_timeout(500)
                if somente_login and houve_consulta_autenticada and not abriu_faturas:
                    if urlsplit(pagina.url).hostname == urlsplit(PORTAL).hostname:
                        abriu_faturas = True
                        gravar({'evento': 'abertura automática da página de faturas'})
                        pagina.goto(FATURAS, wait_until='domcontentloaded', timeout=30_000)
        except Error:
            if navegador.is_connected() and contexto.pages:
                raise
        finally:
            gravar({'evento': 'fim'})
            if navegador.is_connected():
                navegador.close()
