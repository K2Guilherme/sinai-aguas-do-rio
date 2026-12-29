import atexit
import importlib.util
import os
import queue
import re
import threading
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic, sleep
from urllib.parse import urlsplit

from sinai.arquivo import encontrar_pdf_ja_salvo, pdfs_salvos_da_matricula, salvar_pdf
from sinai.faturas import (
    MAX_BYTES,
    alvo_referencias_e_vencimentos,
    expandir_meses_adiante,
    extrair_meses_cartao,
    extrair_resumo_cartao,
    fatura_corresponde_alvo,
    formatar_janela_referencias,
    formatar_mes_br,
    formatar_resumo_fatura,
    ler_pdf,
    referencias_permitidas,
)
from sinai.ia_fallback import analisar_bloqueio_tela, inspecionar_tela_portal


PORTAL_HOST = 'servicosonline.aguasdorio.com.br'
PORTAL_URL = f'https://{PORTAL_HOST}/entrar'
FATURAS_URL = f'https://{PORTAL_HOST}/faturas-segunda-via'
ROTA_FATURAS = '/faturas-segunda-via'

TIMEOUT_GOTO_MS = 45_000
TIMEOUT_CLICK_MS = 20_000
TIMEOUT_SCROLL_MS = 15_000
TIMEOUT_DOWNLOAD_MS = 45_000
ESPERA_PAGINA_S = 30.0
ESPERA_LISTA_S = 20.0
ESPERA_CONFIRMACAO_S = 35.0
ESPERA_FATURAS_S = 30.0
ESPERA_SEM_FATURAS_S = 4.0
ESPERA_CARREGAMENTO_S = 15.0
ESPERA_ATUALIZACAO_TROCA_S = 6.0
EXTENSAO_CARREGAMENTO_S = 10.0
PAUSA_CARREGAMENTO_IA_S = 2.0
ESPERA_RETRY_S = 1.0
_SELETOR_LOADING = (
    '[data-id="loader"], .loader-container, app-lottie-animacao, '
    '[role="progressbar"], .spinner, .loading, .loader, .MuiCircularProgress-root, [aria-busy="true"]'
)

PADRAO_TROCA = re.compile(r'^\s*TROCAR\s+MATR[IÍ]CULA\s*$', re.IGNORECASE)
PADRAO_BOTAO_AVISO = re.compile(
    r'^\s*(?:OK|ENTENDI|CIENTE|FECHAR|AGORA\s+N[AÃ]O|N[AÃ]O,?\s+OBRIGAD[OA]|DEPOIS|DISPENSAR|MAIS\s+TARDE)\s*$',
    re.IGNORECASE,
)
PADRAO_TEXTO_AVISO = re.compile(
    r'manuten[cç][aã]o\s+emergencial|abastecimento\s+de\s+[aá]gua|evite\s+emitir\s+2|fatura\s+por\s+e-?mail',
    re.IGNORECASE,
)
PADRAO_MODAL_SELECAO = re.compile(r'selecione\s+uma\s+matr[ií]cula', re.IGNORECASE)
PADRAO_FECHAR_MODAL = re.compile(r'^\s*(?:fechar|close|x|×)\s*$', re.IGNORECASE)
PADRAO_MULTI_MATRICULA = re.compile(r'\bmatr[ií]cula\D{0,12}\d{5,15}', re.IGNORECASE)
PADRAO_BOTAO_FATURA = re.compile(
    r'^[\s\ue000-\uf8ff]*(?:(?:EMITIR\s+)?2[^\s\d]?\s+VIA|BAIXAR\s+FATURA)\s*$',
    re.IGNORECASE,
)
PADRAO_SEM_FATURAS = re.compile(
    r'(?:(?:faturas?|contas?|tudo)\s+em\s+dia|em\s+dia\s+com|'
    r'n[aã]o\s+(?:possui|tem|h[aá]|existem?)\s+faturas?\s+em\s+aberto|'
    r'n[aã]o\s+encontramos\s+faturas?\s+em\s+aberto|(?:sem|nenhuma)\s+faturas?\s+em\s+aberto)',
    re.IGNORECASE,
)


MSG_LOGIN_NECESSARIO = (
    'Sessão da Águas do Rio precisa de login. Clique em "Mostrar portal", faça login uma vez e tente novamente.'
)


def formatar_faturas_abertas_aviso(cartoes: list[dict] | None) -> str:
    itens = [c for c in (cartoes or ()) if isinstance(c, dict)]
    if not itens:
        return ''
    detalhes = '; '.join(formatar_resumo_fatura(c) for c in itens[:4])
    if len(itens) > 4:
        detalhes += '…'
    rot = '1 fatura' if len(itens) == 1 else f'{len(itens)} faturas'
    return f'Atenção: também há {rot} em aberto no portal ({detalhes}).'


def mensagem_sem_faturas(
    alvo: dict | None,
    permitidas: tuple[str, ...],
    faturas_abertas: list[dict] | None = None,
) -> str:
    if alvo:
        ref_base = alvo.get('proxima_ref') or alvo.get('proximo_venc')
        if ref_base:
            faixa_alvo = expandir_meses_adiante(ref_base)
            alvo_lbl = formatar_janela_referencias(faixa_alvo)
        else:
            alvo_lbl = formatar_janela_referencias(permitidas)
        ult_lbl = (
            formatar_mes_br(alvo['ultima_ref_paga'])
            if alvo.get('ultima_ref_paga')
            else (
                formatar_mes_br(alvo['ultimo_venc_pago'])
                if alvo.get('ultimo_venc_pago')
                else ''
            )
        )
        base = f'Sem fatura em aberto para {alvo_lbl}' + (f' (última paga: {ult_lbl}).' if ult_lbl else '.')
    else:
        base = f'Sem faturas no período ({formatar_janela_referencias(permitidas)}).'
    aviso = formatar_faturas_abertas_aviso(faturas_abertas)
    return f'{base} {aviso}' if aviso else base


class CapturaPendente(Exception):
    pass


class SemFaturas(Exception):
    pass


def playwright_disponivel() -> bool:
    return importlib.util.find_spec('playwright') is not None


def _aguardar_loader_sumir(pagina, limite_s: float = 15.0) -> None:
    """Aguarda o overlay de carregamento do portal Angular sumir antes de clicar."""
    if pagina is None or not hasattr(pagina, 'locator'):
        return
    prazo = monotonic() + limite_s
    seletor = 'div[data-id="loader"], .loader-container, app-lottie-animacao'
    while monotonic() < prazo:
        try:
            loader = pagina.locator(seletor)
            if loader.count() == 0:
                return
            visivel = False
            for idx in range(min(loader.count(), 3)):
                try:
                    if loader.nth(idx).is_visible():
                        visivel = True
                        break
                except Exception:
                    continue
            if not visivel:
                return
        except Exception:
            return
        sleep(0.25)


def _clicar_seguro(
    locator,
    timeout: int | None = None,
    pagina=None,
    fechar_selecao: bool = False,
    fallback_ia=None,
) -> None:
    espera = TIMEOUT_CLICK_MS if timeout is None else timeout
    try:
        try:
            locator.click(timeout=espera)
        except TypeError:
            locator.click()
    except Exception:
        if pagina is None:
            raise
        _aguardar_loader_sumir(pagina, limite_s=10.0)
        fechou = SessaoPortal._fechar_avisos_portal(pagina)
        if fechar_selecao:
            fechou = SessaoPortal._fechar_modal_selecao(pagina) or fechou
        try:
            try:
                locator.click(timeout=espera)
            except TypeError:
                locator.click()
            return
        except Exception:
            if not fechou and fallback_ia is None:
                raise
        if fallback_ia is None or not fallback_ia():
            raise
        try:
            locator.click(timeout=espera)
        except TypeError:
            locator.click()


def _rolar_seguro(locator, timeout: int | None = None) -> None:
    espera = TIMEOUT_SCROLL_MS if timeout is None else timeout
    try:
        try:
            locator.scroll_into_view_if_needed(timeout=espera)
        except TypeError:
            locator.scroll_into_view_if_needed()
    except Exception:
        pass


class SessaoPortal:
    """Gerencia uma sessão dedicada do Edge via Playwright para captura em segundo plano."""

    def __init__(self, playwright_factory=None, perfil_dir: Path | None = None, obter_chave_ia=None):
        self._playwright_factory = playwright_factory
        self._perfil_dir = perfil_dir
        self.obter_chave_ia = obter_chave_ia
        self._fila: queue.Queue | None = None
        self._thread: threading.Thread | None = None
        self._trava_thread = threading.Lock()
        self._pw_cm = None
        self._playwright = None
        self._browser = None
        self._context = None
        self._page = None
        self._ultimos_resumos: dict[str, dict] = {}
        self._ocupado = threading.Event()
        self._ultimo_estado: dict = {
            'disponivel': False,
            'sessao_aberta': False,
            'autenticado': False,
            'url_portal': False,
        }

    def limpar_resumo(self, matricula: str) -> None:
        self._ultimos_resumos.pop(matricula, None)

    def ultimo_resumo(self, matricula: str) -> dict | None:
        resumo = self._ultimos_resumos.get(matricula)
        if not resumo:
            return None
        return {
            'cartoes': [dict(c) for c in resumo.get('cartoes', ())],
            'vencidas': [dict(v) for v in resumo.get('vencidas', ())],
        }

    def _garantir_thread(self) -> queue.Queue:
        with self._trava_thread:
            if self._thread is None or not self._thread.is_alive():
                fila: queue.Queue = queue.Queue()
                self._fila = fila
                self._thread = threading.Thread(
                    target=self._loop_worker,
                    args=(fila, self._ocupado),
                    daemon=True,
                )
                self._thread.start()
            assert self._fila is not None
            return self._fila

    @staticmethod
    def _loop_worker(fila: queue.Queue, ocupado: threading.Event | None = None) -> None:
        while True:
            item = fila.get()
            if item is None:
                break
            fn, retorno = item
            if ocupado is not None:
                ocupado.set()
            try:
                retorno.put((True, fn()))
            except BaseException as erro:
                retorno.put((False, erro))
            finally:
                if ocupado is not None:
                    ocupado.clear()

    def _executar(self, fn):
        if threading.current_thread() is self._thread:
            return fn()
        fila = self._garantir_thread()
        retorno: queue.Queue = queue.Queue(maxsize=1)
        fila.put((fn, retorno))
        ok, valor = retorno.get()
        if ok:
            return valor
        raise valor

    def _limpar_sessao(self) -> None:
        for objeto, metodo in (
            (self._context, 'close'),
            (self._browser, 'close'),
            (self._playwright, 'stop'),
        ):
            if objeto is not None:
                try:
                    getattr(objeto, metodo)()
                except Exception:
                    pass
        if self._pw_cm is not None and self._playwright is None:
            try:
                self._pw_cm.__exit__(None, None, None)
            except Exception:
                pass
        self._pw_cm = None
        self._playwright = None
        self._browser = None
        self._context = None
        self._page = None
        self._ultimos_resumos: dict[str, dict] = {}
        self._ultimo_estado = {
            'disponivel': playwright_disponivel(),
            'sessao_aberta': False,
            'autenticado': False,
            'url_portal': False,
        }

    def limpar_resumo(self, matricula: str) -> None:
        self._ultimos_resumos.pop(matricula, None)

    def ultimo_resumo(self, matricula: str) -> dict | None:
        resumo = self._ultimos_resumos.get(matricula)
        if not resumo:
            return None
        return {
            'cartoes': [dict(c) for c in resumo.get('cartoes', ())],
            'vencidas': [dict(v) for v in resumo.get('vencidas', ())],
        }

    def _obter_perfil_dir(self) -> Path:
        if self._perfil_dir is not None:
            return self._perfil_dir
        dados_dir = Path(os.getenv('SINAI_DADOS', Path(__file__).resolve().parent.parent / 'dados'))
        return dados_dir / 'perfil-edge'

    def _pagina_ativa(self):
        if self._browser is None and self._context is None:
            return None
        try:
            if self._browser is not None and not self._browser.is_connected():
                self._limpar_sessao()
                return None
            if self._page is not None and not self._page.is_closed():
                return self._page
            if self._context is not None:
                abertas = [p for p in self._context.pages if not p.is_closed()]
                if abertas:
                    self._page = next(
                        (p for p in abertas if urlsplit(p.url).hostname == PORTAL_HOST),
                        abertas[0],
                    )
                    return self._page
        except Exception:
            pass
        self._limpar_sessao()
        return None

    def _definir_estado_janela(self, pagina, estado_janela: str) -> None:
        if self._context is None:
            return
        cdp = self._context.new_cdp_session(pagina)
        try:
            janela = cdp.send('Browser.getWindowForTarget')
            cdp.send(
                'Browser.setWindowBounds',
                {'windowId': janela['windowId'], 'bounds': {'windowState': estado_janela}},
            )
        finally:
            try:
                cdp.detach()
            except Exception:
                pass

    def _estado_atual(self) -> dict:
        pagina = self._pagina_ativa()
        if pagina is None:
            est = {
                'disponivel': playwright_disponivel(),
                'sessao_aberta': False,
                'autenticado': False,
                'url_portal': False,
            }
            self._ultimo_estado = est
            return dict(est)
        try:
            partes = urlsplit(pagina.url)
        except Exception:
            partes = urlsplit('')
        url_portal = partes.hostname == PORTAL_HOST
        autenticado = url_portal and not partes.path.startswith('/entrar')
        est = {
            'disponivel': True,
            'sessao_aberta': True,
            'autenticado': autenticado,
            'url_portal': url_portal,
        }
        self._ultimo_estado = est
        return dict(est)

    def _estado_cache(self) -> dict:
        aberta = self._browser is not None or self._context is not None
        est = dict(self._ultimo_estado)
        est['disponivel'] = True if aberta else playwright_disponivel()
        if aberta and not est.get('sessao_aberta'):
            est['sessao_aberta'] = True
        return est

    def estado(self) -> dict:
        if (
            self._browser is None
            and self._context is None
            and (self._thread is None or not self._thread.is_alive())
        ):
            est = {
                'disponivel': playwright_disponivel(),
                'sessao_aberta': False,
                'autenticado': False,
                'url_portal': False,
            }
            self._ultimo_estado = est
            return dict(est)
        if self._ocupado.is_set() or (
            threading.current_thread() is not self._thread
            and self._fila is not None
            and not self._fila.empty()
        ):
            return self._estado_cache()
        if threading.current_thread() is self._thread:
            return self._estado_atual()
        fila = self._garantir_thread()
        retorno: queue.Queue = queue.Queue(maxsize=1)
        fila.put((self._estado_atual, retorno))
        try:
            ok, valor = retorno.get(timeout=0.4)
        except queue.Empty:
            return self._estado_cache()
        if ok:
            return valor
        raise valor

    def _abrir_sync(self, *, minimizado: bool = False, url: str = PORTAL_URL) -> dict:
        pagina = self._pagina_ativa()
        if pagina is not None:
            if minimizado:
                try:
                    self._definir_estado_janela(pagina, 'minimized')
                except Exception:
                    pass
            else:
                try:
                    self._definir_estado_janela(pagina, 'normal')
                except Exception:
                    pass
                try:
                    pagina.bring_to_front()
                except Exception:
                    pass
            return self._estado_atual()

        factory = self._playwright_factory
        if factory is None:
            try:
                from playwright.sync_api import sync_playwright
            except ModuleNotFoundError as erro:
                raise CapturaPendente(
                    'Instale as dependências do Playwright para usar a captura em segundo plano.'
                ) from erro
            factory = sync_playwright

        perfil_dir = self._obter_perfil_dir()
        try:
            perfil_dir.mkdir(parents=True, exist_ok=True)
            self._pw_cm = factory()
            self._playwright = self._pw_cm.start()
            chromium = self._playwright.chromium
            if hasattr(chromium, 'launch_persistent_context'):
                try:
                    self._context = chromium.launch_persistent_context(
                        user_data_dir=str(perfil_dir),
                        channel='msedge',
                        headless=False,
                        accept_downloads=True,
                        locale='pt-BR',
                    )
                except TypeError:
                    self._context = chromium.launch_persistent_context(
                        user_data_dir=str(perfil_dir),
                        channel='msedge',
                        headless=False,
                        accept_downloads=True,
                    )
                self._browser = getattr(self._context, 'browser', None)
                abertas = [p for p in self._context.pages if not p.is_closed()]
                self._page = abertas[0] if abertas else self._context.new_page()
            else:
                self._browser = chromium.launch(channel='msedge', headless=False)
                self._context = self._browser.new_context(accept_downloads=True)
                self._page = self._context.new_page()
            if minimizado:
                try:
                    self._definir_estado_janela(self._page, 'minimized')
                except Exception:
                    pass
            self._page.goto(url, wait_until='domcontentloaded', timeout=TIMEOUT_GOTO_MS)
        except Exception as erro:
            self._limpar_sessao()
            raise CapturaPendente('Não foi possível abrir o Microsoft Edge para a Agência Virtual.') from erro
        return self._estado_atual()

    def abrir(self, *, minimizado: bool = False, url: str = PORTAL_URL) -> dict:
        return self._executar(lambda: self._abrir_sync(minimizado=minimizado, url=url))

    def _esconder_sync(self) -> dict:
        pagina = self._pagina_ativa()
        if pagina is not None:
            try:
                self._definir_estado_janela(pagina, 'minimized')
            except Exception as erro:
                raise CapturaPendente('Não foi possível minimizar a janela do portal.') from erro
        return self._estado_atual()

    def esconder(self) -> dict:
        return self._executar(self._esconder_sync)

    def _fechar_sync(self) -> dict:
        self._limpar_sessao()
        return self._estado_atual()

    def fechar(self) -> dict:
        if (
            self._browser is None
            and self._context is None
            and (self._thread is None or not self._thread.is_alive())
        ):
            self._limpar_sessao()
            return {
                'disponivel': playwright_disponivel(),
                'sessao_aberta': False,
                'autenticado': False,
                'url_portal': False,
            }
        return self._executar(self._fechar_sync)

    @staticmethod
    def _fechar_avisos_portal(pagina) -> bool:
        def tentar(candidatos) -> bool:
            clicou = False
            try:
                total = min(candidatos.count(), 3)
                for idx in range(total):
                    botao = candidatos.nth(idx)
                    try:
                        if botao.is_visible() and botao.is_enabled():
                            _clicar_seguro(botao, timeout=3_000)
                            sleep(0.25)
                            clicou = True
                    except Exception:
                        continue
            except Exception:
                pass
            return clicou

        if tentar(pagina.get_by_role('button', name=PADRAO_BOTAO_AVISO)):
            return True
        if tentar(
            pagina.locator('button, a, [role="button"], [role="dialog"] div, .modal div').filter(
                has_text=PADRAO_BOTAO_AVISO
            )
        ):
            return True
        try:
            aviso_modal = pagina.get_by_text(PADRAO_TEXTO_AVISO)
            if aviso_modal.count() > 0 and aviso_modal.first.is_visible():
                return tentar(pagina.get_by_text(PADRAO_BOTAO_AVISO))
        except Exception:
            pass
        return False

    @staticmethod
    def _modal_selecao_aberto(pagina) -> bool:
        try:
            titulo = pagina.get_by_text(PADRAO_MODAL_SELECAO)
            return titulo.count() > 0 and titulo.first.is_visible()
        except Exception:
            return False

    @staticmethod
    def _fechar_modal_selecao(pagina) -> bool:
        if not SessaoPortal._modal_selecao_aberto(pagina):
            return False

        tentou = False

        def clicar_fechar(candidatos) -> bool:
            nonlocal tentou
            try:
                total = min(candidatos.count(), 3)
                for idx in range(total):
                    botao = candidatos.nth(idx)
                    try:
                        if botao.is_visible() and botao.is_enabled():
                            tentou = True
                            _clicar_seguro(botao, timeout=3_000)
                            sleep(0.25)
                            if not SessaoPortal._modal_selecao_aberto(pagina):
                                return True
                    except Exception:
                        continue
            except Exception:
                pass
            return False

        if clicar_fechar(pagina.get_by_role('button', name=PADRAO_FECHAR_MODAL)):
            return True
        if clicar_fechar(pagina.locator('button[aria-label*="fechar" i], button[aria-label*="close" i]')):
            return True

        try:
            titulo = pagina.get_by_text(PADRAO_MODAL_SELECAO)
            if titulo.count() > 0:
                alvo_titulo = titulo.first
                for caminho in ('xpath=..', 'xpath=../..'):
                    try:
                        cabecalho = alvo_titulo.locator(caminho)
                        if cabecalho.count() == 0:
                            continue
                        botoes = cabecalho.first.locator('button, [role="button"], svg')
                        total_botoes = min(botoes.count(), 6)
                        for idx in range(total_botoes - 1, -1, -1):
                            botao = botoes.nth(idx)
                            try:
                                if botao.is_visible():
                                    tentou = True
                                    _clicar_seguro(botao, timeout=3_000)
                                    sleep(0.25)
                                    if not SessaoPortal._modal_selecao_aberto(pagina):
                                        return True
                            except Exception:
                                continue
                    except Exception:
                        continue
        except Exception:
            pass

        teclado = getattr(pagina, 'keyboard', None)
        if teclado is not None:
            try:
                teclado.press('Escape')
                tentou = True
                sleep(0.25)
            except Exception:
                pass
        return tentou

    @staticmethod
    def _filtrar_modal_selecao(pagina, matricula: str) -> None:
        try:
            campos = pagina.locator(
                'input[placeholder*="matr" i], input[placeholder*="CEP" i], input[type="search"]'
            )
            for idx in range(min(campos.count(), 3)):
                campo = campos.nth(idx)
                try:
                    if campo.is_visible():
                        try:
                            campo.fill(matricula, timeout=5_000)
                        except TypeError:
                            campo.fill(matricula)
                        sleep(0.4)
                        return
                except Exception:
                    continue
        except Exception:
            pass

    @staticmethod
    def _coletar_botoes_visiveis(pagina) -> list[str]:
        visiveis: list[str] = []
        vistos: set[str] = set()
        try:
            elementos = pagina.locator('button, [role="button"], a')
            total = min(elementos.count(), 60)
            for idx in range(total):
                elem = elementos.nth(idx)
                try:
                    if not elem.is_visible():
                        continue
                    texto = ' '.join(elem.inner_text().split())[:60]
                except Exception:
                    continue
                if texto and texto not in vistos:
                    vistos.add(texto)
                    visiveis.append(texto)
                    if len(visiveis) >= 35:
                        break
        except Exception:
            pass
        return visiveis

    @staticmethod
    def _aguardar_carregamento_portal(pagina, limite_segundos: float | None = None) -> None:
        prazo = monotonic() + (ESPERA_CARREGAMENTO_S if limite_segundos is None else limite_segundos)
        while monotonic() < prazo:
            try:
                indicadores = pagina.locator(_SELETOR_LOADING)
                total = min(indicadores.count(), 5)
                visivel = False
                for idx in range(total):
                    try:
                        if indicadores.nth(idx).is_visible():
                            visivel = True
                            break
                    except Exception:
                        continue
                if not visivel:
                    return
            except Exception:
                return
            sleep(0.3)

    def _registrar_log_captura(self, matricula: str, etapa: str, detalhe: str) -> None:
        try:
            caminho_log = self._obter_perfil_dir().parent / 'captura.log'
            caminho_log.parent.mkdir(parents=True, exist_ok=True)
            linha = f'{datetime.now(UTC).isoformat(timespec="seconds")} [{matricula}] ({etapa}) {detalhe}\n'
            with caminho_log.open('a', encoding='utf-8') as arq:
                arq.write(linha)
        except OSError:
            pass

    def _obter_chave_ia_ativa(self) -> str:
        chave = ''
        if callable(self.obter_chave_ia):
            try:
                chave = (self.obter_chave_ia() or '').strip()
            except Exception:
                chave = ''
        return chave or os.getenv('GEMINI_API_KEY', '').strip()

    @staticmethod
    def _executar_acao_ia(pagina, acao: str, texto: str) -> bool:
        if acao == 'pressionar_escape':
            teclado = getattr(pagina, 'keyboard', None)
            if teclado is None:
                return False
            try:
                teclado.press('Escape')
                sleep(0.3)
                return True
            except Exception:
                return False

        if acao == 'navegar_faturas':
            try:
                pagina.goto(FATURAS_URL, wait_until='domcontentloaded', timeout=TIMEOUT_GOTO_MS)
                sleep(0.4)
                return True
            except Exception:
                return False

        if acao == 'clicar_texto' and texto:
            padrao = re.compile(rf'^\s*{re.escape(texto)}\s*$', re.IGNORECASE)
            candidatos_grupos = []
            try:
                candidatos_grupos.append(pagina.get_by_role('button', name=padrao))
            except Exception:
                pass
            try:
                candidatos_grupos.append(pagina.get_by_text(padrao))
            except Exception:
                pass
            for grupo in candidatos_grupos:
                try:
                    for idx in range(min(grupo.count(), 3)):
                        alvo = grupo.nth(idx)
                        try:
                            if alvo.is_visible() and alvo.is_enabled():
                                _clicar_seguro(alvo, timeout=4_000)
                                sleep(0.35)
                                return True
                        except Exception:
                            continue
                except Exception:
                    continue
        return False

    def _capturar_screenshot_ia(self, pagina) -> bytes | None:
        try:
            if urlsplit(pagina.url).path.startswith('/entrar'):
                return None
        except Exception:
            return None
        try:
            try:
                return pagina.screenshot(type='png', timeout=5_000)
            except TypeError:
                return pagina.screenshot(type='png')
        except Exception:
            return None

    def _tentar_destravar_com_ia(self, pagina, contexto: str) -> bool:
        chave = self._obter_chave_ia_ativa()
        if not chave:
            return False
        png = self._capturar_screenshot_ia(pagina)
        if not png:
            return False
        sugestao = analisar_bloqueio_tela(
            chave, png, self._coletar_botoes_visiveis(pagina), contexto,
        )
        if not sugestao:
            return False
        return self._executar_acao_ia(pagina, sugestao['acao'], sugestao['texto'])

    def _inspecionar_e_agir_com_ia(self, pagina, matricula: str, contexto: str) -> str | None:
        chave = self._obter_chave_ia_ativa()
        if not chave:
            return None
        png = self._capturar_screenshot_ia(pagina)
        if not png:
            return None
        inspecao = inspecionar_tela_portal(
            chave, png, self._coletar_botoes_visiveis(pagina), matricula, contexto,
        )
        if not inspecao:
            return None
        estado = inspecao['estado']
        self._registrar_log_captura(matricula, 'inspecao_ia', f"{estado}: {inspecao.get('motivo', '')}")
        if estado == 'bloqueado' and inspecao['acao'] != 'nenhuma':
            self._executar_acao_ia(pagina, inspecao['acao'], inspecao['texto'])
        return estado

    @staticmethod
    def _matricula_ativa(pagina, matricula: str) -> bool:
        troca = pagina.get_by_text(PADRAO_TROCA)
        if troca.count() == 0:
            return False
        alvo = troca.first
        padrao = re.compile(rf'(?<!\d){re.escape(matricula)}(?!\d)')
        caminho = 'xpath=..'
        for _ in range(6):
            try:
                ancestral = alvo.locator(caminho)
                if ancestral.count() > 0:
                    texto = ancestral.first.inner_text()
                    if len(texto) > 1200:
                        break
                    if len(PADRAO_MULTI_MATRICULA.findall(texto)) > 1:
                        break
                    if padrao.search(texto):
                        return True
            except Exception:
                break
            caminho += '/..'
        return False

    @staticmethod
    def _aguardar_troca_ou_login(pagina, limite_segundos: float) -> None:
        inicio = monotonic()
        prazo = inicio + limite_segundos
        tentativas_goto = 0
        while monotonic() < prazo:
            partes = urlsplit(pagina.url)
            if partes.hostname == PORTAL_HOST and partes.path.startswith('/entrar'):
                raise CapturaPendente(MSG_LOGIN_NECESSARIO)
            if partes.path == ROTA_FATURAS and pagina.get_by_text(PADRAO_TROCA).count() > 0:
                return
            if (
                partes.hostname == PORTAL_HOST
                and partes.path != ROTA_FATURAS
                and tentativas_goto < 2
                and (monotonic() - inicio) >= 2.0
            ):
                tentativas_goto += 1
                inicio = monotonic()
                try:
                    pagina.goto(FATURAS_URL, wait_until='domcontentloaded', timeout=TIMEOUT_GOTO_MS)
                except Exception:
                    pass
                continue
            sleep(0.3)
        if urlsplit(pagina.url).path.startswith('/entrar'):
            raise CapturaPendente(MSG_LOGIN_NECESSARIO)
        raise CapturaPendente('O portal não abriu a página de segunda via nesta sessão.')

    @staticmethod
    def _texto_do_cartao(botao) -> str:
        caminho = 'xpath=..'
        melhor = ''
        for _ in range(10):
            try:
                ancestral = botao.locator(caminho)
                if ancestral.count() == 0:
                    break
                alvo = ancestral.first
                try:
                    if alvo.get_by_role('button', name=PADRAO_BOTAO_FATURA).count() > 1:
                        break
                except Exception:
                    pass
                texto = alvo.inner_text()
                if len(texto) > 2500:
                    break
                if re.search(r'trocar\s+matr[ií]cula|emiss[aã]o\s+de\s+2', texto, re.IGNORECASE):
                    break
                melhor = texto
            except Exception:
                break
            caminho += '/..'
        return melhor

    @classmethod
    def _referencias_do_cartao(cls, botao, *, hoje: date | None = None) -> set[str]:
        texto = cls._texto_do_cartao(botao)
        return extrair_meses_cartao(texto, hoje=hoje) if texto else set()

    @classmethod
    def _inspecionar_cartoes_fatura(
        cls, pagina, permitidas: set[str], *, hoje: date | None = None,
    ) -> tuple[list, int, list[dict]]:
        candidatos = pagina.get_by_role('button', name=PADRAO_BOTAO_FATURA)
        total = candidatos.count()
        habilitados = 0
        selecionados = []
        resumos: list[dict] = []
        for indice in range(total):
            botao = candidatos.nth(indice)
            try:
                if not botao.is_enabled():
                    continue
            except Exception:
                continue
            habilitados += 1
            texto_card = cls._texto_do_cartao(botao)
            if texto_card:
                resumo = extrair_resumo_cartao(texto_card, hoje=hoje)
                refs_card = resumo['meses']
            else:
                resumo = {
                    'referencia': None,
                    'vencimento': None,
                    'valor': None,
                    'atrasada': False,
                }
                refs_card = set()
            resumos.append({
                'referencia': resumo['referencia'],
                'vencimento': resumo['vencimento'],
                'valor': resumo['valor'],
                'atrasada': bool(resumo['atrasada']),
            })
            if refs_card and refs_card.isdisjoint(permitidas):
                continue
            selecionados.append(botao)
        return selecionados, habilitados, resumos

    @classmethod
    def _localizar_botoes_fatura(
        cls, pagina, permitidas: set[str], *, hoje: date | None = None,
    ) -> tuple[list, int]:
        selecionados, habilitados, _ = cls._inspecionar_cartoes_fatura(pagina, permitidas, hoje=hoje)
        return selecionados, habilitados

    @classmethod
    def _assinatura_tela_faturas(cls, pagina, *, hoje: date | None = None) -> tuple:
        try:
            _, total, resumos = cls._inspecionar_cartoes_fatura(pagina, set(), hoje=hoje)
            if total > 0 and resumos:
                return (
                    'cartoes',
                    tuple(
                        (r.get('referencia'), r.get('vencimento'), r.get('valor'), bool(r.get('atrasada')))
                        for r in resumos
                    ),
                )
        except Exception:
            pass
        try:
            aviso = pagina.get_by_text(PADRAO_SEM_FATURAS)
            for idx in range(aviso.count()):
                if aviso.nth(idx).is_visible():
                    texto = ' '.join(aviso.nth(idx).inner_text().split())[:200]
                    return ('sem_faturas', texto)
        except Exception:
            pass
        return ('vazio', ())

    def _capturar_uma_vez(
        self,
        matricula: str,
        condominio: str,
        destino: Path,
        *,
        hoje: date | None = None,
        alvo: dict | None = None,
        estado_exec: dict | None = None,
    ) -> list[Path]:
        exec_info = estado_exec if estado_exec is not None else {'etapa': 'início'}
        self._ultimos_resumos.pop(matricula, None)

        exec_info['etapa'] = 'abrir página de segunda via'
        pagina = self._pagina_ativa()
        if pagina is None:
            self._abrir_sync(minimizado=True, url=FATURAS_URL)
            pagina = self._pagina_ativa()
            if pagina is None:
                raise CapturaPendente('Não foi possível abrir o Microsoft Edge para a Agência Virtual.')
        partes = urlsplit(pagina.url)
        if partes.hostname == PORTAL_HOST and partes.path.startswith('/entrar'):
            raise CapturaPendente(MSG_LOGIN_NECESSARIO)

        if partes.path != ROTA_FATURAS:
            try:
                pagina.goto(FATURAS_URL, wait_until='domcontentloaded', timeout=TIMEOUT_GOTO_MS)
            except Exception as erro:
                raise CapturaPendente('Não foi possível acessar a página de segunda via no portal.') from erro

        self._aguardar_troca_ou_login(pagina, ESPERA_PAGINA_S)
        self._aguardar_carregamento_portal(pagina)
        self._fechar_avisos_portal(pagina)

        ia_usos = 0

        def tem_chave_ia() -> bool:
            return bool(self._obter_chave_ia_ativa())

        def tentar_ia(contexto: str) -> bool:
            nonlocal ia_usos
            if ia_usos >= 3 or not tem_chave_ia():
                return False
            ia_usos += 1
            return self._tentar_destravar_com_ia(pagina, contexto)

        def inspecionar_ia(contexto: str) -> str | None:
            nonlocal ia_usos
            if ia_usos >= 3 or not tem_chave_ia():
                return None
            ia_usos += 1
            return self._inspecionar_e_agir_com_ia(pagina, matricula, contexto)

        trocou_matricula = False
        assinatura_anterior: tuple | None = None

        if self._matricula_ativa(pagina, matricula):
            self._fechar_modal_selecao(pagina)
            self._fechar_avisos_portal(pagina)
        else:
            assinatura_anterior = self._assinatura_tela_faturas(pagina, hoje=hoje)
            trocou_matricula = True
            if not self._modal_selecao_aberto(pagina):
                exec_info['etapa'] = 'abrir troca de matrícula'
                troca = pagina.get_by_text(PADRAO_TROCA)
                if troca.count() == 0:
                    raise CapturaPendente('O controle de troca de matrícula não foi localizado no portal.')
                _clicar_seguro(
                    troca.first,
                    pagina=pagina,
                    fallback_ia=lambda: tentar_ia(f'Tentando abrir TROCAR MATRÍCULA para {matricula}'),
                )

            exec_info['etapa'] = 'localizar matrícula no modal'
            self._filtrar_modal_selecao(pagina, matricula)

            padrao_opcao = re.compile(rf'^\s*Matr[ií]cula\D{{0,12}}(?<!\d){re.escape(matricula)}(?!\d)', re.IGNORECASE)
            itens = pagina.locator('li, [role="listitem"], [role="option"]').filter(has_text=padrao_opcao)
            prazo_lista = monotonic() + ESPERA_LISTA_S
            encontrado = None
            alvo_itens = itens
            while monotonic() < prazo_lista:
                qtd = itens.count()
                if qtd == 1:
                    encontrado = itens.first
                    alvo_itens = itens
                    break
                if qtd > 1:
                    raise CapturaPendente('O portal mostrou mais de uma opção para a matrícula. Nenhuma fatura foi baixada.')
                if self._modal_selecao_aberto(pagina):
                    try:
                        itens_texto = pagina.get_by_text(padrao_opcao)
                        qtd_texto = itens_texto.count()
                    except Exception:
                        qtd_texto = 0
                    if qtd_texto > 1:
                        raise CapturaPendente('O portal mostrou mais de uma opção para a matrícula. Nenhuma fatura foi baixada.')
                    if qtd_texto == 1:
                        encontrado = itens_texto.first
                        alvo_itens = itens_texto
                        break
                sleep(0.3)
            if encontrado is None:
                raise CapturaPendente(
                    'O número cadastrado não foi encontrado nesta sessão da Agência Virtual. Nenhuma fatura foi emitida.'
                )

            exec_info['etapa'] = 'selecionar matrícula no modal'
            self._fechar_avisos_portal(pagina)
            _rolar_seguro(encontrado)
            _clicar_seguro(
                encontrado,
                pagina=pagina,
                fallback_ia=lambda: tentar_ia(f'Tentando selecionar a matrícula {matricula} no modal'),
            )

            exec_info['etapa'] = 'confirmar matrícula ativa'
            inicio_confirmacao = monotonic()
            prazo_confirmacao = inicio_confirmacao + ESPERA_CONFIRMACAO_S
            redirecionou_para_faturas = False
            reclicado = False
            ia_confirmacao = False
            while monotonic() < prazo_confirmacao:
                self._fechar_avisos_portal(pagina)
                path_atual = urlsplit(pagina.url).path
                if path_atual.startswith('/entrar'):
                    raise CapturaPendente(MSG_LOGIN_NECESSARIO)
                if self._matricula_ativa(pagina, matricula):
                    self._fechar_modal_selecao(pagina)
                    self._fechar_avisos_portal(pagina)
                    if path_atual != ROTA_FATURAS:
                        try:
                            pagina.goto(FATURAS_URL, wait_until='domcontentloaded', timeout=TIMEOUT_GOTO_MS)
                        except Exception:
                            pass
                        self._aguardar_troca_ou_login(pagina, ESPERA_PAGINA_S)
                    break
                if (
                    path_atual != ROTA_FATURAS
                    and not redirecionou_para_faturas
                    and (monotonic() - inicio_confirmacao) >= 4.0
                ):
                    redirecionou_para_faturas = True
                    try:
                        pagina.goto(FATURAS_URL, wait_until='domcontentloaded', timeout=TIMEOUT_GOTO_MS)
                    except Exception:
                        pass
                    continue
                if not reclicado and (monotonic() - inicio_confirmacao) >= 12.0:
                    reclicado = True
                    try:
                        if alvo_itens.count() == 1:
                            _clicar_seguro(encontrado, pagina=pagina)
                    except Exception:
                        pass
                if not ia_confirmacao and (monotonic() - inicio_confirmacao) >= 15.0:
                    ia_confirmacao = True
                    tentar_ia(f'Aguardando confirmação da matrícula ativa {matricula}')
                sleep(0.3)
            else:
                raise CapturaPendente('O portal não confirmou a matrícula ativa. Nenhuma fatura foi baixada.')

        if urlsplit(pagina.url).path.startswith('/entrar'):
            raise CapturaPendente(MSG_LOGIN_NECESSARIO)
        if urlsplit(pagina.url).path != ROTA_FATURAS:
            exec_info['etapa'] = 'abrir página de segunda via'
            try:
                pagina.goto(FATURAS_URL, wait_until='domcontentloaded', timeout=TIMEOUT_GOTO_MS)
            except Exception:
                pass
            self._aguardar_troca_ou_login(pagina, ESPERA_PAGINA_S)

        exec_info['etapa'] = 'aguardar carregamento das faturas'
        if trocou_matricula:
            try:
                if hasattr(pagina, 'wait_for_load_state'):
                    pagina.wait_for_load_state('networkidle', timeout=3_000)
            except Exception:
                pass
        self._aguardar_carregamento_portal(pagina)
        self._fechar_modal_selecao(pagina)
        self._fechar_avisos_portal(pagina)

        if trocou_matricula and assinatura_anterior and assinatura_anterior[0] != 'vazio':
            limite_troca = ESPERA_ATUALIZACAO_TROCA_S if assinatura_anterior[0] == 'sem_faturas' else max(ESPERA_ATUALIZACAO_TROCA_S, 10.0)
            prazo_atualizacao = monotonic() + limite_troca
            atualizou_dom = False
            while monotonic() < prazo_atualizacao:
                self._aguardar_carregamento_portal(pagina)
                self._fechar_modal_selecao(pagina)
                self._fechar_avisos_portal(pagina)
                if self._assinatura_tela_faturas(pagina, hoje=hoje) != assinatura_anterior:
                    atualizou_dom = True
                    break
                sleep(0.3)
            if not atualizou_dom and assinatura_anterior[0] == 'cartoes' and hasattr(pagina, 'wait_for_load_state'):
                try:
                    pagina.goto(FATURAS_URL, wait_until='domcontentloaded', timeout=TIMEOUT_GOTO_MS)
                    self._aguardar_troca_ou_login(pagina, ESPERA_PAGINA_S)
                    pagina.wait_for_load_state('networkidle', timeout=3_000)
                except Exception:
                    pass
                self._aguardar_carregamento_portal(pagina)
                self._fechar_modal_selecao(pagina)
                self._fechar_avisos_portal(pagina)

        permitidas = referencias_permitidas(hoje)
        conjunto_permitidas = set(permitidas)
        if alvo:
            alvo_refs, alvo_vencs = alvo_referencias_e_vencimentos(alvo, hoje=hoje)
            meses_card = (alvo_refs or set()) | (alvo_vencs or set())
            meses_filtro_card = meses_card or conjunto_permitidas
        else:
            alvo_refs = None
            alvo_vencs = None
            meses_filtro_card = conjunto_permitidas

        def ler_aviso_sem_faturas() -> None:
            aviso = pagina.get_by_text(PADRAO_SEM_FATURAS)
            if aviso.count() > 0:
                for idx in range(aviso.count()):
                    try:
                        if aviso.nth(idx).is_visible():
                            texto_lido = ' '.join(aviso.nth(idx).inner_text().split())[:200]
                            if texto_lido:
                                raise SemFaturas(f'Faturas em dia: {texto_lido}')
                            raise SemFaturas('Faturas em dia (sem faturas em aberto).')
                    except SemFaturas:
                        raise
                    except Exception:
                        continue

        inicio_faturas = monotonic()
        prazo_faturas = inicio_faturas + ESPERA_FATURAS_S
        botoes: list = []
        total_botoes = 0
        resumos_cartoes: list[dict] = []
        ia_faturas = False
        extensoes_carregando = 0
        limite_gatilho_ia = min(12.0, ESPERA_FATURAS_S * 0.4)

        while monotonic() < prazo_faturas:
            self._fechar_modal_selecao(pagina)
            self._fechar_avisos_portal(pagina)
            try:
                if self._matricula_ativa(pagina, matricula):
                    botoes, total_botoes, resumos_cartoes = self._inspecionar_cartoes_fatura(
                        pagina, meses_filtro_card, hoje=hoje,
                    )
                    if total_botoes > 0:
                        break
                    if monotonic() - inicio_faturas >= min(ESPERA_SEM_FATURAS_S, ESPERA_FATURAS_S * 0.35):
                        ler_aviso_sem_faturas()
            except SemFaturas:
                raise
            except Exception:
                pass
            if not ia_faturas and (monotonic() - inicio_faturas) >= limite_gatilho_ia:
                ia_faturas = True
                estado_ia = inspecionar_ia(f'Procurando botões de 2ª via da matrícula {matricula}')
                if estado_ia == 'carregando' and extensoes_carregando < 1:
                    extensoes_carregando += 1
                    prazo_faturas = max(prazo_faturas, monotonic() + EXTENSAO_CARREGAMENTO_S)
                    sleep(PAUSA_CARREGAMENTO_IA_S)
                    continue
                if estado_ia == 'faturas_em_dia' and self._matricula_ativa(pagina, matricula):
                    raise SemFaturas('Faturas em dia (confirmado visualmente no portal).')
                if estado_ia == 'login':
                    raise CapturaPendente(MSG_LOGIN_NECESSARIO)
                if estado_ia in {'com_faturas', 'bloqueado'}:
                    sleep(0.5)
                    continue
            sleep(0.3)

        if total_botoes == 0 and tem_chave_ia():
            estado_final = inspecionar_ia(f'Conferência final da tela antes de encerrar ({matricula})')
            if estado_final == 'faturas_em_dia' and self._matricula_ativa(pagina, matricula):
                raise SemFaturas('Faturas em dia (confirmado visualmente no portal).')
            if estado_final == 'login':
                raise CapturaPendente(MSG_LOGIN_NECESSARIO)
            if estado_final in {'carregando', 'com_faturas', 'bloqueado'}:
                if estado_final == 'carregando':
                    sleep(PAUSA_CARREGAMENTO_IA_S)
                self._aguardar_carregamento_portal(pagina)
                self._fechar_modal_selecao(pagina)
                self._fechar_avisos_portal(pagina)
                try:
                    if self._matricula_ativa(pagina, matricula):
                        botoes, total_botoes, resumos_cartoes = self._inspecionar_cartoes_fatura(
                            pagina, meses_filtro_card, hoje=hoje,
                        )
                        if total_botoes == 0:
                            ler_aviso_sem_faturas()
                except SemFaturas:
                    raise
                except Exception:
                    pass

        vencidas = [r for r in resumos_cartoes if r.get('atrasada')]
        self._ultimos_resumos[matricula] = {
            'cartoes': resumos_cartoes,
            'vencidas': vencidas,
        }

        def erro_vencidas_fora_periodo() -> CapturaPendente | None:
            if not vencidas:
                return None
            itens_fmt = '; '.join(formatar_resumo_fatura(v) for v in vencidas[:4])
            if len(vencidas) > 4:
                itens_fmt += '…'
            rot = '1 fatura vencida' if len(vencidas) == 1 else f'{len(vencidas)} faturas vencidas'
            ultima_raw = (alvo or {}).get('ultima_ref_paga') or (alvo or {}).get('ultimo_venc_pago')
            ultima_br = formatar_mes_br(ultima_raw) if ultima_raw else None
            if ultima_br and any(
                v.get('referencia') and v['referencia'] <= ultima_raw for v in vencidas
            ):
                return CapturaPendente(
                    f'Divergência Superlógica × Portal: consta paga até {ultima_br} no Superlógica, '
                    f'mas há {rot} em atraso no portal ({itens_fmt}).'
                )
            if ultima_br:
                return CapturaPendente(
                    f'Última paga no Superlógica: {ultima_br} · Portal com {rot} em atraso: {itens_fmt}.'
                )
            return CapturaPendente(f'Possui {rot} no portal fora do período: {itens_fmt}.')

        if total_botoes == 0:
            raise CapturaPendente(
                'O portal não exibiu faturas nem confirmou que está em dia. Nenhuma fatura foi emitida.'
            )
        if not botoes:
            pendencia_vencida = erro_vencidas_fora_periodo()
            if pendencia_vencida is not None:
                raise pendencia_vencida
            raise SemFaturas(mensagem_sem_faturas(alvo, permitidas, faturas_abertas=resumos_cartoes))

        exec_info['etapa'] = 'baixar PDF da fatura'
        salvos_na_pasta = pdfs_salvos_da_matricula(destino, condominio, matricula)
        salvos: list[Path] = []
        for botao in botoes:
            texto_btn = self._texto_do_cartao(botao)
            if texto_btn and salvos_na_pasta:
                resumo_btn = extrair_resumo_cartao(texto_btn, hoje=hoje)
                ja_existente = encontrar_pdf_ja_salvo(salvos_na_pasta, resumo_btn)
                if ja_existente is not None:
                    if ja_existente not in salvos:
                        salvos.append(ja_existente)
                    continue
            self._fechar_modal_selecao(pagina)
            self._fechar_avisos_portal(pagina)
            _aguardar_loader_sumir(pagina, limite_s=15.0)
            _rolar_seguro(botao)
            with pagina.expect_download(timeout=TIMEOUT_DOWNLOAD_MS) as download_info:
                _clicar_seguro(
                    botao,
                    pagina=pagina,
                    fechar_selecao=True,
                    fallback_ia=lambda: tentar_ia(f'Tentando clicar no botão de 2ª via da matrícula {matricula}'),
                )
            download = download_info.value

            with NamedTemporaryFile(suffix='.pdf', delete=False) as temp:
                caminho_temp = Path(temp.name)
            try:
                download.save_as(str(caminho_temp))
                with caminho_temp.open('rb') as entrada:
                    conteudo = entrada.read(MAX_BYTES + 1)
                if len(conteudo) > MAX_BYTES:
                    raise ValueError('A fatura ultrapassa o limite de 15 MB.')
                leitura = ler_pdf(conteudo)
                hoje_iso = (hoje or date.today()).isoformat()
                if leitura.vencimento and leitura.vencimento < hoje_iso:
                    pares_vencidos = {(v.get('referencia'), v.get('vencimento')) for v in vencidas}
                    if (leitura.competencia, leitura.vencimento) not in pares_vencidos:
                        vencidas.append({
                            'referencia': leitura.competencia,
                            'vencimento': leitura.vencimento,
                            'valor': None,
                            'atrasada': True,
                        })
                        self._ultimos_resumos[matricula] = {
                            'cartoes': resumos_cartoes,
                            'vencidas': list(vencidas),
                        }
                if fatura_corresponde_alvo(
                    leitura, alvo_refs, alvo_vencs, conjunto_permitidas, hoje=hoje or date.today(),
                ):
                    salvo = salvar_pdf(caminho_temp, destino, condominio, matricula)
                    if salvo not in salvos:
                        salvos.append(salvo)
            finally:
                caminho_temp.unlink(missing_ok=True)

        if not salvos:
            pendencia_vencida = erro_vencidas_fora_periodo()
            if pendencia_vencida is not None:
                raise pendencia_vencida
            raise SemFaturas(mensagem_sem_faturas(alvo, permitidas, faturas_abertas=resumos_cartoes))
        return salvos

    def _capturar_sync(
        self,
        matricula: str,
        condominio: str,
        destino: Path,
        *,
        hoje: date | None = None,
        alvo: dict | None = None,
    ) -> list[Path]:
        for tentativa in range(2):
            estado_exec = {'etapa': 'abrir página de segunda via'}
            try:
                return self._capturar_uma_vez(
                    matricula, condominio, destino, hoje=hoje, alvo=alvo, estado_exec=estado_exec,
                )
            except (SemFaturas, ValueError, OSError):
                raise
            except CapturaPendente as erro:
                etapa = estado_exec['etapa']
                self._registrar_log_captura(matricula, etapa, f'CapturaPendente: {erro}')
                pode_retentar_carregamento = (
                    tentativa == 0
                    and etapa == 'aguardar carregamento das faturas'
                    and 'não exibiu faturas' in str(erro)
                )
                if not pode_retentar_carregamento:
                    raise
                pagina_atual = self._pagina_ativa()
                if pagina_atual is not None:
                    try:
                        pagina_atual.goto(FATURAS_URL, wait_until='domcontentloaded', timeout=TIMEOUT_GOTO_MS)
                    except Exception:
                        pass
                sleep(ESPERA_RETRY_S)
            except Exception as erro:
                etapa = estado_exec['etapa']
                self._registrar_log_captura(matricula, etapa, f'{type(erro).__name__}: {erro}')
                if tentativa == 0:
                    pagina_atual = self._pagina_ativa()
                    if pagina_atual is not None:
                        try:
                            if urlsplit(pagina_atual.url).path.startswith('/entrar'):
                                raise CapturaPendente(MSG_LOGIN_NECESSARIO) from erro
                            pagina_atual.goto(FATURAS_URL, wait_until='domcontentloaded', timeout=TIMEOUT_GOTO_MS)
                        except CapturaPendente:
                            raise
                        except Exception:
                            pass
                    sleep(ESPERA_RETRY_S)
                    continue
                raise CapturaPendente(
                    f'A Agência Virtual não respondeu durante a consulta desta matrícula (etapa: {etapa}).'
                ) from erro

    def capturar(
        self,
        matricula: str,
        condominio: str,
        destino: Path,
        *,
        hoje: date | None = None,
        alvo: dict | None = None,
    ) -> list[Path]:
        return self._executar(
            lambda: self._capturar_sync(matricula, condominio, destino, hoje=hoje, alvo=alvo)
        )


MAX_NAVEGADORES_PARALELOS = 3


class PoolSessoesPortal:
    """Gerencia 1 a 3 instâncias isoladas do Edge com perfis/logins persistentes."""

    def __init__(self, principal: SessaoPortal):
        self._principal = principal
        self._extras: dict[int, SessaoPortal] = {}
        self._trava = threading.Lock()

    def _obter_chave_ia(self) -> str | None:
        provedor = self._principal.obter_chave_ia
        return provedor() if provedor else None

    def obter(self, indice: int) -> SessaoPortal:
        if indice <= 1:
            return self._principal
        with self._trava:
            sessao = self._extras.get(indice)
            if sessao is None:
                base = self._principal._perfil_dir
                perfil_extra = base.parent / f'{base.name}_{indice}'
                sessao = SessaoPortal(perfil_dir=perfil_extra, obter_chave_ia=self._obter_chave_ia)
                self._extras[indice] = sessao
            return sessao

    def sessoes(self, quantidade: int) -> list[SessaoPortal]:
        qtd = max(1, min(MAX_NAVEGADORES_PARALELOS, int(quantidade)))
        return [self.obter(i) for i in range(1, qtd + 1)]

    def abertas(self) -> list[SessaoPortal]:
        with self._trava:
            extras = list(self._extras.values())
        return [self._principal, *extras]

    def abrir(self, quantidade: int = 1) -> list[dict]:
        return [sessao.abrir() for sessao in self.sessoes(quantidade)]

    def esconder(self) -> None:
        self._principal.esconder()
        with self._trava:
            extras = list(self._extras.values())
        for sessao in extras:
            if sessao.estado().get('sessao_aberta'):
                try:
                    sessao.esconder()
                except Exception:
                    pass

    def fechar(self) -> None:
        self._principal.fechar()
        with self._trava:
            extras = list(self._extras.values())
        for sessao in extras:
            try:
                sessao.fechar()
            except Exception:
                pass

    def estados(self, quantidade: int = 1) -> list[dict]:
        return [sessao.estado() for sessao in self.sessoes(quantidade)]


sessao_portal = SessaoPortal()
pool_portal = PoolSessoesPortal(sessao_portal)
atexit.register(pool_portal.fechar)
