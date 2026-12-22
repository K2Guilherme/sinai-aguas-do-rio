import re
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pymupdf

import sinai.sessao_portal as sessao_portal
from sinai.sessao_portal import CapturaPendente, SemFaturas, SessaoPortal


def criar_pdf_fatura(matricula: str, referencia: str = '11/2026', vencimento: str | None = None) -> bytes:
    with pymupdf.open() as doc:
        pagina = doc.new_page()
        pagina.insert_text((50, 50), 'Agencia Virtual Aguas do Rio')
        pagina.insert_text((50, 80), f'Matricula: {matricula}')
        pagina.insert_text((50, 110), f'Referencia: {referencia}')
        if vencimento:
            pagina.insert_text((50, 140), f'Vencimento: {vencimento}')
        return doc.tobytes()


class FakeLocator:
    def __init__(
        self,
        *,
        texts: list[str] | None = None,
        enabled: bool = True,
        visible: bool = True,
        on_click=None,
        ancestors: dict[str, str] | None = None,
        items: list['FakeLocator'] | None = None,
    ):
        self._texts = texts or []
        self._enabled = enabled
        self._visible = visible
        self._on_click = on_click
        self._ancestors = ancestors or {}
        self._items = items

    def count(self) -> int:
        if self._items is not None:
            return len(self._items)
        return len(self._texts)

    @property
    def first(self):
        return self.nth(0)

    def nth(self, idx: int):
        if self._items is not None:
            return self._items[idx]
        return FakeLocator(
            texts=[self._texts[idx]],
            enabled=self._enabled,
            visible=self._visible,
            on_click=self._on_click,
            ancestors=self._ancestors,
        )

    def filter(self, has_text: re.Pattern):
        filtrados = [texto for texto in self._texts if has_text.search(texto)]
        return FakeLocator(
            texts=filtrados,
            enabled=self._enabled,
            visible=self._visible,
            on_click=self._on_click,
            ancestors=self._ancestors,
        )

    def locator(self, selector: str):
        if selector in self._ancestors:
            return FakeLocator(texts=[self._ancestors[selector]])
        return FakeLocator(texts=[])

    def get_by_role(self, role: str, name: re.Pattern):
        if role == 'button' and self._texts:
            qtd = sum(1 for linha in self._texts[0].splitlines() if name.search(linha))
            return FakeLocator(texts=['EMITIR 2ª VIA'] * qtd)
        return FakeLocator(texts=[])

    def inner_text(self) -> str:
        return self._texts[0] if self._texts else ''

    def is_enabled(self) -> bool:
        return self._enabled

    def is_visible(self) -> bool:
        return self._visible

    def scroll_into_view_if_needed(self) -> None:
        return None

    def click(self, timeout: int | None = None) -> None:
        if self._on_click:
            self._on_click(self._texts[0] if self._texts else '')

    def fill(self, valor: str, timeout: int | None = None) -> None:
        if self._on_click:
            self._on_click(valor)


class FakeDownload:
    def __init__(self, pdf_bytes: bytes):
        self._pdf_bytes = pdf_bytes

    def save_as(self, path: str) -> None:
        Path(path).write_bytes(self._pdf_bytes)


class FakeDownloadContext:
    def __init__(self, get_bytes):
        self._get_bytes = get_bytes

    @property
    def value(self) -> FakeDownload:
        return FakeDownload(self._get_bytes())


class FakeCdp:
    def __init__(self, calls: list):
        self.calls = calls

    def send(self, method: str, params=None):
        self.calls.append((method, params))
        if method == 'Browser.getWindowForTarget':
            return {'windowId': 42}
        return {}

    def detach(self) -> None:
        self.calls.append(('detach', None))


class FakeKeyboard:
    def __init__(self, on_press):
        self._on_press = on_press

    def press(self, tecla: str) -> None:
        self._on_press(tecla)


class FakePage:
    def __init__(
        self,
        url: str = 'https://servicosonline.aguasdorio.com.br/faturas-segunda-via',
        *,
        redirect_on_goto: str | None = None,
        confirm_on_click: int = 1,
    ):
        self.url = url
        self.redirect_on_goto = redirect_on_goto
        self.confirm_on_click = confirm_on_click
        self.option_clicks = 0
        self.closed = False
        self.active_matricula = '111222333'
        self.modal_open = False
        self.selection_modal_open = False
        self.selection_modal_dismissed_count = 0
        self.email_banner_open = False
        self.search_filled: list[str] = []
        self.troca_clicks = 0
        self.alert_modal_open = False
        self.alert_dismissed_count = 0
        self.options = ['Matrícula 111222333', 'Matrícula 400159783']
        self.has_invoice_button = True
        self.no_invoice_message = ''
        self.pdf_bytes = b''
        self.invoice_cards: list[tuple[str, bytes]] = []
        self.clicked_cards: list[str] = []
        self.goto_calls: list[str] = []
        self.brought_to_front = False
        self.keyboard = FakeKeyboard(self._on_key_press)

    def _on_key_press(self, tecla: str) -> None:
        if tecla == 'Escape' and self.selection_modal_open:
            self.selection_modal_open = False
            self.modal_open = False
            self.selection_modal_dismissed_count += 1

    def is_closed(self) -> bool:
        return self.closed

    def screenshot(self, **_kwargs) -> bytes:
        return b'\x89PNG\r\n\x1a\nfake-png'

    def bring_to_front(self) -> None:
        self.brought_to_front = True

    def goto(self, url: str, **_kwargs) -> None:
        self.goto_calls.append(url)
        self.url = self.redirect_on_goto or url

    def get_by_text(self, pattern: re.Pattern):
        if self.selection_modal_open and pattern.search('Selecione uma matrícula'):
            def fechar_x(_txt):
                self.selection_modal_open = False
                self.modal_open = False
                self.selection_modal_dismissed_count += 1

            return FakeLocator(
                texts=['Selecione uma matrícula'],
                visible=True,
                items=[FakeLocator(texts=['Selecione uma matrícula'], visible=True)],
                ancestors={},
            )
        if pattern.search('TROCAR MATRÍCULA'):
            if self.url.endswith('/entrar'):
                return FakeLocator(texts=[])
            def clicar_troca(_t):
                self.troca_clicks += 1
                self.modal_open = True
                self.selection_modal_open = True

            return FakeLocator(
                texts=['TROCAR MATRÍCULA'],
                ancestors={'xpath=../..': f'Matrícula ativa {self.active_matricula} TROCAR MATRÍCULA'},
                on_click=clicar_troca,
            )
        if self.selection_modal_open or self.modal_open:
            filtrados = [opt for opt in self.options if pattern.search(opt)]
            if filtrados:
                def selecionar_texto(texto: str):
                    match = re.search(r'(\d{3,15})', texto)
                    if match:
                        self.active_matricula = match.group(1)
                    self.modal_open = False

                return FakeLocator(texts=filtrados, visible=True, on_click=selecionar_texto)
        if self.no_invoice_message and not self.alert_modal_open and pattern.search(self.no_invoice_message):
            return FakeLocator(texts=[self.no_invoice_message], visible=True)
        return FakeLocator(texts=[])

    def locator(self, selector: str):
        if 'placeholder*="matr"' in selector and (self.selection_modal_open or self.modal_open):
            return FakeLocator(
                texts=[''],
                visible=True,
                on_click=lambda val: self.search_filled.append(val),
            )
        if selector.startswith('li') and (self.modal_open or self.selection_modal_open):
            def selecionar(texto: str):
                self.option_clicks += 1
                if self.option_clicks < self.confirm_on_click:
                    return
                match = re.search(r'(\d{3,15})', texto)
                if match:
                    self.active_matricula = match.group(1)
                self.modal_open = False

            return FakeLocator(texts=self.options, on_click=selecionar)
        return FakeLocator(texts=[])

    def get_by_role(self, role: str, name: re.Pattern):
        if role == 'button' and self.alert_modal_open and name.search('OK'):
            def fechar_aviso(_txt):
                self.alert_modal_open = False
                self.alert_dismissed_count += 1

            return FakeLocator(texts=['OK'], enabled=True, visible=True, on_click=fechar_aviso)
        if role == 'button' and self.email_banner_open and name.search('AGORA NÃO'):
            return FakeLocator(
                texts=['AGORA NÃO'],
                enabled=True,
                visible=True,
                on_click=lambda _t: setattr(self, 'email_banner_open', False),
            )
        if role == 'button' and (self.alert_modal_open or self.selection_modal_open or self.email_banner_open):
            return FakeLocator(texts=[])
        if role == 'button' and self.invoice_cards and name.search('EMITIR 2ª VIA'):
            botoes = []
            for card_texto, card_pdf in self.invoice_cards:
                def clicar(_t, txt=card_texto, pdf=card_pdf):
                    self.clicked_cards.append(txt)
                    self.pdf_bytes = pdf

                botoes.append(
                    FakeLocator(
                        texts=['EMITIR 2ª VIA'],
                        enabled=True,
                        ancestors={'xpath=..': card_texto},
                        on_click=clicar,
                    )
                )
            return FakeLocator(items=botoes)
        if role == 'button' and self.has_invoice_button and name.search('EMITIR 2ª VIA'):
            return FakeLocator(texts=['EMITIR 2ª VIA'], enabled=True)
        return FakeLocator(texts=[])

    @contextmanager
    def expect_download(self, timeout: int = 25_000):
        yield FakeDownloadContext(lambda: self.pdf_bytes)


class FakeContext:
    def __init__(self, page: FakePage):
        self.pages = [page]
        self.cdp_calls: list = []
        self.closed = False

    def new_page(self) -> FakePage:
        return self.pages[0]

    def new_cdp_session(self, _page) -> FakeCdp:
        return FakeCdp(self.cdp_calls)

    def close(self) -> None:
        self.closed = True


class FakeBrowser:
    def __init__(self, context: FakeContext):
        self._context = context
        self.connected = True
        self.closed = False

    def is_connected(self) -> bool:
        return self.connected

    def new_context(self, **_kwargs) -> FakeContext:
        return self._context

    def close(self) -> None:
        self.closed = True
        self.connected = False


class FakePlaywright:
    def __init__(self, browser: FakeBrowser):
        self.chromium = self
        self._browser = browser
        self.stopped = False

    def launch(self, **_kwargs) -> FakeBrowser:
        return self._browser

    def stop(self) -> None:
        self.stopped = True


class FakePlaywrightCM:
    def __init__(self, pw):
        self._pw = pw

    def start(self):
        return self._pw


class FakePersistentPlaywright:
    def __init__(self, context: FakeContext):
        self.chromium = self
        self._context = context
        self.persistent_calls: list[dict] = []
        self.stopped = False

    def launch_persistent_context(self, **kwargs) -> FakeContext:
        self.persistent_calls.append(kwargs)
        return self._context

    def stop(self) -> None:
        self.stopped = True


class SessaoPortalTests(unittest.TestCase):
    def _criar_sessao(self, page: FakePage):
        tmpdir_perfil = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir_perfil.cleanup)
        context = FakeContext(page)
        browser = FakeBrowser(context)
        pw = FakePlaywright(browser)
        sessao = SessaoPortal(
            playwright_factory=lambda: FakePlaywrightCM(pw),
            perfil_dir=Path(tmpdir_perfil.name) / 'perfil-edge',
        )
        return sessao, context, browser, pw

    def test_troca_matricula_e_download_pdf_valido(self):
        page = FakePage(url='https://servicosonline.aguasdorio.com.br/inicio')
        page.active_matricula = '111222333'
        page.pdf_bytes = criar_pdf_fatura('400159783', '11/2026')
        sessao, context, browser, _pw = self._criar_sessao(page)

        try:
            sessao._browser = browser
            sessao._context = context
            sessao._page = page

            with tempfile.TemporaryDirectory() as tmpdir:
                salvos = sessao.capturar(
                    '400159783', 'Condominio Teste', Path(tmpdir), hoje=date(2026, 12, 9),
                )
                self.assertEqual(len(salvos), 1)
                self.assertTrue(salvos[0].is_file())
                self.assertEqual(salvos[0].name, 'Condominio Teste - REF 11-2026 - 400159783.pdf')
                self.assertEqual(salvos[0].read_bytes(), page.pdf_bytes)
                self.assertEqual(page.active_matricula, '400159783')
                self.assertTrue(page.goto_calls)
        finally:
            sessao.fechar()

    def test_filtra_janela_tres_meses_baixa_validas_e_ignora_antiga(self):
        page = FakePage()
        page.active_matricula = '400159783'
        pdf_08 = criar_pdf_fatura('400159783', '08/2026')
        pdf_11 = criar_pdf_fatura('400159783', '11/2026')
        pdf_12 = criar_pdf_fatura('400159783', '12/2026')
        page.invoice_cards = [
            ('Fatura Referência 08/2026 · Vencimento 15/08/2026', pdf_08),
            ('Fatura Referência 11/2026 · Vencimento 15/11/2026', pdf_11),
            ('Fatura Referência DEZ/2026 · Vencimento 15/12/2026', pdf_12),
        ]
        sessao, context, browser, _pw = self._criar_sessao(page)

        try:
            sessao._browser = browser
            sessao._context = context
            sessao._page = page

            with tempfile.TemporaryDirectory() as tmpdir:
                salvos = sessao.capturar(
                    '400159783', 'Condominio Teste', Path(tmpdir), hoje=date(2026, 12, 9),
                )
                self.assertEqual(len(salvos), 2)
                nomes = [arq.name for arq in salvos]
                self.assertTrue(any('REF 11-2026' in nome for nome in nomes))
                self.assertTrue(any('REF 12-2026' in nome for nome in nomes))
                self.assertFalse(any('REF 08-2026' in nome for nome in nomes))
                self.assertEqual(len(page.clicked_cards), 2)
                self.assertFalse(any('08/2026' in card for card in page.clicked_cards))
        finally:
            sessao.fechar()

    def test_card_layout_real_vencimento_novembro_com_referencia_outubro(self):
        page = FakePage()
        page.active_matricula = '400159783'
        pdf_antigo = criar_pdf_fatura('400159783', '07/2026', vencimento='20/08/2026')
        pdf_nov = criar_pdf_fatura('400159783', '10/2026', vencimento='25/11/2026')
        page.invoice_cards = [
            ('20 DE AGOSTO\nATRASADA\nConsumo: 120 m3\nVencimento: 20/08/2026\nEMITIR 2ª VIA', pdf_antigo),
            ('26 DE NOVEMBRO\nATRASADA\nConsumo: 450 m3\nVencimento: 25/11/2026\nEMITIR 2ª VIA', pdf_nov),
        ]
        sessao, context, browser, _pw = self._criar_sessao(page)

        try:
            sessao._browser = browser
            sessao._context = context
            sessao._page = page

            with tempfile.TemporaryDirectory() as tmpdir:
                salvos = sessao.capturar(
                    '400159783', 'Condominio Teste', Path(tmpdir), hoje=date(2026, 12, 9),
                )
                self.assertEqual(len(salvos), 1)
                self.assertEqual(
                    salvos[0].name,
                    'Condominio Teste - REF 10-2026 - VENC 25-11-2026 - 400159783.pdf',
                )
                self.assertEqual(len(page.clicked_cards), 1)
                self.assertIn('26 DE NOVEMBRO', page.clicked_cards[0])
        finally:
            sessao.fechar()

    def test_somente_fatura_fora_do_periodo_lanca_sem_faturas_sem_gravar(self):
        page = FakePage()
        page.active_matricula = '400159783'
        page.invoice_cards = [
            ('Fatura Referência 08/2026', criar_pdf_fatura('400159783', '08/2026')),
        ]
        sessao, context, browser, _pw = self._criar_sessao(page)

        try:
            sessao._browser = browser
            sessao._context = context
            sessao._page = page

            with tempfile.TemporaryDirectory() as tmpdir:
                destino = Path(tmpdir)
                with self.assertRaises(SemFaturas) as ctx:
                    sessao.capturar('400159783', 'Condominio Teste', destino, hoje=date(2026, 12, 9))
                self.assertIn('11/2026 a 02/2027', str(ctx.exception))
                self.assertEqual(list(destino.rglob('*.pdf')), [])
                self.assertEqual(page.clicked_cards, [])
        finally:
            sessao.fechar()

    def test_sem_faturas_em_aberto(self):
        page = FakePage()
        page.active_matricula = '400159783'
        page.has_invoice_button = False
        page.no_invoice_message = 'Você está com as faturas em dia.'
        sessao, context, browser, _pw = self._criar_sessao(page)

        try:
            sessao._browser = browser
            sessao._context = context
            sessao._page = page

            with tempfile.TemporaryDirectory() as tmpdir, self.assertRaises(SemFaturas) as ctx:
                sessao.capturar('400159783', 'Condominio Teste', Path(tmpdir), hoje=date(2026, 12, 9))
            self.assertIn('Faturas em dia', str(ctx.exception))
            self.assertIn('Você está com as faturas em dia.', str(ctx.exception))
        finally:
            sessao.fechar()

    def test_erros_login_e_matricula_nao_listada(self):
        page_login = FakePage(url='https://servicosonline.aguasdorio.com.br/entrar')
        sessao, context, browser, _pw = self._criar_sessao(page_login)
        try:
            sessao._browser = browser
            sessao._context = context
            sessao._page = page_login

            with tempfile.TemporaryDirectory() as tmpdir, self.assertRaises(CapturaPendente) as ctx_login:
                sessao.capturar('400159783', 'Condominio Teste', Path(tmpdir))
            self.assertIn('Mostrar portal', str(ctx_login.exception))

            page_login.url = 'https://servicosonline.aguasdorio.com.br/faturas-segunda-via'
            page_login.active_matricula = '111222333'
            with patch.object(sessao_portal, 'ESPERA_LISTA_S', 0.5):
                with tempfile.TemporaryDirectory() as tmpdir, self.assertRaises(CapturaPendente) as ctx_nao_listada:
                    sessao.capturar('999888777', 'Condominio Teste', Path(tmpdir))
            self.assertIn('não foi encontrado', str(ctx_nao_listada.exception))
        finally:
            sessao.fechar()

    def test_esconder_minimiza_via_cdp_e_fechar_encerra(self):
        page = FakePage(url='https://servicosonline.aguasdorio.com.br/entrar')
        sessao, context, browser, pw = self._criar_sessao(page)

        estado_aberto = sessao.abrir()
        self.assertTrue(estado_aberto['sessao_aberta'])
        self.assertFalse(estado_aberto['autenticado'])

        page.url = 'https://servicosonline.aguasdorio.com.br/faturas-segunda-via'
        estado_min = sessao.esconder()
        self.assertTrue(estado_min['sessao_aberta'])
        self.assertTrue(estado_min['autenticado'])
        self.assertIn(('Browser.getWindowForTarget', None), context.cdp_calls)
        self.assertIn(
            ('Browser.setWindowBounds', {'windowId': 42, 'bounds': {'windowState': 'minimized'}}),
            context.cdp_calls,
        )

        estado_fechado = sessao.fechar()
        self.assertFalse(estado_fechado['sessao_aberta'])
        self.assertFalse(estado_fechado['autenticado'])
        self.assertTrue(context.closed)
        self.assertTrue(browser.closed)
        self.assertTrue(pw.stopped)

    def test_persistent_context_abre_minimizado_ao_capturar_e_exige_login_se_redirecionar(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            raiz = Path(tmpdir)
            perfil_dir = raiz / 'perfil-edge'
            destino = raiz / 'faturas'

            page_ok = FakePage(url='about:blank')
            page_ok.active_matricula = '400159783'
            page_ok.pdf_bytes = criar_pdf_fatura('400159783', '11/2026', vencimento='15/12/2026')
            context_ok = FakeContext(page_ok)
            pw_ok = FakePersistentPlaywright(context_ok)
            sessao_ok = SessaoPortal(
                playwright_factory=lambda: FakePlaywrightCM(pw_ok),
                perfil_dir=perfil_dir,
            )

            try:
                salvos = sessao_ok.capturar(
                    '400159783', 'Condominio Teste', destino, hoje=date(2026, 12, 9),
                )
                self.assertEqual(len(salvos), 1)
                self.assertEqual(
                    salvos[0].name,
                    'Condominio Teste - REF 11-2026 - VENC 15-12-2026 - 400159783.pdf',
                )
                self.assertTrue(perfil_dir.is_dir())
                self.assertEqual(len(pw_ok.persistent_calls), 1)
                self.assertEqual(pw_ok.persistent_calls[0]['user_data_dir'], str(perfil_dir))
                self.assertEqual(pw_ok.persistent_calls[0]['channel'], 'msedge')
                self.assertFalse(pw_ok.persistent_calls[0]['headless'])
                self.assertTrue(pw_ok.persistent_calls[0]['accept_downloads'])
                self.assertIn(
                    ('Browser.setWindowBounds', {'windowId': 42, 'bounds': {'windowState': 'minimized'}}),
                    context_ok.cdp_calls,
                )
                self.assertIsNone(sessao_ok._browser)
                estado = sessao_ok.estado()
                self.assertTrue(estado['sessao_aberta'])
                self.assertTrue(estado['autenticado'])
            finally:
                sessao_ok.fechar()

            # Quando o portal redireciona para /entrar, orienta a usar "Mostrar portal"
            page_login = FakePage(
                url='about:blank',
                redirect_on_goto='https://servicosonline.aguasdorio.com.br/entrar',
            )
            context_login = FakeContext(page_login)
            pw_login = FakePersistentPlaywright(context_login)
            sessao_login = SessaoPortal(
                playwright_factory=lambda: FakePlaywrightCM(pw_login),
                perfil_dir=perfil_dir,
            )
            try:
                with self.assertRaises(CapturaPendente) as ctx:
                    sessao_login.capturar('400159783', 'Condominio Teste', destino, hoje=date(2026, 12, 9))
                self.assertIn('Mostrar portal', str(ctx.exception))
            finally:
                sessao_login.fechar()

    def test_modo_alvo_superlogica_baixa_somente_novembro_e_ignora_demais(self):
        page = FakePage()
        page.active_matricula = '400159783'
        pdf_08 = criar_pdf_fatura('400159783', '08/2026', vencimento='20/08/2026')
        pdf_11 = criar_pdf_fatura('400159783', '11/2026', vencimento='15/12/2026')
        pdf_01 = criar_pdf_fatura('400159783', '01/2027', vencimento='15/01/2027')
        pdf_02 = criar_pdf_fatura('400159783', '02/2027', vencimento='15/02/2027')
        pdf_04 = criar_pdf_fatura('400159783', '04/2027', vencimento='15/04/2027')
        page.invoice_cards = [
            ('Fatura Referência 08/2026 · Vencimento 20/08/2026', pdf_08),
            ('Fatura Referência 11/2026 · Vencimento 15/12/2026', pdf_11),
            ('Fatura Referência 01/2027 · Vencimento 15/01/2027', pdf_01),
            ('Fatura Referência 02/2027 · Vencimento 15/02/2027', pdf_02),
            ('Fatura Referência 04/2027 · Vencimento 15/04/2027', pdf_04),
        ]
        sessao, context, browser, _pw = self._criar_sessao(page)
        alvo = {
            'ultima_ref_paga': '2026-10',
            'ultimo_venc_pago': '2026-11',
            'proxima_ref': '2026-11',
            'proximo_venc': '2026-12',
        }

        try:
            sessao._browser = browser
            sessao._context = context
            sessao._page = page

            with tempfile.TemporaryDirectory() as tmpdir:
                salvos = sessao.capturar(
                    '400159783',
                    'Condominio Teste',
                    Path(tmpdir),
                    hoje=date(2026, 12, 9),
                    alvo=alvo,
                )
                nomes = sorted(p.name for p in salvos)
                self.assertEqual(len(nomes), 3)
                self.assertIn('Condominio Teste - REF 11-2026 - VENC 15-12-2026 - 400159783.pdf', nomes)
                self.assertIn('Condominio Teste - REF 01-2027 - VENC 15-01-2027 - 400159783.pdf', nomes)
                self.assertIn('Condominio Teste - REF 02-2027 - VENC 15-02-2027 - 400159783.pdf', nomes)
                self.assertEqual(len(page.clicked_cards), 3)

                # Quando apenas Abr/2027 (fora dos +2 meses) existe no portal, lança SemFaturas informando faixa e última paga
                page.invoice_cards = [('Fatura Referência 04/2027 · Vencimento 15/04/2027', pdf_04)]
                page.clicked_cards.clear()
                with self.assertRaises(SemFaturas) as ctx:
                    sessao.capturar(
                        '400159783',
                        'Condominio Teste',
                        Path(tmpdir),
                        hoje=date(2026, 12, 9),
                        alvo=alvo,
                    )
                self.assertIn('11/2026 a 01/2027', str(ctx.exception))
                self.assertIn('10/2026', str(ctx.exception))
        finally:
            sessao.fechar()

    def test_fallback_tres_meses_baixa_todas_as_tres_faturas_na_janela(self):
        page = FakePage()
        page.active_matricula = '400159783'
        pdf_11 = criar_pdf_fatura('400159783', '11/2026', vencimento='15/11/2026')
        pdf_12 = criar_pdf_fatura('400159783', '12/2026', vencimento='15/12/2026')
        pdf_01 = criar_pdf_fatura('400159783', '01/2027', vencimento='15/01/2027')
        page.invoice_cards = [
            ('Fatura Referência 11/2026 · Vencimento 15/11/2026', pdf_11),
            ('Fatura Referência 12/2026 · Vencimento 15/12/2026', pdf_12),
            ('Fatura Referência 01/2027 · Vencimento 15/01/2027', pdf_01),
        ]
        sessao, context, browser, _pw = self._criar_sessao(page)

        try:
            sessao._browser = browser
            sessao._context = context
            sessao._page = page

            with tempfile.TemporaryDirectory() as tmpdir:
                salvos = sessao.capturar(
                    '400159783',
                    'Condominio Teste',
                    Path(tmpdir),
                    hoje=date(2026, 12, 9),
                    alvo=None,
                )
                self.assertEqual(len(salvos), 3)
                nomes = sorted(arq.name for arq in salvos)
                self.assertEqual(
                    nomes,
                    [
                        'Condominio Teste - REF 01-2027 - VENC 15-01-2027 - 400159783.pdf',
                        'Condominio Teste - REF 11-2026 - VENC 15-11-2026 - 400159783.pdf',
                        'Condominio Teste - REF 12-2026 - VENC 15-12-2026 - 400159783.pdf',
                    ],
                )
        finally:
            sessao.fechar()

    def test_reclique_confirmacao_troca_matricula_no_modal(self):
        page = FakePage(confirm_on_click=2)
        page.active_matricula = '111222333'
        page.pdf_bytes = criar_pdf_fatura('400159783', '11/2026', vencimento='15/12/2026')
        sessao, context, browser, _pw = self._criar_sessao(page)

        tempo = [0.0]

        def fake_monotonic():
            tempo[0] += 2.5
            return tempo[0]

        try:
            sessao._browser = browser
            sessao._context = context
            sessao._page = page

            with (
                tempfile.TemporaryDirectory() as tmpdir,
                patch('sinai.sessao_portal.monotonic', side_effect=fake_monotonic),
                patch('sinai.sessao_portal.sleep', return_value=None),
            ):
                salvos = sessao.capturar(
                    '400159783', 'Condominio Teste', Path(tmpdir), hoje=date(2026, 12, 9),
                )
                self.assertEqual(len(salvos), 1)
                self.assertEqual(page.option_clicks, 2)
                self.assertEqual(page.active_matricula, '400159783')
                self.assertEqual(
                    salvos[0].name,
                    'Condominio Teste - REF 11-2026 - VENC 15-12-2026 - 400159783.pdf',
                )
        finally:
            sessao.fechar()

    def test_troca_matricula_redireciona_para_home_e_retorna_para_faturas(self):
        class FakePageBounceHome(FakePage):
            def __init__(self, *, ocultar_troca_na_home: bool = True):
                super().__init__(url='https://servicosonline.aguasdorio.com.br/faturas-segunda-via')
                self._ocultar_troca_na_home = ocultar_troca_na_home

            def get_by_text(self, pattern: re.Pattern):
                if pattern.search('TROCAR MATRÍCULA') and self._ocultar_troca_na_home:
                    if not self.url.endswith('/faturas-segunda-via'):
                        return FakeLocator(texts=[])
                return super().get_by_text(pattern)

            def locator(self, selector: str):
                if selector.startswith('li') and self.modal_open:
                    def selecionar(texto: str):
                        match = re.search(r'(\d{3,15})', texto)
                        if match:
                            self.active_matricula = match.group(1)
                        self.modal_open = False
                        self.url = 'https://servicosonline.aguasdorio.com.br/'

                    return FakeLocator(texts=self.options, on_click=selecionar)
                return super().locator(selector)

        # Caso 1: na Home (/) o controle TROCAR MATRÍCULA não aparece; após detectar Home, volta para /faturas-segunda-via
        page_home = FakePageBounceHome(ocultar_troca_na_home=True)
        page_home.active_matricula = '111222333'
        page_home.pdf_bytes = criar_pdf_fatura('400159783', '11/2026', vencimento='15/12/2026')
        sessao1, context1, browser1, _pw1 = self._criar_sessao(page_home)

        tempo = [0.0]

        def fake_monotonic():
            tempo[0] += 1.5
            return tempo[0]

        try:
            sessao1._browser = browser1
            sessao1._context = context1
            sessao1._page = page_home

            with (
                tempfile.TemporaryDirectory() as tmpdir,
                patch('sinai.sessao_portal.monotonic', side_effect=fake_monotonic),
                patch('sinai.sessao_portal.sleep', return_value=None),
            ):
                salvos = sessao1.capturar(
                    '400159783', 'Condominio Teste', Path(tmpdir), hoje=date(2026, 12, 9),
                )
                self.assertEqual(len(salvos), 1)
                self.assertEqual(page_home.active_matricula, '400159783')
                self.assertEqual(
                    page_home.url,
                    'https://servicosonline.aguasdorio.com.br/faturas-segunda-via',
                )
                self.assertIn(
                    'https://servicosonline.aguasdorio.com.br/faturas-segunda-via',
                    page_home.goto_calls,
                )
                self.assertEqual(
                    salvos[0].name,
                    'Condominio Teste - REF 11-2026 - VENC 15-12-2026 - 400159783.pdf',
                )
        finally:
            sessao1.fechar()

        # Caso 2: cabeçalho confirma matrícula ativa ainda na Home (/) -> redireciona imediatamente
        page_imediato = FakePageBounceHome(ocultar_troca_na_home=False)
        page_imediato.active_matricula = '111222333'
        page_imediato.pdf_bytes = criar_pdf_fatura('400159783', '11/2026', vencimento='15/12/2026')
        sessao2, context2, browser2, _pw2 = self._criar_sessao(page_imediato)
        try:
            sessao2._browser = browser2
            sessao2._context = context2
            sessao2._page = page_imediato

            with tempfile.TemporaryDirectory() as tmpdir:
                salvos = sessao2.capturar(
                    '400159783', 'Condominio Teste', Path(tmpdir), hoje=date(2026, 12, 9),
                )
                self.assertEqual(len(salvos), 1)
                self.assertEqual(page_imediato.active_matricula, '400159783')
                self.assertIn(
                    'https://servicosonline.aguasdorio.com.br/faturas-segunda-via',
                    page_imediato.goto_calls,
                )
        finally:
            sessao2.fechar()

    def test_excecao_inesperada_playwright_em_click_e_locator_vira_captura_pendente(self):
        # 1) Falha inesperada no click do botão de download
        page_click_erro = FakePage()
        page_click_erro.active_matricula = '400159783'
        page_click_erro.invoice_cards = [
            ('Fatura Referência 11/2026 · Vencimento 15/12/2026', criar_pdf_fatura('400159783', '11/2026')),
        ]

        def falhar_click(_role, **_kwargs):
            def levantar(_txt):
                raise RuntimeError('Locator.click: Timeout 8000ms exceeded')

            return FakeLocator(
                items=[
                    FakeLocator(
                        texts=['EMITIR 2ª VIA'],
                        enabled=True,
                        ancestors={'xpath=..': 'Fatura Referência 11/2026 · Vencimento 15/12/2026'},
                        on_click=levantar,
                    )
                ]
            )

        page_click_erro.get_by_role = falhar_click
        sessao1, context1, browser1, _pw1 = self._criar_sessao(page_click_erro)
        try:
            sessao1._browser = browser1
            sessao1._context = context1
            sessao1._page = page_click_erro

            with tempfile.TemporaryDirectory() as tmpdir, self.assertRaises(CapturaPendente) as ctx1:
                sessao1.capturar('400159783', 'Condominio Teste', Path(tmpdir), hoje=date(2026, 12, 9))
            self.assertIn('não respondeu', str(ctx1.exception))
        finally:
            sessao1.fechar()

        # 2) Falha inesperada em locator durante troca de matrícula
        page_locator_erro = FakePage()
        page_locator_erro.active_matricula = '111222333'

        def falhar_locator(_selector):
            raise RuntimeError('Target page, context or browser has been closed')

        page_locator_erro.locator = falhar_locator
        sessao2, context2, browser2, _pw2 = self._criar_sessao(page_locator_erro)
        try:
            sessao2._browser = browser2
            sessao2._context = context2
            sessao2._page = page_locator_erro

            with tempfile.TemporaryDirectory() as tmpdir, self.assertRaises(CapturaPendente) as ctx2:
                sessao2.capturar('400159783', 'Condominio Teste', Path(tmpdir), hoje=date(2026, 12, 9))
            self.assertIn('não respondeu', str(ctx2.exception))
        finally:
            sessao2.fechar()

    def test_fecha_modal_manutencao_emergencial_antes_de_continuar(self):
        # 1) Modal "OK" bloqueando mensagem de sem faturas em aberto
        page_sem = FakePage()
        page_sem.active_matricula = '400159783'
        page_sem.has_invoice_button = False
        page_sem.no_invoice_message = 'Você não possui faturas em aberto ou atrasadas.'
        page_sem.alert_modal_open = True
        sessao1, context1, browser1, _pw1 = self._criar_sessao(page_sem)
        try:
            sessao1._browser = browser1
            sessao1._context = context1
            sessao1._page = page_sem

            with tempfile.TemporaryDirectory() as tmpdir, self.assertRaises(SemFaturas) as ctx:
                sessao1.capturar('400159783', 'Condominio Teste', Path(tmpdir), hoje=date(2026, 12, 9))
            self.assertEqual(page_sem.alert_dismissed_count, 1)
            self.assertFalse(page_sem.alert_modal_open)
            self.assertIn('Você não possui faturas em aberto', str(ctx.exception))
        finally:
            sessao1.fechar()

        # 2) Modal "OK" bloqueando botão de emitir 2ª via
        page_pdf = FakePage()
        page_pdf.active_matricula = '400159783'
        page_pdf.alert_modal_open = True
        pdf_nov = criar_pdf_fatura('400159783', '11/2026', vencimento='10/12/2026')
        page_pdf.invoice_cards = [
            ('26 DE NOVEMBRO\nVencimento: 10/12/2026\nEMITIR 2ª VIA', pdf_nov),
        ]
        sessao2, context2, browser2, _pw2 = self._criar_sessao(page_pdf)
        try:
            sessao2._browser = browser2
            sessao2._context = context2
            sessao2._page = page_pdf

            with tempfile.TemporaryDirectory() as tmpdir:
                salvos = sessao2.capturar(
                    '400159783', 'Condominio Teste', Path(tmpdir), hoje=date(2026, 12, 9),
                )
                self.assertEqual(page_pdf.alert_dismissed_count, 1)
                self.assertFalse(page_pdf.alert_modal_open)
                self.assertEqual(len(salvos), 1)
        finally:
            sessao2.fechar()

    def test_matricula_ativa_em_cabecalho_aninhado_e_ignora_lista_modal(self):
        class NestedPage:
            def __init__(self, ancestors):
                self._ancestors = ancestors

            def get_by_text(self, pattern: re.Pattern):
                if pattern.search('TROCAR MATRÍCULA'):
                    return FakeLocator(texts=['TROCAR MATRÍCULA'], ancestors=self._ancestors)
                return FakeLocator(texts=[])

        # 4 níveis acima: deve confirmar
        page_aninhada = NestedPage({'xpath=../../../..': 'Olá, Marco | Ativa 401720078 | TROCAR MATRÍCULA'})
        self.assertTrue(SessaoPortal._matricula_ativa(page_aninhada, '401720078'))

        # Ancestral contendo lista de múltiplas matrículas: deve ignorar/retornar False
        page_lista = NestedPage({
            'xpath=../..': 'Matrícula 111222333\nMatrícula 401720078\nTROCAR MATRÍCULA'
        })
        self.assertFalse(SessaoPortal._matricula_ativa(page_lista, '401720078'))

        # Ancestral muito grande (> 1200 chars): deve parar e retornar False
        page_grande = NestedPage({'xpath=../..': ('x' * 1201) + ' 401720078'})
        self.assertFalse(SessaoPortal._matricula_ativa(page_grande, '401720078'))

    def test_timeouts_generosos_e_clicar_seguro_fecha_aviso_e_retenta(self):
        self.assertGreaterEqual(sessao_portal.TIMEOUT_CLICK_MS, 20_000)
        self.assertGreaterEqual(sessao_portal.TIMEOUT_SCROLL_MS, 15_000)
        self.assertGreaterEqual(sessao_portal.TIMEOUT_GOTO_MS, 45_000)
        self.assertGreaterEqual(sessao_portal.TIMEOUT_DOWNLOAD_MS, 45_000)
        self.assertGreaterEqual(sessao_portal.ESPERA_PAGINA_S, 30.0)
        self.assertGreaterEqual(sessao_portal.ESPERA_LISTA_S, 20.0)
        self.assertGreaterEqual(sessao_portal.ESPERA_CONFIRMACAO_S, 35.0)
        self.assertGreaterEqual(sessao_portal.ESPERA_FATURAS_S, 30.0)

        page = FakePage()
        page.alert_modal_open = True
        tentativas = []

        class AlvoComModal:
            def click(self, timeout=None):
                tentativas.append(timeout)
                if page.alert_modal_open:
                    raise RuntimeError('Locator.click: interceptado pelo modal')

        sessao_portal._clicar_seguro(AlvoComModal(), pagina=page)
        self.assertFalse(page.alert_modal_open)
        self.assertEqual(page.alert_dismissed_count, 1)
        self.assertEqual(tentativas, [sessao_portal.TIMEOUT_CLICK_MS, sessao_portal.TIMEOUT_CLICK_MS])

    def test_fecha_modal_selecao_matricula_e_banner_fatura_por_email(self):
        # 1) Modal "Selecione uma matrícula" + banner "Evite emitir 2ª via" sobre matrícula já ativa
        page1 = FakePage()
        page1.active_matricula = '400159783'
        page1.selection_modal_open = True
        page1.email_banner_open = True
        pdf_dez = criar_pdf_fatura('400159783', '12/2026', vencimento='22/12/2026')
        page1.invoice_cards = [
            ('DEZEMBRO/26\nEM ABERTO\nVencimento: 22/12/2026\nEMITIR 2ª VIA', pdf_dez),
        ]
        sessao1, context1, browser1, _pw1 = self._criar_sessao(page1)
        try:
            sessao1._browser = browser1
            sessao1._context = context1
            sessao1._page = page1

            with tempfile.TemporaryDirectory() as tmpdir:
                salvos = sessao1.capturar(
                    '400159783', 'Condominio Teste', Path(tmpdir), hoje=date(2026, 12, 14),
                )
            self.assertEqual(len(salvos), 1)
            self.assertFalse(page1.selection_modal_open)
            self.assertFalse(page1.email_banner_open)
            self.assertGreaterEqual(page1.selection_modal_dismissed_count, 1)
        finally:
            sessao1.fechar()

        # 2) Modal "Selecione uma matrícula" aberto ao trocar de matrícula -> filtra, seleciona e fecha
        page2 = FakePage()
        page2.active_matricula = '111222333'
        page2.selection_modal_open = True
        page2.modal_open = True
        page2.email_banner_open = True
        page2.options = ['Matrícula - 400276345']
        pdf_mat = criar_pdf_fatura('400276345', '12/2026', vencimento='22/12/2026')
        page2.invoice_cards = [
            ('DEZEMBRO/26\nEM ABERTO\nVencimento: 22/12/2026\nEMITIR 2ª VIA', pdf_mat),
        ]
        sessao2, context2, browser2, _pw2 = self._criar_sessao(page2)
        try:
            sessao2._browser = browser2
            sessao2._context = context2
            sessao2._page = page2

            with tempfile.TemporaryDirectory() as tmpdir:
                salvos2 = sessao2.capturar(
                    '400276345', 'Condominio Maturaca', Path(tmpdir), hoje=date(2026, 12, 14),
                )
            self.assertEqual(len(salvos2), 1)
            self.assertEqual(page2.troca_clicks, 0)
            self.assertEqual(page2.search_filled, ['400276345'])
            self.assertFalse(page2.selection_modal_open)
            self.assertFalse(page2.email_banner_open)
        finally:
            sessao2.fechar()

    def test_ia_fallback_analise_seguranca_e_guarda_login(self):
        import io
        import json
        from sinai.ia_fallback import analisar_bloqueio_tela

        # 1) Parsing válido e bloqueio de textos proibidos
        class FakeResp:
            status = 200

            def __init__(self, payload: dict):
                self._raw = json.dumps({
                    'candidates': [{'content': {'parts': [{'text': json.dumps(payload)}]}}]
                }).encode('utf-8')

            def read(self):
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with patch(
            'sinai.ia_fallback.request.urlopen',
            return_value=FakeResp({'acao': 'clicar_texto', 'texto': 'Pular aviso', 'motivo': 'Modal na frente'}),
        ):
            sugestao_ok = analisar_bloqueio_tela('AIzaTeste123456', b'png-bytes', ['Pular aviso'], 'Teste')
        self.assertEqual(sugestao_ok, {'acao': 'clicar_texto', 'texto': 'Pular aviso', 'motivo': 'Modal na frente'})

        for texto_proibido in ('ATIVAR FATURA POR E-MAIL', 'Sair da conta', 'Pagar com PIX'):
            with patch(
                'sinai.ia_fallback.request.urlopen',
                return_value=FakeResp({'acao': 'clicar_texto', 'texto': texto_proibido, 'motivo': 'Proibido'}),
            ):
                self.assertIsNone(
                    analisar_bloqueio_tela('AIzaTeste123456', b'png-bytes', [texto_proibido], 'Teste')
                )

        # 2) Fallback durante captura destrava clique bloqueado por overlay desconhecido
        page = FakePage()
        page.active_matricula = '400159783'
        pdf_dez = criar_pdf_fatura('400159783', '12/2026', vencimento='22/12/2026')
        overlay_aberto = {'ativo': True}
        orig_get_by_role = page.get_by_role

        def custom_get_by_role(role: str, name: re.Pattern):
            if role == 'button' and overlay_aberto['ativo'] and name.search('Dispensar banner'):
                return FakeLocator(
                    texts=['Dispensar banner'],
                    enabled=True,
                    visible=True,
                    on_click=lambda _t: overlay_aberto.__setitem__('ativo', False),
                )
            if role == 'button' and name.search('EMITIR 2ª VIA'):
                def clicar_fatura(_t):
                    if overlay_aberto['ativo']:
                        raise RuntimeError('Element intercepted by unknown banner')
                    page.clicked_cards.append('DEZEMBRO/26')
                    page.pdf_bytes = pdf_dez

                return FakeLocator(
                    items=[
                        FakeLocator(
                            texts=['EMITIR 2ª VIA'],
                            enabled=True,
                            ancestors={'xpath=..': 'DEZEMBRO/26\nVencimento: 22/12/2026\nEMITIR 2ª VIA'},
                            on_click=clicar_fatura,
                        )
                    ]
                )
            return orig_get_by_role(role, name)

        page.get_by_role = custom_get_by_role
        sessao, context, browser, _pw = self._criar_sessao(page)
        sessao.obter_chave_ia = lambda: 'AIzaTeste123456'
        try:
            sessao._browser = browser
            sessao._context = context
            sessao._page = page

            with patch.object(
                sessao_portal,
                'analisar_bloqueio_tela',
                return_value={'acao': 'clicar_texto', 'texto': 'Dispensar banner', 'motivo': 'Banner promocional'},
            ) as mock_ia:
                with tempfile.TemporaryDirectory() as tmpdir:
                    salvos = sessao.capturar(
                        '400159783', 'Condominio Teste', Path(tmpdir), hoje=date(2026, 12, 14),
                    )
            self.assertEqual(len(salvos), 1)
            self.assertFalse(overlay_aberto['ativo'])
            mock_ia.assert_called_once()

            # 3) Guarda de segurança: nunca chama IA na tela /entrar
            page.url = 'https://servicosonline.aguasdorio.com.br/entrar'
            with patch.object(sessao_portal, 'analisar_bloqueio_tela') as mock_login_ia:
                self.assertFalse(sessao._tentar_destravar_com_ia(page, 'Login'))
            mock_login_ia.assert_not_called()
        finally:
            sessao.fechar()

    def test_dona_isabel_baixa_ref_dezembro_e_maturaca_alerta_vencida(self):
        # 1) Dona Isabel: card interno tem apenas Vencimento 10/02/2027, cabeçalho DEZEMBRO/26 está 1 nível acima
        page_isabel = FakePage()
        page_isabel.active_matricula = '400070783'
        pdf_nov = criar_pdf_fatura('400070783', '11/2026', vencimento='10/01/2027')
        pdf_dez = criar_pdf_fatura('400070783', '12/2026', vencimento='10/02/2027')

        cards_isabel = [
            (
                {'xpath=..': 'Consumo: 180 m3\nVencimento: 10/01/2027\nEMITIR 2ª VIA',
                 'xpath=../..': 'NOVEMBRO/26\nEM ABERTO\nR$ 2.082,00\nVencimento: 10/01/2027\nEMITIR 2ª VIA'},
                pdf_nov,
                'NOVEMBRO/26',
            ),
            (
                {'xpath=..': 'Consumo: 180 m3\nVencimento: 10/02/2027\nEMITIR 2ª VIA',
                 'xpath=../..': 'DEZEMBRO/26\nEM ABERTO\nR$ 2.154,92\nVencimento: 10/02/2027\nEMITIR 2ª VIA'},
                pdf_dez,
                'DEZEMBRO/26',
            ),
        ]

        orig_role_isabel = page_isabel.get_by_role

        def role_isabel(role: str, name: re.Pattern):
            if role == 'button' and name.search('EMITIR 2ª VIA'):
                itens = []
                for ancestors, pdf, label in cards_isabel:
                    def clicar(_t, lbl=label, blob=pdf):
                        page_isabel.clicked_cards.append(lbl)
                        page_isabel.pdf_bytes = blob

                    itens.append(
                        FakeLocator(
                            texts=['EMITIR 2ª VIA'],
                            enabled=True,
                            ancestors=ancestors,
                            on_click=clicar,
                        )
                    )
                return FakeLocator(items=itens)
            return orig_role_isabel(role, name)

        page_isabel.get_by_role = role_isabel
        sessao1, ctx1, brw1, _pw1 = self._criar_sessao(page_isabel)
        try:
            sessao1._browser = brw1
            sessao1._context = ctx1
            sessao1._page = page_isabel

            with tempfile.TemporaryDirectory() as tmpdir:
                salvos = sessao1.capturar(
                    '400070783', 'CONDOMINIO DO EDIFICIO DONA ISABEL', Path(tmpdir), hoje=date(2026, 12, 14),
                )
            self.assertEqual(len(salvos), 2)
            self.assertEqual(page_isabel.clicked_cards, ['NOVEMBRO/26', 'DEZEMBRO/26'])
            nomes = sorted(p.name for p in salvos)
            self.assertIn('CONDOMINIO DO EDIFICIO DONA ISABEL - REF 11-2026 - VENC 10-01-2027 - 400070783.pdf', nomes)
            self.assertIn('CONDOMINIO DO EDIFICIO DONA ISABEL - REF 12-2026 - VENC 10-02-2027 - 400070783.pdf', nomes)
        finally:
            sessao1.fechar()

        # 2) Maturacá / Alvaro: apenas fatura ATRASADA fora do período -> não marca como em_dia e detalha vencida
        page_mat = FakePage()
        page_mat.active_matricula = '400276345'
        page_mat.invoice_cards = [
            ('SETEMBRO/26\nATRASADA\nR$ 1.623,90\nVencimento: 02/10/2026\nEMITIR 2ª VIA', b'%PDF-1.4\nunused'),
        ]
        sessao2, ctx2, brw2, _pw2 = self._criar_sessao(page_mat)
        try:
            sessao2._browser = brw2
            sessao2._context = ctx2
            sessao2._page = page_mat

            with tempfile.TemporaryDirectory() as tmpdir:
                with self.assertRaises(CapturaPendente) as ctx_err:
                    sessao2.capturar(
                        '400276345', 'CONDOMINIO DO EDIFICIO MATURACA', Path(tmpdir), hoje=date(2026, 12, 14),
                    )
            self.assertIn('1 fatura vencida', str(ctx_err.exception))
            self.assertIn('02/10/2026', str(ctx_err.exception))
            resumo = sessao2.ultimo_resumo('400276345')
            self.assertIsNotNone(resumo)
            self.assertEqual(len(resumo['vencidas']), 1)
            self.assertEqual(resumo['vencidas'][0]['valor'], 'R$ 1.623,90')
        finally:
            sessao2.fechar()

    def test_inspecao_visual_ia_retentativa_barao_de_samoa_e_conde_de_vila_real(self):
        import json
        from sinai.ia_fallback import inspecionar_tela_portal

        # 1) Parsing de inspecionar_tela_portal e sanitização de texto proibido
        class FakeResp:
            status = 200

            def __init__(self, payload: dict):
                self._raw = json.dumps({
                    'candidates': [{'content': {'parts': [{'text': json.dumps(payload)}]}}]
                }).encode('utf-8')

            def read(self):
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        for estado_esperado in ('carregando', 'faturas_em_dia', 'com_faturas'):
            with patch(
                'sinai.ia_fallback.request.urlopen',
                return_value=FakeResp({
                    'estado': estado_esperado,
                    'acao': 'nenhuma',
                    'texto': '',
                    'motivo': f'Estado {estado_esperado}',
                }),
            ):
                res = inspecionar_tela_portal('AIzaTeste123456', b'png', ['TROCAR MATRÍCULA'], '401112750', 'Teste')
            self.assertEqual(res['estado'], estado_esperado)
            self.assertEqual(res['acao'], 'nenhuma')

        with patch(
            'sinai.ia_fallback.request.urlopen',
            return_value=FakeResp({
                'estado': 'bloqueado',
                'acao': 'clicar_texto',
                'texto': 'ATIVAR FATURA POR E-MAIL',
                'motivo': 'Banner promocional',
            }),
        ):
            res_proibido = inspecionar_tela_portal('AIzaTeste123456', b'png', ['ATIVAR FATURA POR E-MAIL'], '401112750', 'Teste')
        self.assertEqual(res_proibido['estado'], 'bloqueado')
        self.assertEqual(res_proibido['acao'], 'nenhuma')
        self.assertEqual(res_proibido['texto'], '')

        # 2) Retentativa automática após erro transitório na 1ª tentativa (sucesso na 2ª)
        page_retry = FakePage()
        page_retry.active_matricula = '401112750'
        pdf_retry = criar_pdf_fatura('401112750', '12/2026', vencimento='18/12/2026')
        tentativas_click = {'n': 0}
        orig_role_retry = page_retry.get_by_role

        def role_retry(role: str, name: re.Pattern):
            if role == 'button' and name.search('EMITIR 2ª VIA'):
                def clicar_transitorio(_t):
                    tentativas_click['n'] += 1
                    if tentativas_click['n'] == 1:
                        raise RuntimeError('Element detached during SPA re-render')
                    page_retry.pdf_bytes = pdf_retry

                return FakeLocator(
                    items=[
                        FakeLocator(
                            texts=['EMITIR 2ª VIA'],
                            enabled=True,
                            ancestors={'xpath=..': 'DEZEMBRO/26\nEM ABERTO\nVencimento: 18/12/2026\nEMITIR 2ª VIA'},
                            on_click=clicar_transitorio,
                        )
                    ]
                )
            return orig_role_retry(role, name)

        page_retry.get_by_role = role_retry
        sessao_retry, ctx_r, brw_r, _pw_r = self._criar_sessao(page_retry)
        try:
            sessao_retry._browser = brw_r
            sessao_retry._context = ctx_r
            sessao_retry._page = page_retry

            with patch.object(sessao_portal, 'ESPERA_RETRY_S', 0.05):
                with tempfile.TemporaryDirectory() as tmpdir:
                    salvos_retry = sessao_retry.capturar(
                        '401112750', 'Condo Barão de Samoa', Path(tmpdir), hoje=date(2026, 12, 14),
                    )
            self.assertEqual(len(salvos_retry), 1)
            self.assertEqual(tentativas_click['n'], 2)
        finally:
            sessao_retry.fechar()

        # 3) Barão de Samoa: IA informa 'carregando' -> aguarda fatura aparecer e baixa o PDF
        page_samoa = FakePage()
        page_samoa.active_matricula = '401112750'
        page_samoa.has_invoice_button = False
        pdf_samoa = criar_pdf_fatura('401112750', '12/2026', vencimento='18/12/2026')

        def ia_samoa(_api_key, _png, _botoes, _mat, _ctx):
            # Simula a fatura aparecendo logo após a confirmação de carregamento
            page_samoa.invoice_cards = [
                ('DEZEMBRO/26\nEM ABERTO\nR$ 2.176,46\nVencimento: 18/12/2026\nEMITIR 2ª VIA', pdf_samoa),
            ]
            return {'estado': 'carregando', 'acao': 'nenhuma', 'texto': '', 'motivo': 'Spinner ainda ativo'}

        sessao_samoa, ctx_s, brw_s, _pw_s = self._criar_sessao(page_samoa)
        sessao_samoa.obter_chave_ia = lambda: 'AIzaTeste123456'
        try:
            sessao_samoa._browser = brw_s
            sessao_samoa._context = ctx_s
            sessao_samoa._page = page_samoa

            with (
                patch.object(sessao_portal, 'ESPERA_FATURAS_S', 0.6),
                patch.object(sessao_portal, 'ESPERA_SEM_FATURAS_S', 0.2),
                patch.object(sessao_portal, 'EXTENSAO_CARREGAMENTO_S', 1.0),
                patch.object(sessao_portal, 'PAUSA_CARREGAMENTO_IA_S', 0.05),
                patch.object(sessao_portal, 'inspecionar_tela_portal', side_effect=ia_samoa) as mock_insp_s,
            ):
                with tempfile.TemporaryDirectory() as tmpdir:
                    salvos_samoa = sessao_samoa.capturar(
                        '401112750', 'CONDOMINIO DO EDIFICIO BARAO DE SAMOA', Path(tmpdir), hoje=date(2026, 12, 14),
                    )
            self.assertEqual(len(salvos_samoa), 1)
            mock_insp_s.assert_called_once()
        finally:
            sessao_samoa.fechar()

        # 4) Conde de Vila Real: IA confirma 'faturas_em_dia' com matrícula ativa -> SemFaturas
        page_conde = FakePage()
        page_conde.active_matricula = '401462635'
        page_conde.has_invoice_button = False
        page_conde.no_invoice_message = ''

        sessao_conde, ctx_c, brw_c, _pw_c = self._criar_sessao(page_conde)
        sessao_conde.obter_chave_ia = lambda: 'AIzaTeste123456'
        try:
            sessao_conde._browser = brw_c
            sessao_conde._context = ctx_c
            sessao_conde._page = page_conde

            with (
                patch.object(sessao_portal, 'ESPERA_FATURAS_S', 0.5),
                patch.object(sessao_portal, 'ESPERA_SEM_FATURAS_S', 0.2),
                patch.object(
                    sessao_portal,
                    'inspecionar_tela_portal',
                    return_value={
                        'estado': 'faturas_em_dia',
                        'acao': 'nenhuma',
                        'texto': '',
                        'motivo': 'Tela exibe Faturas em dia!',
                    },
                ),
            ):
                with tempfile.TemporaryDirectory() as tmpdir, self.assertRaises(SemFaturas) as ctx_conde:
                    sessao_conde.capturar(
                        '401462635', 'CONDOMINIO DO EDIFICIO CONDE DE VILA REAL', Path(tmpdir), hoje=date(2026, 12, 14),
                    )
            self.assertIn('Faturas em dia', str(ctx_conde.exception))
        finally:
            sessao_conde.fechar()

    def test_cruzamento_superlogica_alvaro_divergencia_e_maturaca_atraso(self):
        # 1) Alvaro da Costa Melo XIX: Superlógica consta paga até 11/2026 (buscando 12/2026),
        #    mas portal ainda tem NOVEMBRO/26 ATRASADA (Venc. 25/11/2026, R$ 5.205,00)
        page_alvaro = FakePage()
        page_alvaro.active_matricula = '400424312'
        pdf_nov = criar_pdf_fatura('400424312', '11/2026', vencimento='25/11/2026')
        page_alvaro.invoice_cards = [
            ('NOVEMBRO/26\nATRASADA\nR$ 5.205,00\nConsumo: 450 m3\nVencimento: 25/11/2026\nEMITIR 2ª VIA', pdf_nov),
        ]
        sessao_a, ctx_a, brw_a, _pw_a = self._criar_sessao(page_alvaro)
        try:
            sessao_a._browser = brw_a
            sessao_a._context = ctx_a
            sessao_a._page = page_alvaro
            alvo_alvaro = {
                'ultima_ref_paga': '2026-11',
                'ultimo_venc_pago': '2026-11',
                'proxima_ref': '2026-12',
                'proximo_venc': '2026-12',
            }
            with tempfile.TemporaryDirectory() as tmpdir, self.assertRaises(CapturaPendente) as ctx_err:
                sessao_a.capturar(
                    '400424312',
                    'CONDOMINIO DO EDIFICIO ALVARO DA COSTA MELO XIX',
                    Path(tmpdir),
                    hoje=date(2026, 12, 17),
                    alvo=alvo_alvaro,
                )
            msg = str(ctx_err.exception)
            self.assertIn('Divergência Superlógica × Portal', msg)
            self.assertIn('11/2026', msg)
            self.assertIn('25/11/2026', msg)
            self.assertIn('R$ 5.205,00', msg)
            resumo = sessao_a.ultimo_resumo('400424312')
            self.assertEqual(len(resumo['vencidas']), 1)
        finally:
            sessao_a.fechar()

        # 2) Maturacá V: última paga 08/2026, portal tem 3 faturas atrasadas (SET, OUT, NOV/26)
        #    quando alvo não casa com nenhuma (ex: buscando 12/2026) -> reporta última paga + 3 atrasadas
        page_mat = FakePage()
        page_mat.active_matricula = '400276345'
        page_mat.invoice_cards = [
            (
                'SETEMBRO/26\nATRASADA\nR$ 1.623,90\nVencimento: 02/10/2026\nEMITIR 2ª VIA',
                criar_pdf_fatura('400276345', '09/2026', vencimento='02/10/2026'),
            ),
            (
                'OUTUBRO/26\nATRASADA\nR$ 1.636,03\nVencimento: 08/11/2026\nEMITIR 2ª VIA',
                criar_pdf_fatura('400276345', '10/2026', vencimento='08/11/2026'),
            ),
            (
                'NOVEMBRO/26\nATRASADA\nR$ 1.582,24\nVencimento: 05/12/2026\nEMITIR 2ª VIA',
                criar_pdf_fatura('400276345', '11/2026', vencimento='05/12/2026'),
            ),
        ]
        sessao_m, ctx_m, brw_m, _pw_m = self._criar_sessao(page_mat)
        try:
            sessao_m._browser = brw_m
            sessao_m._context = ctx_m
            sessao_m._page = page_mat
            alvo_mat = {
                'ultima_ref_paga': '2026-08',
                'ultimo_venc_pago': '2026-09',
                'proxima_ref': '2026-12',
                'proximo_venc': '2026-12',
            }
            with tempfile.TemporaryDirectory() as tmpdir, self.assertRaises(CapturaPendente) as ctx_mat:
                sessao_m.capturar(
                    '400276345',
                    'CONDOMINIO DO EDIFICIO MATURACA V',
                    Path(tmpdir),
                    hoje=date(2026, 12, 17),
                    alvo=alvo_mat,
                )
            msg_mat = str(ctx_mat.exception)
            self.assertIn('Última paga no Superlógica: 08/2026', msg_mat)
            self.assertIn('3 faturas vencidas', msg_mat)
            self.assertIn('R$ 1.623,90', msg_mat)
            self.assertIn('R$ 1.636,03', msg_mat)
            self.assertIn('R$ 1.582,24', msg_mat)
        finally:
            sessao_m.fechar()

    def test_aguarda_dom_atualizar_apos_troca_de_matricula_sem_misturar_faturas(self):
        # Simula exatamente o atraso da SPA: página começa em 400424312 (Alvaro, R$ 5.205,00),
        # troca para 400276345 (Maturacá), mas o DOM mantém o cartão do Alvaro nas 2 primeiras
        # inspeções antes de renderizar os 3 cartões reais do Maturacá.
        pdf_alvaro = criar_pdf_fatura('400424312', '11/2026', vencimento='25/11/2026')
        cartao_alvaro = [
            ('NOVEMBRO/26\nATRASADA\nR$ 5.205,00\nVencimento: 25/11/2026\nEMITIR 2ª VIA', pdf_alvaro),
        ]
        cartoes_maturaca = [
            (
                'SETEMBRO/26\nATRASADA\nR$ 1.623,90\nVencimento: 02/10/2026\nEMITIR 2ª VIA',
                criar_pdf_fatura('400276345', '09/2026', vencimento='02/10/2026'),
            ),
            (
                'OUTUBRO/26\nATRASADA\nR$ 1.636,03\nVencimento: 08/11/2026\nEMITIR 2ª VIA',
                criar_pdf_fatura('400276345', '10/2026', vencimento='08/11/2026'),
            ),
            (
                'NOVEMBRO/26\nATRASADA\nR$ 1.582,24\nVencimento: 05/12/2026\nEMITIR 2ª VIA',
                criar_pdf_fatura('400276345', '11/2026', vencimento='05/12/2026'),
            ),
        ]

        page = FakePage()
        page.active_matricula = '400424312'
        page.options = ['Matrícula 400424312', 'Matrícula 400276345']
        page.invoice_cards = list(cartao_alvaro)
        leituras_apos_troca = {'n': 0}
        original_get_by_role = page.get_by_role

        def get_by_role_com_atraso(role, **kwargs):
            if page.active_matricula == '400276345' and role == 'button':
                leituras_apos_troca['n'] += 1
                if leituras_apos_troca['n'] >= 3:
                    page.invoice_cards = list(cartoes_maturaca)
            return original_get_by_role(role, **kwargs)

        page.get_by_role = get_by_role_com_atraso

        sessao, ctx, brw, _pw = self._criar_sessao(page)
        try:
            sessao._browser = brw
            sessao._context = ctx
            sessao._page = page
            alvo_mat = {
                'ultima_ref_paga': '2026-08',
                'ultimo_venc_pago': '2026-09',
                'proxima_ref': '2026-09',
                'proximo_venc': '2026-10',
            }
            with tempfile.TemporaryDirectory() as tmpdir:
                salvos = sessao.capturar(
                    '400276345',
                    'CONDOMINIO DO EDIFICIO MATURACA V',
                    Path(tmpdir),
                    hoje=date(2026, 12, 17),
                    alvo=alvo_mat,
                )
            nomes_salvos = sorted(p.name for p in salvos)
            self.assertEqual(len(nomes_salvos), 3)
            self.assertTrue(any('REF 09-2026' in n for n in nomes_salvos))
            self.assertTrue(any('REF 10-2026' in n for n in nomes_salvos))
            self.assertTrue(any('REF 11-2026' in n for n in nomes_salvos))
            resumo = sessao.ultimo_resumo('400276345')
            valores = {v['valor'] for v in resumo['vencidas']}
            self.assertEqual(valores, {'R$ 1.623,90', 'R$ 1.636,03', 'R$ 1.582,24'})
            self.assertNotIn('R$ 5.205,00', valores)
        finally:
            sessao.fechar()

    def test_detecta_divergencia_vencida_pelo_pdf_mesmo_sem_texto_no_card(self):
        # Mesmo se o texto do card no DOM não trouxer ATRASADA/vencimento,
        # o PDF baixado (REF 11/2026, Venc. 25/11/2026) ainda aciona a divergência
        # Superlógica × Portal em vez de reportar "Faturas em dia".
        page = FakePage()
        page.active_matricula = '400424312'
        pdf_nov = criar_pdf_fatura('400424312', '11/2026', vencimento='25/11/2026')
        page.invoice_cards = [
            ('Pague com PIX\nCÓDIGO QR ABRIR\nCOPIAR\nEMITIR 2ª VIA', pdf_nov),
        ]
        sessao, ctx, brw, _pw = self._criar_sessao(page)
        try:
            sessao._browser = brw
            sessao._context = ctx
            sessao._page = page
            alvo = {
                'ultima_ref_paga': '2026-11',
                'ultimo_venc_pago': '2026-11',
                'proxima_ref': '2026-12',
                'proximo_venc': '2026-12',
            }
            with tempfile.TemporaryDirectory() as tmpdir, self.assertRaises(CapturaPendente) as ctx_err:
                sessao.capturar(
                    '400424312',
                    'CONDOMINIO DO EDIFICIO ALVARO DA COSTA MELO XIX',
                    Path(tmpdir),
                    hoje=date(2026, 12, 17),
                    alvo=alvo,
                )
            msg = str(ctx_err.exception)
            self.assertIn('Divergência Superlógica × Portal', msg)
            self.assertIn('11/2026', msg)
            self.assertIn('25/11/2026', msg)
            resumo = sessao.ultimo_resumo('400424312')
            self.assertEqual(len(resumo['vencidas']), 1)
            self.assertEqual(resumo['vencidas'][0]['vencimento'], '2026-11-25')
        finally:
            sessao.fechar()

    def test_alvorada_olaria_baixa_faturas_com_vencimento_janeiro_e_fevereiro(self):
        # Caso real Alvorada - Olaria (400066184): Superlógica aponta última paga 12/2026
        # (buscando 01/2027 a 03/2027), e portal tem 26 DE NOVEMBRO (Venc. 01/01/2027) e
        # DEZEMBRO/26 (Venc. 01/02/2027) -> ambas devem ser baixadas pelo mês de vencimento!
        page = FakePage()
        page.active_matricula = '400066184'
        pdf_jan = criar_pdf_fatura('400066184', '11/2026', vencimento='01/01/2027')
        pdf_fev = criar_pdf_fatura('400066184', '12/2026', vencimento='01/02/2027')
        page.invoice_cards = [
            ('26 DE NOVEMBRO\nEM ABERTO\nR$ 2.571,22\nConsumo: 195 m3\nVencimento: 01/01/2027\nEMITIR 2ª VIA', pdf_jan),
            ('DEZEMBRO/26\nEM ABERTO\nR$ 2.638,80\nConsumo: 195 m3\nVencimento: 01/02/2027\nEMITIR 2ª VIA', pdf_fev),
        ]
        sessao, ctx, brw, _pw = self._criar_sessao(page)
        try:
            sessao._browser = brw
            sessao._context = ctx
            sessao._page = page
            alvo = {
                'ultima_ref_paga': '2026-12',
                'ultimo_venc_pago': '2026-12',
                'proxima_ref': '2027-01',
                'proximo_venc': '2027-01',
            }
            with tempfile.TemporaryDirectory() as tmpdir:
                salvos = sessao.capturar(
                    '400066184',
                    'CONDOMINIO EDIFICIO ALVORADA - OLARIA',
                    Path(tmpdir),
                    hoje=date(2026, 12, 18),
                    alvo=alvo,
                )
            nomes = sorted(p.name for p in salvos)
            self.assertEqual(len(nomes), 2)
            self.assertTrue(any('VENC 01-01-2027' in n for n in nomes))
            self.assertTrue(any('VENC 01-02-2027' in n for n in nomes))
        finally:
            sessao.fechar()

    def test_dona_isabel_baixa_ref_novembro_com_vencimento_invertido_mm_dd_yyyy(self):
        # Portal da Águas do Rio exibiu Vencimento: 01/10/2027 (10/01/2027) e 02/10/2027 (10/02/2027)
        # nos cards da Dona Isabel (400070783); ambos os PDFs reais têm 10/01/2027 e 10/02/2027.
        page = FakePage()
        page.active_matricula = '400070783'
        pdf_nov = criar_pdf_fatura('400070783', '11/2026', vencimento='10/01/2027')
        pdf_dez = criar_pdf_fatura('400070783', '12/2026', vencimento='10/02/2027')
        page.invoice_cards = [
            ('26 DE NOVEMBRO\nEM ABERTO\nR$ 2.082,00\nVencimento: 01/10/2027\nEMITIR 2ª VIA', pdf_nov),
            ('DEZEMBRO/26\nEM ABERTO\nR$ 2.154,92\nVencimento: 02/10/2027\nEMITIR 2ª VIA', pdf_dez),
        ]
        sessao, ctx, brw, _pw = self._criar_sessao(page)
        try:
            sessao._browser = brw
            sessao._context = ctx
            sessao._page = page
            alvo = {
                'ultima_ref_paga': '2026-12',
                'ultimo_venc_pago': '2026-12',
                'proxima_ref': '2027-01',
                'proximo_venc': '2027-01',
            }
            with tempfile.TemporaryDirectory() as tmpdir:
                salvos = sessao.capturar(
                    '400070783',
                    'CONDOMINIO DO EDIFICIO DONA ISABEL',
                    Path(tmpdir),
                    hoje=date(2026, 12, 18),
                    alvo=alvo,
                )
            nomes = sorted(p.name for p in salvos)
            self.assertEqual(len(nomes), 2)
            self.assertTrue(any('REF 11-2026 - VENC 10-01-2027' in n for n in nomes))
            self.assertTrue(any('REF 12-2026 - VENC 10-02-2027' in n for n in nomes))
        finally:
            sessao.fechar()

    def test_nao_baixa_novamente_cartao_cujo_pdf_ja_esta_na_pasta(self):
        # Pasta já tem o PDF de REF 11/2026 (Venc. 25/12/2026), mas ainda não tem REF 12/2026 (Venc. 25/01/2027).
        # O robô deve pular o clique/download do primeiro cartão e baixar SOMENTE o segundo!
        page = FakePage()
        page.active_matricula = '400157020'
        pdf_nov = criar_pdf_fatura('400157020', '11/2026', vencimento='25/12/2026')
        pdf_dez = criar_pdf_fatura('400157020', '12/2026', vencimento='25/01/2027')
        page.invoice_cards = [
            ('26 DE NOVEMBRO\nEM ABERTO\nR$ 1.735,00\nVencimento: 25/12/2026\nEMITIR 2ª VIA', pdf_nov),
            ('DEZEMBRO/26\nEM ABERTO\nR$ 1.760,33\nVencimento: 25/01/2027\nEMITIR 2ª VIA', pdf_dez),
        ]
        sessao, ctx, brw, _pw = self._criar_sessao(page)
        try:
            sessao._browser = brw
            sessao._context = ctx
            sessao._page = page
            with tempfile.TemporaryDirectory() as tmpdir:
                destino = Path(tmpdir)
                pasta_condo = destino / 'CONDOMINIO FLORANIA 28'
                pasta_condo.mkdir(parents=True, exist_ok=True)
                ja_existente = pasta_condo / 'CONDOMINIO FLORANIA 28 - REF 11-2026 - VENC 25-12-2026 - 400157020.pdf'
                ja_existente.write_bytes(pdf_nov)

                salvos = sessao.capturar(
                    '400157020',
                    'CONDOMINIO FLORANIA 28',
                    destino,
                    hoje=date(2026, 12, 18),
                )
            nomes = sorted(p.name for p in salvos)
            self.assertEqual(len(nomes), 2)
            self.assertEqual(len(page.clicked_cards), 1)
            self.assertIn('25/01/2027', page.clicked_cards[0])
            self.assertNotIn('25/12/2026', page.clicked_cards[0])
        finally:
            sessao.fechar()


if __name__ == '__main__':
    unittest.main()
