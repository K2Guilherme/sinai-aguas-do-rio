import asyncio
import atexit
import json
import os
import tempfile
import unittest
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import MagicMock, patch

import pymupdf

_TEMP_INICIAL = tempfile.TemporaryDirectory()
atexit.register(_TEMP_INICIAL.cleanup)
os.environ.setdefault('SINAI_DADOS', _TEMP_INICIAL.name)

import sinai.web as web  # noqa: E402
from sinai.arquivo import salvar_pdf  # noqa: E402


@dataclass
class AsgiResponse:
    status_code: int
    headers: dict[str, str]
    body: bytes

    def json(self):
        return json.loads(self.body.decode('utf-8'))

    @property
    def text(self) -> str:
        return self.body.decode('utf-8', errors='replace')


class AsgiTestClient:
    def __init__(self, app, host: str = '127.0.0.1'):
        self.app = app
        self.host = host

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body=None,
        raw_body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> AsgiResponse:
        corpo = b''
        req_headers = [(b'host', self.host.encode('latin-1'))]
        if json_body is not None:
            corpo = json.dumps(json_body).encode('utf-8')
            req_headers.append((b'content-type', b'application/json'))
            req_headers.append((b'content-length', str(len(corpo)).encode('latin-1')))
        elif raw_body is not None:
            corpo = raw_body
            req_headers.append((b'content-length', str(len(corpo)).encode('latin-1')))
        if headers:
            for k, v in headers.items():
                req_headers.append((k.lower().encode('latin-1'), v.encode('latin-1')))

        caminho, _, query = path.partition('?')
        scope = {
            'type': 'http',
            'asgi': {'version': '3.0', 'spec_version': '2.3'},
            'http_version': '1.1',
            'method': method.upper(),
            'scheme': 'http',
            'path': caminho,
            'raw_path': caminho.encode('latin-1'),
            'query_string': query.encode('latin-1'),
            'headers': req_headers,
            'client': ('127.0.0.1', 12345),
            'server': (self.host, 80),
        }

        status = 500
        resp_headers: dict[str, str] = {}
        chunks: list[bytes] = []

        async def executar():
            concluido = asyncio.Event()
            enviado = False

            async def receive():
                nonlocal enviado
                if not enviado:
                    enviado = True
                    return {'type': 'http.request', 'body': corpo, 'more_body': False}
                await concluido.wait()
                return {'type': 'http.disconnect'}

            async def send(message):
                nonlocal status
                if message['type'] == 'http.response.start':
                    status = message['status']
                    for k, v in message.get('headers', []):
                        resp_headers[k.decode('latin-1').lower()] = v.decode('latin-1')
                elif message['type'] == 'http.response.body':
                    chunks.append(message.get('body', b''))
                    if not message.get('more_body', False):
                        concluido.set()

            await self.app(scope, receive, send)

        asyncio.run(executar())
        return AsgiResponse(status_code=status, headers=resp_headers, body=b''.join(chunks))

    def get(self, path: str, **kwargs) -> AsgiResponse:
        return self.request('GET', path, **kwargs)

    def post(self, path: str, *, json=None, **kwargs) -> AsgiResponse:
        return self.request('POST', path, json_body=json, **kwargs)

    def put(self, path: str, *, json=None, **kwargs) -> AsgiResponse:
        return self.request('PUT', path, json_body=json, **kwargs)

    def delete(self, path: str, **kwargs) -> AsgiResponse:
        return self.request('DELETE', path, **kwargs)


class WebApiTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.dados_dir = Path(self._tmpdir.name)
        self._orig_dados = web.DADOS
        self._orig_faturas = web.PASTA_FATURAS
        self._orig_sl = web.superlogica_atual
        self._orig_sync = web.sincronizacao_atual
        self._orig_sync_auto = web.sincronizacao_auto_executada
        self._orig_busca = web.busca_atual
        self._orig_pendentes = web.pendentes_anexo_atual
        self._orig_gemini = web.gemini_chave_atual

        web.DADOS = self.dados_dir
        web.PASTA_FATURAS = self.dados_dir / 'faturas'
        web.superlogica_atual = None
        web.sincronizacao_atual = None
        web.sincronizacao_auto_executada = False
        web.busca_atual = None
        web.pendentes_anexo_atual = None
        web.gemini_chave_atual = None

        self.client = AsgiTestClient(web.app)

    def tearDown(self):
        web.DADOS = self._orig_dados
        web.PASTA_FATURAS = self._orig_faturas
        web.superlogica_atual = self._orig_sl
        web.sincronizacao_atual = self._orig_sync
        web.sincronizacao_auto_executada = self._orig_sync_auto
        web.busca_atual = self._orig_busca
        web.pendentes_anexo_atual = self._orig_pendentes
        web.gemini_chave_atual = self._orig_gemini
        self._tmpdir.cleanup()

    def test_paginas_e_endpoints_basicos(self):
        for rota in ('/', '/superlogica', '/api/captura', '/api/superlogica/status', '/api/matriculas'):
            with self.subTest(rota=rota):
                resp = self.client.get(rota)
                self.assertEqual(resp.status_code, 200)

        self.assertEqual(
            self.client.get('/api/superlogica/status').json(),
            {'configurado': False, 'persistido': False},
        )
        fav = self.client.get('/favicon.ico')
        self.assertEqual(fav.status_code, 200)
        self.assertIn('svg', fav.headers.get('content-type', ''))
        captura = self.client.get('/api/captura').json()
        self.assertIn('disponivel', captura)
        self.assertIn('sessao_aberta', captura)
        self.assertIn('autenticado', captura)
        self.assertIn('modo', captura)
        self.assertIn('mensagem', captura)

    def test_endpoints_controle_portal(self):
        orig_sessao = web.sessao_portal
        fake_sessao = MagicMock()
        estados = [
            {'disponivel': True, 'sessao_aberta': False, 'autenticado': False, 'url_portal': False},
            {'disponivel': True, 'sessao_aberta': True, 'autenticado': False, 'url_portal': True},
            {'disponivel': True, 'sessao_aberta': True, 'autenticado': True, 'url_portal': True},
            {'disponivel': True, 'sessao_aberta': False, 'autenticado': False, 'url_portal': False},
        ]
        fake_sessao.estado.side_effect = estados
        web.sessao_portal = fake_sessao
        try:
            inicial = self.client.get('/api/captura')
            self.assertEqual(inicial.status_code, 200)
            self.assertEqual(inicial.json()['modo'], 'pronto_para_abrir')

            aberto = self.client.post('/api/portal/abrir')
            self.assertEqual(aberto.status_code, 200)
            fake_sessao.abrir.assert_called_once()
            self.assertTrue(aberto.json()['sessao_aberta'])
            self.assertEqual(aberto.json()['modo'], 'aguardando_login')

            minimizado = self.client.post('/api/portal/esconder')
            self.assertEqual(minimizado.status_code, 200)
            fake_sessao.esconder.assert_called_once()
            self.assertEqual(minimizado.json()['modo'], 'segundo_plano')

            fechado = self.client.post('/api/portal/fechar')
            self.assertEqual(fechado.status_code, 200)
            fake_sessao.fechar.assert_called_once()
            self.assertFalse(fechado.json()['sessao_aberta'])
        finally:
            web.sessao_portal = orig_sessao

    def test_crud_matriculas(self):
        self.assertEqual(self.client.get('/api/matriculas').json(), [])

        criado = self.client.post('/api/matriculas', json={
            'condominio': '  Condomínio   Teste  ',
            'matricula': '400159783-0',
        })
        self.assertEqual(criado.status_code, 201)
        self.assertEqual(criado.json(), {'matricula': '400159783', 'condominio': 'Condomínio Teste'})

        duplicado = self.client.post('/api/matriculas', json={
            'condominio': 'Outro Condomínio',
            'matricula': '400159783',
        })
        self.assertEqual(duplicado.status_code, 409)

        invalido = self.client.post('/api/matriculas', json={
            'condominio': 'Condomínio Teste',
            'matricula': 'abc',
        })
        self.assertEqual(invalido.status_code, 422)

        lista = self.client.get('/api/matriculas').json()
        self.assertEqual(len(lista), 1)
        self.assertEqual(lista[0]['matricula'], '400159783')
        self.assertEqual(lista[0]['origem'], 'local')

        removido = self.client.delete('/api/matriculas/400159783-0')
        self.assertEqual(removido.status_code, 204)
        self.assertEqual(self.client.get('/api/matriculas').json(), [])

        ausente = self.client.delete('/api/matriculas/400159783')
        self.assertEqual(ausente.status_code, 404)

    def test_gravar_matriculas_importadas_inseridas_existentes_e_conflitos(self):
        self.client.post('/api/matriculas', json={
            'condominio': 'Condomínio Alfa',
            'matricula': '111222333',
        })
        self.client.post('/api/matriculas', json={
            'condominio': 'Condomínio Beta',
            'matricula': '222333444',
        })

        res = web.gravar_matriculas_importadas({
            '111222333': {'1': 'Condominio Alfa'},
            '222333444': {'1': 'Condomínio Alfa'},
            '333444555': {'1': 'Condomínio Alfa'},
            '444555666': {'1': 'Condomínio Alfa', '2': 'Condomínio Beta'},
        })

        self.assertEqual(res['inseridas'], 1)
        self.assertEqual(res['matriculas_inseridas'], ['333444555'])
        self.assertEqual(res['existentes'], 1)
        self.assertEqual(len(res['conflitos']), 2)
        conflitos_por_mat = {c['matricula']: c for c in res['conflitos']}
        self.assertIn('222333444', conflitos_por_mat)
        self.assertIn('444555666', conflitos_por_mat)

    def test_sincronizar_condominio_zero_e_especifico_com_cliente_mockado(self):
        fake = MagicMock()
        fake.condominios.return_value = [
            {'id': '10', 'nome': 'Condo A', 'matriculas': []},
            {'id': '20', 'nome': 'Condo B', 'matriculas': ['200200200']},
        ]

        def fake_despesas(condominio, inicio, fim, pagina):
            if condominio == 10:
                return {
                    'despesas': [{'id': 'd1', 'matriculas': ['100100100']}],
                    'tem_proxima': False,
                    'pagina': pagina,
                    'despesas_agua_sem_matricula': 1,
                    'campos_agua_sem_matricula': ['st_descricao_des'],
                }
            return {
                'despesas': [{'id': 'd2', 'matriculas': []}],
                'tem_proxima': False,
                'pagina': pagina,
                'despesas_agua_sem_matricula': 0,
                'campos_agua_sem_matricula': [],
            }

        fake.despesas.side_effect = fake_despesas
        web.superlogica_atual = fake

        self.assertTrue(self.client.get('/api/superlogica/status').json()['configurado'])

        resp_lote = self.client.post('/api/matriculas/sincronizar', json={
            'condominio': 0,
            'inicio': '2026-11-01',
            'fim': '2026-11-30',
        })
        self.assertEqual(resp_lote.status_code, 202)
        self.assertEqual(resp_lote.json(), {'ativo': True})

        estado = self.client.get('/api/matriculas/sincronizacao').json()
        self.assertFalse(estado['ativo'])
        self.assertEqual(estado['total'], 2)
        self.assertEqual(estado['indice'], 2)
        self.assertEqual(estado['resultado']['inseridas'], 2)
        self.assertEqual(estado['resultado']['matriculas_inseridas'], ['100100100', '200200200'])
        self.assertEqual(estado['resultado']['existentes'], 0)
        self.assertEqual(estado['resultado']['conflitos'], [])
        self.assertEqual(
            estado['diagnostico_agua'],
            [{'condominio': 'Condo A', 'despesas': 1, 'campos': ['st_descricao_des']}],
        )

        cadastradas = self.client.get('/api/matriculas').json()
        self.assertEqual(
            [(m['matricula'], m['origem']) for m in cadastradas],
            [('100100100', 'superlogica'), ('200200200', 'superlogica')],
        )

        resp_especifico = self.client.post('/api/matriculas/sincronizar', json={
            'condominio': 10,
            'inicio': '2026-11-01',
            'fim': '2026-11-30',
        })
        self.assertEqual(resp_especifico.status_code, 202)
        estado_especifico = self.client.get('/api/matriculas/sincronizacao').json()
        self.assertFalse(estado_especifico['ativo'])
        self.assertEqual(estado_especifico['total'], 1)
        self.assertEqual(estado_especifico['condominio'], 'Condo A')
        self.assertEqual(estado_especifico['resultado']['inseridas'], 0)
        self.assertEqual(estado_especifico['resultado']['matriculas_inseridas'], [])
        self.assertEqual(estado_especifico['resultado']['existentes'], 1)

        resp_inexistente = self.client.post('/api/matriculas/sincronizar', json={
            'condominio': 999,
            'inicio': '2026-11-01',
            'fim': '2026-11-30',
        })
        self.assertEqual(resp_inexistente.status_code, 404)

        resp_data_invalida = self.client.post('/api/matriculas/sincronizar', json={
            'condominio': 0,
            'inicio': '2026-11-30',
            'fim': '2026-11-01',
        })
        self.assertEqual(resp_data_invalida.status_code, 422)

    def test_download_multiplos_pdfs_por_indice(self):
        pasta = web.PASTA_FATURAS.resolve() / 'Condo A'
        pasta.mkdir(parents=True, exist_ok=True)
        arq0 = pasta / 'Condo A - REF 11-2026 - VENC 10-12-2026 - 400159783.pdf'
        arq1 = pasta / 'Condo A - REF 12-2026 - VENC 10-01-2027 - 400159783.pdf'
        arq0.write_bytes(b'%PDF-1.4\nnov')
        arq1.write_bytes(b'%PDF-1.4\ndez')

        web.busca_atual = {
            'id': 'busca-multi',
            'ativo': False,
            'itens': [{
                'matricula': '400159783',
                'condominio': 'Condo A',
                'estado': 'salvo',
                'mensagem': '2 PDFs salvos.',
                'arquivo': arq0.relative_to(web.PASTA_FATURAS.resolve()).as_posix(),
                'arquivos': [
                    arq0.relative_to(web.PASTA_FATURAS.resolve()).as_posix(),
                    arq1.relative_to(web.PASTA_FATURAS.resolve()).as_posix(),
                ],
            }],
        }

        resp0 = self.client.get('/api/buscas/busca-multi/400159783/pdf?indice=0')
        self.assertEqual(resp0.status_code, 200)
        self.assertEqual(resp0.body, b'%PDF-1.4\nnov')

        resp1 = self.client.get('/api/buscas/busca-multi/400159783/pdf?indice=1')
        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(resp1.body, b'%PDF-1.4\ndez')

        resp2 = self.client.get('/api/buscas/busca-multi/400159783/pdf?indice=2')
        self.assertEqual(resp2.status_code, 404)

    def test_busca_faturas_em_dia_gera_txt_e_serve_download(self):
        self.client.post('/api/matriculas', json={
            'condominio': 'Condo Em Dia',
            'matricula': '400159783',
        })
        trabalho = {
            'id': 'busca-em-dia',
            'ativo': True,
            'itens': [{
                'matricula': '400159783',
                'condominio': 'Condo Em Dia',
                'estado': 'aguardando',
                'mensagem': 'Na fila.',
            }],
        }
        web.busca_atual = trabalho

        with patch.object(
            web,
            'capturar_fatura',
            side_effect=web.SemFaturas('Faturas em dia: Você está com as faturas em dia.'),
        ):
            web.executar_busca(trabalho)

        estado = self.client.get('/api/buscas/atual').json()
        self.assertFalse(estado['ativo'])
        item = estado['itens'][0]
        self.assertEqual(item['estado'], 'em_dia')
        self.assertEqual(item['mensagem'], 'Faturas em dia: Você está com as faturas em dia.')
        self.assertTrue(item['arquivo'].endswith('400159783 - EM DIA.txt'))

        caminho_txt = web.PASTA_FATURAS.resolve() / item['arquivo']
        self.assertTrue(caminho_txt.is_file())

        resp_txt = self.client.get('/api/buscas/busca-em-dia/400159783/txt')
        self.assertEqual(resp_txt.status_code, 200)
        self.assertTrue(resp_txt.headers.get('content-type', '').startswith('text/plain'))
        conteudo = resp_txt.body.decode('utf-8')
        self.assertIn('Condomínio: Condo Em Dia', conteudo)
        self.assertIn('Matrícula: 400159783', conteudo)
        self.assertIn('Situação: Faturas em dia', conteudo)
        self.assertIn('Você está com as faturas em dia.', conteudo)

        resp_pdf = self.client.get('/api/buscas/busca-em-dia/400159783/pdf')
        self.assertEqual(resp_pdf.status_code, 404)

    def test_configuracao_pasta_destino_e_busca_na_pasta_personalizada(self):
        inicial = self.client.get('/api/configuracao/pasta')
        self.assertEqual(inicial.status_code, 200)
        dados_inicial = inicial.json()
        self.assertFalse(dados_inicial['personalizada'])
        self.assertEqual(dados_inicial['pasta'], dados_inicial['padrao'])

        relativa = self.client.put('/api/configuracao/pasta', json={'pasta': 'pasta_relativa/faturas'})
        self.assertEqual(relativa.status_code, 422)

        with tempfile.TemporaryDirectory() as pasta_tmp:
            pasta_personalizada = Path(pasta_tmp).resolve() / 'destino_customizado'
            atualizada = self.client.put('/api/configuracao/pasta', json={'pasta': str(pasta_personalizada)})
            self.assertEqual(atualizada.status_code, 200)
            dados_atualizada = atualizada.json()
            self.assertTrue(dados_atualizada['personalizada'])
            self.assertEqual(dados_atualizada['pasta'], str(pasta_personalizada))
            self.assertTrue(pasta_personalizada.is_dir())

            with pymupdf.open() as doc:
                pagina = doc.new_page()
                pagina.insert_text(
                    (72, 72),
                    'Águas do Rio\nMatrícula: 400159783\nReferência: 12/2026\nVencimento: 10/01/2027',
                )
                pdf_bytes = doc.tobytes()

            trabalho = {
                'id': 'busca-custom',
                'ativo': True,
                'itens': [
                    {
                        'matricula': '400159783',
                        'condominio': 'Condo PDF',
                        'estado': 'aguardando',
                        'mensagem': 'Na fila.',
                    },
                    {
                        'matricula': '400159784',
                        'condominio': 'Condo Em Dia',
                        'estado': 'aguardando',
                        'mensagem': 'Na fila.',
                    },
                ],
            }
            web.busca_atual = trabalho

            def fake_capturar(matricula: str, condominio: str, destino: Path, **_kwargs):
                if matricula == '400159783':
                    origem = Path(pasta_tmp) / 'origem.pdf'
                    origem.write_bytes(pdf_bytes)
                    return [salvar_pdf(origem, destino, condominio, matricula)]
                raise web.SemFaturas('Faturas em dia: tudo certo.')

            with patch.object(web, 'capturar_fatura', side_effect=fake_capturar):
                web.executar_busca(trabalho)

            esperado_pdf = (
                pasta_personalizada / 'Condo PDF' / 'Condo PDF - REF 12-2026 - VENC 10-01-2027 - 400159783.pdf'
            )
            self.assertTrue(esperado_pdf.is_file())
            self.assertEqual(esperado_pdf.read_bytes(), pdf_bytes)

            txts = list((pasta_personalizada / 'Condo Em Dia').glob('* - 400159784 - EM DIA.txt'))
            self.assertEqual(len(txts), 1)
            self.assertTrue(txts[0].is_file())

            resp_pdf = self.client.get('/api/buscas/busca-custom/400159783/pdf')
            self.assertEqual(resp_pdf.status_code, 200)
            self.assertEqual(resp_pdf.body, pdf_bytes)

            resp_txt = self.client.get('/api/buscas/busca-custom/400159784/txt')
            self.assertEqual(resp_txt.status_code, 200)
            self.assertIn('Condomínio: Condo Em Dia', resp_txt.body.decode('utf-8'))

            resetada = self.client.put('/api/configuracao/pasta', json={'pasta': ''})
            self.assertEqual(resetada.status_code, 200)
            dados_reset = resetada.json()
            self.assertFalse(dados_reset['personalizada'])
            self.assertEqual(dados_reset['pasta'], dados_reset['padrao'])

    def test_executar_busca_com_superlogica_passa_alvo_e_grava_txt_com_referencia(self):
        from sinai.superlogica import despesa

        web.gravar_matriculas_importadas({
            '400159783': {'10': 'Condo PDF'},
            '400159784': {'20': 'Condo Em Dia'},
        })

        class FakeSuperlogica:
            def despesas(self, condominio: int, inicio, fim, pagina: int) -> dict:
                if condominio == 10:
                    return {
                        'despesas': [
                            despesa({
                                'id_despesa_des': '1',
                                'st_nome_for': 'Águas do Rio',
                                'st_descricao_des': 'Mat. 400159783',
                                'dt_competencia_des': '10/01/2026',
                                'dt_vencimento_des': '11/15/2026',
                                'dt_liquidacao_des': '11/14/2026',
                            }),
                        ],
                        'tem_proxima': False,
                        'pagina': pagina,
                    }
                return {
                    'despesas': [
                        despesa({
                            'id_despesa_des': '2',
                            'st_nome_for': 'Águas do Rio',
                            'st_descricao_des': 'Consumo mensal sem matrícula explícita',
                            'dt_competencia_des': '10/01/2026',
                            'dt_vencimento_des': '11/20/2026',
                            'dt_liquidacao_des': '11/19/2026',
                        }),
                    ],
                    'tem_proxima': False,
                    'pagina': pagina,
                }

        web.superlogica_atual = FakeSuperlogica()

        with tempfile.TemporaryDirectory() as tmp_pdf:
            with pymupdf.open() as doc:
                pagina = doc.new_page()
                pagina.insert_text(
                    (72, 72),
                    'Águas do Rio\nMatrícula: 400159783\nReferência: 11/2026\nVencimento: 15/12/2026',
                )
                pdf_bytes = doc.tobytes()

            trabalho = {
                'id': 'busca-sl',
                'ativo': True,
                'itens': [
                    {
                        'matricula': '400159783',
                        'condominio': 'Condo PDF',
                        'estado': 'aguardando',
                        'mensagem': 'Na fila.',
                    },
                    {
                        'matricula': '400159784',
                        'condominio': 'Condo Em Dia',
                        'estado': 'aguardando',
                        'mensagem': 'Na fila.',
                    },
                ],
            }
            web.busca_atual = trabalho
            alvos_recebidos = {}

            def fake_capturar(matricula: str, condominio: str, destino: Path, *, alvo=None, **_kwargs):
                alvos_recebidos[matricula] = alvo
                if matricula == '400159783':
                    origem = Path(tmp_pdf) / 'origem.pdf'
                    origem.write_bytes(pdf_bytes)
                    return [salvar_pdf(origem, destino, condominio, matricula)]
                raise web.SemFaturas('Sem fatura em aberto para 11/2026 (última paga: 10/2026).')

            with patch.object(web, 'capturar_fatura', side_effect=fake_capturar):
                web.executar_busca(trabalho)

        alvo_esperado = {
            'ultima_ref_paga': '2026-10',
            'ultimo_venc_pago': '2026-11',
            'proxima_ref': '2026-11',
            'proximo_venc': '2026-12',
        }
        self.assertEqual(alvos_recebidos['400159783'], alvo_esperado)
        self.assertEqual(alvos_recebidos['400159784'], alvo_esperado)

        estado = self.client.get('/api/buscas/atual').json()
        self.assertFalse(estado['ativo'])
        item_pdf, item_txt = estado['itens']
        self.assertEqual(item_pdf['estado'], 'salvo')
        self.assertEqual(item_pdf['alvo_texto'], 'Última paga: 10/2026 · Buscando: 11/2026 a 01/2027')
        self.assertEqual(
            item_pdf['arquivo'],
            'Condo PDF/Condo PDF - REF 11-2026 - VENC 15-12-2026 - 400159783.pdf',
        )

        self.assertEqual(item_txt['estado'], 'em_dia')
        self.assertEqual(item_txt['alvo_texto'], 'Última paga: 10/2026 · Buscando: 11/2026 a 01/2027')

        resp_txt = self.client.get('/api/buscas/busca-sl/400159784/txt')
        self.assertEqual(resp_txt.status_code, 200)
        conteudo_txt = resp_txt.body.decode('utf-8')
        self.assertIn('Referência alvo: 11/2026 a 01/2027', conteudo_txt)
        self.assertIn('Última paga (Superlógica): 10/2026', conteudo_txt)

    def test_juntar_vinculos_separa_condominios_com_mesmo_nome_e_cnpj(self):
        with closing(web.conectar()) as banco, banco:
            banco.execute("INSERT INTO matriculas VALUES ('111111111', 'Edifício Duplicado')")
            banco.execute("INSERT INTO vinculos_superlogica VALUES ('111111111', '501')")
            banco.execute("INSERT INTO matriculas VALUES ('222222222', 'Edifício Duplicado')")
            banco.execute("INSERT INTO vinculos_superlogica VALUES ('222222222', '502')")

        resultado = web.juntar_vinculos([
            {'id': '501', 'nome': 'Edifício Duplicado', 'cnpj': '12.345.678/0001-99', 'matriculas': []},
            {'id': '502', 'nome': 'Edifício Duplicado', 'cnpj': '12.345.678/0001-99', 'matriculas': []},
        ])
        self.assertEqual(resultado[0]['matriculas_locais'], ['111111111'])
        self.assertEqual(resultado[1]['matriculas_locais'], ['222222222'])

    def test_filtro_sem_anexo_validacao_e_fallback_vinculos(self):
        from datetime import date
        from sinai.superlogica import despesa

        self.assertIsNone(self.client.get('/api/superlogica/sem-anexo').json())

        # Pré-cadastra vínculo local para o Condo B (fallback quando a despesa não traz matrícula na descrição)
        web.gravar_matriculas_importadas({
            '200200200': {'20': 'Condo B'},
            '300300300': {'30': 'Condo C'},
        })

        fake = MagicMock()
        fake.condominios.return_value = [
            {'id': '10', 'nome': 'Condo A', 'matriculas': []},
            {'id': '20', 'nome': 'Condo B', 'matriculas': ['200200200']},
            {'id': '30', 'nome': 'Condo C', 'matriculas': ['300300300']},
        ]

        chamadas_despesas = []

        def fake_despesas(condominio, inicio, fim, pagina):
            chamadas_despesas.append((condominio, inicio, fim, pagina))
            if condominio == 10:
                return {
                    'despesas': [
                        despesa({
                            'id_despesa_des': '1',
                            'st_nome_for': 'Águas do Rio',
                            'st_descricao_des': 'Fatura água Mat. 100100100',
                            'dt_vencimento_des': '12/10/2026',
                            'vl_valor_des': '250.00',
                            'fl_anexo_des': 'N',
                        }),
                        despesa({
                            'id_despesa_des': '2',
                            'st_nome_for': 'Light Energia',
                            'st_descricao_des': 'Energia sem anexo',
                            'fl_anexo_des': 'N',
                        }),
                    ],
                    'tem_proxima': False,
                    'pagina': pagina,
                }
            if condominio == 20:
                return {
                    'despesas': [
                        despesa({
                            'id_despesa_des': '3',
                            'st_nome_for': 'AEGEA',
                            'st_descricao_des': 'Consumo mensal sem matrícula na descrição',
                            'dt_vencimento_des': '12/15/2026',
                            'vl_valor_des': '180.00',
                            'anexos': [],
                        }),
                    ],
                    'tem_proxima': False,
                    'pagina': pagina,
                }
            return {
                'despesas': [
                    despesa({
                        'id_despesa_des': '4',
                        'st_nome_for': 'Águas do Rio',
                        'st_descricao_des': 'Fatura água Mat. 300300300',
                        'dt_vencimento_des': '12/20/2026',
                        'vl_valor_des': '320.00',
                        'anexos': [{'id': '99'}],
                    }),
                ],
                'tem_proxima': False,
                'pagina': pagina,
            }

        fake.despesas.side_effect = fake_despesas
        web.superlogica_atual = fake

        invalido = self.client.post('/api/superlogica/sem-anexo', json={'mes': '2026/12'})
        self.assertEqual(invalido.status_code, 422)

        iniciado = self.client.post('/api/superlogica/sem-anexo', json={'mes': '2026-12'})
        self.assertEqual(iniciado.status_code, 202)
        self.assertEqual(iniciado.json(), {'ativo': True})

        estado = self.client.get('/api/superlogica/sem-anexo').json()
        self.assertFalse(estado['ativo'])
        self.assertEqual(estado['mes'], '2026-12')
        self.assertEqual(estado['matriculas_selecionar'], ['100100100', '200200200'])
        self.assertEqual(estado['total_despesas_sem_anexo'], 2)
        self.assertTrue(estado['campo_anexo_detectado'])
        self.assertEqual(estado['falhas'], [])
        self.assertEqual(
            chamadas_despesas,
            [
                (10, date(2026, 12, 1), date(2026, 12, 31), 1),
                (20, date(2026, 12, 1), date(2026, 12, 31), 1),
                (30, date(2026, 12, 1), date(2026, 12, 31), 1),
            ],
        )

        # A matrícula explícita descoberta na despesa (100100100) também fica gravada localmente
        cadastradas = {m['matricula'] for m in self.client.get('/api/matriculas').json()}
        self.assertIn('100100100', cadastradas)

    def test_executar_busca_pula_portal_quando_ja_anexada_no_superlogica(self):
        from datetime import date
        from sinai.superlogica import despesa

        web.gravar_matriculas_importadas({'400159783': {'10': 'Condo Anexado'}})

        class FakeSuperlogica:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                # Janela de 180 dias para proxima_referencia_agua
                if (fim - inicio).days > 40:
                    return {
                        'despesas': [
                            despesa({
                                'id_despesa_des': '1',
                                'st_nome_for': 'Águas do Rio',
                                'st_descricao_des': 'Mat. 400159783',
                                'dt_competencia_des': '10/01/2026',
                                'dt_vencimento_des': '11/15/2026',
                                'dt_liquidacao_des': '11/14/2026',
                            }),
                        ],
                        'tem_proxima': False,
                        'pagina': pagina,
                    }
                # Consulta mensal de despesa_agua_ja_anexada para o alvo 2026-12
                return {
                    'despesas': [
                        despesa({
                            'id_despesa_des': '2',
                            'st_nome_for': 'Águas do Rio',
                            'st_descricao_des': 'Fatura água Mat. 400159783',
                            'dt_vencimento_des': '12/15/2026',
                            'fl_anexo_des': 'S',
                        }),
                    ],
                    'tem_proxima': False,
                    'pagina': pagina,
                }

        web.superlogica_atual = FakeSuperlogica()
        trabalho = {
            'id': 'busca-anexada',
            'ativo': True,
            'itens': [{
                'matricula': '400159783',
                'condominio': 'Condo Anexado',
                'estado': 'aguardando',
                'mensagem': 'Na fila.',
            }],
        }
        web.busca_atual = trabalho

        alvos_passados = []

        def fake_capturar_sem_futuras(matricula, condominio, destino, alvo=None):
            alvos_passados.append(alvo)
            raise web.SemFaturas('Sem fatura em aberto para 01/2027 a 03/2027.')

        with patch.object(web, 'capturar_fatura', side_effect=fake_capturar_sem_futuras) as mock_capturar:
            web.executar_busca(trabalho)

        mock_capturar.assert_called_once()
        self.assertEqual(alvos_passados[0]['proxima_ref'], '2027-01')
        estado = self.client.get('/api/buscas/atual').json()
        self.assertFalse(estado['ativo'])
        item = estado['itens'][0]
        self.assertEqual(item['estado'], 'em_dia')
        self.assertEqual(
            item['mensagem'],
            'Já possui arquivo anexado no Superlógica (12/2026). Sem novas faturas futuras no portal.',
        )
        self.assertIsNone(item['arquivo'])
        self.assertEqual(item['arquivos'], [])

        # Se o portal já tiver fatura futura (01/2027), baixa e guarda mesmo com 12/2026 anexado no Superlógica
        def fake_capturar_com_futura(matricula, condominio, destino, alvo=None):
            pasta = destino / 'Condo Anexado'
            pasta.mkdir(parents=True, exist_ok=True)
            arq = pasta / 'Condo Anexado - REF 01-2027 - VENC 20-01-2027 - 400159783.pdf'
            arq.write_bytes(b'%PDF-1.4 futura')
            return [arq]

        trabalho2 = {
            'id': 'busca-anexada-futura',
            'ativo': True,
            'itens': [{
                'matricula': '400159783',
                'condominio': 'Condo Anexado',
                'estado': 'aguardando',
                'mensagem': 'Na fila.',
            }],
        }
        web.busca_atual = trabalho2
        with patch.object(web, 'capturar_fatura', side_effect=fake_capturar_com_futura):
            web.executar_busca(trabalho2)
        item2 = self.client.get('/api/buscas/atual').json()['itens'][0]
        self.assertEqual(item2['estado'], 'salvo')
        self.assertIn('REF 01-2027', item2['arquivo'])
        self.assertIn('12/2026 já anexado no Superlógica', item2['mensagem'])

    def test_executar_busca_nao_pula_portal_quando_anexo_antigo_no_superlogica(self):
        from datetime import date
        from sinai.superlogica import despesa

        web.gravar_matriculas_importadas({'400276345': {'20': 'Condo Maturaca V'}})

        class FakeSuperlogicaAntigo:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                if (fim - inicio).days > 40:
                    return {
                        'despesas': [
                            despesa({
                                'id_despesa_des': '1',
                                'st_nome_for': 'Águas do Rio',
                                'st_descricao_des': 'Mat. 400276345',
                                'dt_competencia_des': '08/01/2026',
                                'dt_vencimento_des': '09/05/2026',
                                'dt_liquidacao_des': '09/04/2026',
                            }),
                        ],
                        'tem_proxima': False,
                        'pagina': pagina,
                    }
                return {
                    'despesas': [
                        despesa({
                            'id_despesa_des': '2',
                            'st_nome_for': 'Águas do Rio',
                            'st_descricao_des': 'Fatura água Mat. 400276345',
                            'dt_competencia_des': '09/01/2026',
                            'dt_vencimento_des': '10/02/2026',
                            'fl_anexo_des': 'S',
                        }),
                    ],
                    'tem_proxima': False,
                    'pagina': pagina,
                }

        web.superlogica_atual = FakeSuperlogicaAntigo()
        trabalho = {
            'id': 'busca-maturaca',
            'ativo': True,
            'itens': [{
                'matricula': '400276345',
                'condominio': 'Condo Maturaca V',
                'estado': 'aguardando',
                'mensagem': 'Na fila.',
            }],
        }
        web.busca_atual = trabalho

        vencidas_portal = [
            {'referencia': '2026-09', 'vencimento': '2026-10-02', 'valor': 'R$ 1.623,90', 'atrasada': True},
            {'referencia': '2026-10', 'vencimento': '2026-11-08', 'valor': 'R$ 1.636,03', 'atrasada': True},
            {'referencia': '2026-11', 'vencimento': '2026-12-05', 'valor': 'R$ 1.582,24', 'atrasada': True},
        ]

        def fake_capturar(matricula, condominio, destino, alvo=None):
            pasta = destino / 'Condo Maturaca V'
            pasta.mkdir(parents=True, exist_ok=True)
            arq = pasta / 'CONDO MATURACA V - REF 09-2026 - VENC 02-10-2026 - 400276345.pdf'
            arq.write_bytes(b'%PDF-1.4 teste')
            web.sessao_portal._ultimos_resumos[matricula] = {
                'cartoes': vencidas_portal,
                'vencidas': vencidas_portal,
            }
            return [arq]

        with (
            patch.object(web, 'referencias_permitidas', return_value=('2026-11', '2026-12', '2027-01')),
            patch.object(web, 'capturar_fatura', side_effect=fake_capturar) as mock_capturar,
        ):
            web.executar_busca(trabalho)

        mock_capturar.assert_called_once()
        estado = self.client.get('/api/buscas/atual').json()
        item = estado['itens'][0]
        self.assertEqual(item['estado'], 'salvo')
        self.assertEqual(len(item['faturas_vencidas']), 3)
        self.assertIn('Última paga no Superlógica: 08/2026', item['mensagem'])
        self.assertIn('R$ 1.636,03', item['mensagem'])
        self.assertIn('R$ 1.582,24', item['mensagem'])

    def test_executar_busca_pula_portal_quando_pdf_ja_salvo_na_pasta(self):
        from datetime import date

        hoje = date.today()
        ref_str = hoje.strftime('%m/%Y')
        with pymupdf.open() as doc:
            pagina = doc.new_page()
            pagina.insert_text(
                (72, 72),
                f'Águas do Rio\nMatrícula: 400159783\nReferência: {ref_str}',
            )
            pdf_bytes = doc.tobytes()

        origem = self.dados_dir / 'existente.pdf'
        origem.write_bytes(pdf_bytes)
        salvo_existente = salvar_pdf(origem, web.PASTA_FATURAS, 'Condo Em Pasta', '400159783')

        trabalho = {
            'id': 'busca-pasta',
            'ativo': True,
            'itens': [{
                'matricula': '400159783',
                'condominio': 'Condo Em Pasta',
                'estado': 'aguardando',
                'mensagem': 'Na fila.',
            }],
        }
        web.busca_atual = trabalho

        with patch.object(web, 'capturar_fatura', side_effect=web.SemFaturas('Sem novas faturas.')) as mock_capturar:
            web.executar_busca(trabalho)

        mock_capturar.assert_called_once()
        estado = self.client.get('/api/buscas/atual').json()
        self.assertFalse(estado['ativo'])
        item = estado['itens'][0]
        esperado_rel = salvo_existente.relative_to(web.PASTA_FATURAS.resolve()).as_posix()
        self.assertEqual(item['estado'], 'salvo')
        self.assertEqual(
            item['mensagem'],
            'PDF já salvo na pasta do condomínio. Sem novas faturas futuras no portal.',
        )
        self.assertEqual(item['arquivo'], esperado_rel)
        self.assertEqual(item['arquivos'], [esperado_rel])

        resp_pdf = self.client.get('/api/buscas/busca-pasta/400159783/pdf')
        self.assertEqual(resp_pdf.status_code, 200)
        self.assertEqual(resp_pdf.body, pdf_bytes)

    def test_executar_busca_paralela_com_multiplos_navegadores_nao_repete_matricula(self):
        from threading import Lock
        from time import sleep as dormir

        matriculas = ['400100001', '400100002', '400100003', '400100004']
        for idx, mat in enumerate(matriculas, start=1):
            self.client.post('/api/matriculas', json={'condominio': f'Condo Paralelo {idx}', 'matricula': mat})

        class FakeSessaoWorker:
            def __init__(self, nome: str):
                self.nome = nome

            def limpar_resumo(self, _matricula: str) -> None:
                pass

            def ultimo_resumo(self, _matricula: str) -> dict | None:
                return None

        sessoes_fake = [FakeSessaoWorker('perfil_1'), FakeSessaoWorker('perfil_2')]
        registro_lock = Lock()
        processadas: list[tuple[str, str]] = []

        def fake_capturar(matricula, condominio, destino, alvo=None, sessao=None):
            dormir(0.05)
            with registro_lock:
                processadas.append((matricula, sessao.nome if sessao else 'padrao'))
            pasta = destino / condominio
            pasta.mkdir(parents=True, exist_ok=True)
            arq = pasta / f'{condominio} - REF 12-2026 - VENC 20-01-2027 - {matricula}.pdf'
            arq.write_bytes(b'%PDF-1.4 paralelo')
            return [arq]

        trabalho = {
            'id': 'busca-paralela',
            'ativo': True,
            'cancelado': False,
            'navegadores': 2,
            'itens': [
                {'matricula': mat, 'condominio': f'Condo Paralelo {idx}', 'estado': 'aguardando', 'mensagem': 'Na fila.'}
                for idx, mat in enumerate(matriculas, start=1)
            ],
        }
        web.busca_atual = trabalho

        with (
            patch.object(web.pool_portal, 'sessoes', return_value=sessoes_fake) as mock_sessoes,
            patch.object(web, 'capturar_fatura', side_effect=fake_capturar),
        ):
            web.executar_busca(trabalho)

        mock_sessoes.assert_called_once_with(2)
        self.assertEqual(sorted(m for m, _ in processadas), matriculas)
        self.assertEqual(len(processadas), 4)
        self.assertEqual({s for _, s in processadas}, {'perfil_1', 'perfil_2'})
        estado = self.client.get('/api/buscas/atual').json()
        self.assertFalse(estado['ativo'])
        self.assertTrue(all(it['estado'] == 'salvo' for it in estado['itens']))

    def test_executar_busca_continua_lote_apos_runtime_error_no_primeiro_item(self):
        with pymupdf.open() as doc:
            pagina = doc.new_page()
            pagina.insert_text(
                (72, 72),
                'Águas do Rio\nMatrícula: 400159783\nReferência: 12/2026\nVencimento: 15/01/2027',
            )
            pdf_bytes = doc.tobytes()

        trabalho = {
            'id': 'busca-resiliente',
            'ativo': True,
            'itens': [
                {
                    'matricula': '111222333',
                    'condominio': 'Condo Erro',
                    'estado': 'aguardando',
                    'mensagem': 'Na fila.',
                },
                {
                    'matricula': '400159783',
                    'condominio': 'Condo Ok',
                    'estado': 'aguardando',
                    'mensagem': 'Na fila.',
                },
            ],
        }
        web.busca_atual = trabalho

        def fake_capturar(matricula: str, condominio: str, destino: Path, **_kwargs):
            if matricula == '111222333':
                raise RuntimeError('Falha inesperada no item 1')
            origem = self.dados_dir / 'ok.pdf'
            origem.write_bytes(pdf_bytes)
            return [salvar_pdf(origem, destino, condominio, matricula)]

        with patch.object(web, 'capturar_fatura', side_effect=fake_capturar):
            web.executar_busca(trabalho)

        estado = self.client.get('/api/buscas/atual').json()
        self.assertFalse(estado['ativo'])
        item1, item2 = estado['itens']
        self.assertEqual(item1['estado'], 'pendente')
        self.assertEqual(item1['mensagem'], 'Erro inesperado ao consultar esta matrícula.')
        self.assertIsNone(item1['arquivo'])
        self.assertEqual(item1['arquivos'], [])

        self.assertEqual(item2['estado'], 'salvo')
        self.assertEqual(item2['mensagem'], 'PDF salvo.')
        self.assertEqual(
            item2['arquivo'],
            'Condo Ok/Condo Ok - REF 12-2026 - VENC 15-01-2027 - 400159783.pdf',
        )
        self.assertTrue((web.PASTA_FATURAS.resolve() / item2['arquivo']).is_file())

        with closing(web.conectar()) as banco:
            hist = banco.execute('SELECT matricula, tipo, competencia, vencimento, sha256 FROM historico_faturas').fetchall()
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]['matricula'], '400159783')
        self.assertEqual(hist[0]['tipo'], 'pdf')
        self.assertEqual(hist[0]['competencia'], '2026-12')
        self.assertEqual(hist[0]['vencimento'], '2027-01-15')
        self.assertTrue(hist[0]['sha256'])

    def test_persistencia_dpapi_e_desconexao_superlogica(self):
        from sinai.seguranca import desproteger_texto, dpapi_disponivel, proteger_texto

        if dpapi_disponivel():
            cifrado = proteger_texto('segredo-dpapi-123')
            self.assertTrue(cifrado.startswith('dpapi:'))
            self.assertEqual(desproteger_texto(cifrado), 'segredo-dpapi-123')
            self.assertIsNone(desproteger_texto('sem-prefixo'))

        condos_fake = [{'id': '77', 'nome': 'Edifício Persistido', 'cnpj': '11.222.333/0001-44', 'matriculas': []}]
        with patch.object(web.Superlogica, 'condominios', return_value=condos_fake):
            resp = self.client.post('/api/superlogica/conectar', json={
                'app_token': 'app-tok-abc',
                'access_token': 'acc-tok-xyz',
            })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()[0]['id'], '77')

        with closing(web.conectar()) as banco:
            condo_db = banco.execute("SELECT nome, cnpj FROM condominios WHERE id_condominio = '77'").fetchone()
        self.assertIsNotNone(condo_db)
        self.assertEqual(condo_db['nome'], 'Edifício Persistido')
        self.assertEqual(condo_db['cnpj'], '11.222.333/0001-44')

        if dpapi_disponivel():
            self.assertEqual(
                self.client.get('/api/superlogica/status').json(),
                {'configurado': True, 'persistido': True},
            )
            recarregado = web.carregar_superlogica_salva()
            self.assertIsNotNone(recarregado)

        desc = self.client.post('/api/superlogica/desconectar')
        self.assertEqual(desc.status_code, 200)
        self.assertEqual(desc.json(), {'configurado': False, 'persistido': False})
        self.assertIsNone(web.superlogica_atual)
        self.assertIsNone(web.carregar_superlogica_salva())

    def test_resetar_ciclo_preserva_matriculas_arquiva_antigos_e_mantem_mes_alvo(self):
        from datetime import date
        from sinai.arquivo import salvar_txt_em_dia

        web.gravar_matriculas_importadas({
            '400159783': {'10': 'Condo Antigo'},
            '400159784': {'20': 'Condo Novo'},
        })
        with closing(web.conectar()) as banco, banco:
            banco.execute(
                "INSERT INTO ultima_captura (matricula, estado, mensagem, instante) VALUES ('400159783', 'salvo', 'PDF salvo.', '2026-12-10T10:00:00+00:00')"
            )
            banco.execute(
                "INSERT INTO ultima_captura (matricula, estado, mensagem, instante) VALUES ('400159784', 'salvo', 'PDF salvo.', '2026-12-10T10:00:00+00:00')"
            )

        with pymupdf.open() as doc:
            doc.new_page().insert_text((72, 72), 'Águas do Rio\nMatrícula: 400159783\nReferência: 11/2026\nVencimento: 15/12/2026')
            pdf_nov = doc.tobytes()
        with pymupdf.open() as doc:
            doc.new_page().insert_text((72, 72), 'Águas do Rio\nMatrícula: 400159784\nReferência: 01/2027\nVencimento: 10/02/2027')
            pdf_jan = doc.tobytes()

        o_nov = self.dados_dir / 'nov.pdf'
        o_jan = self.dados_dir / 'jan.pdf'
        o_nov.write_bytes(pdf_nov)
        o_jan.write_bytes(pdf_jan)
        arq_nov = salvar_pdf(o_nov, web.PASTA_FATURAS, 'Condo Antigo', '400159783')
        arq_jan = salvar_pdf(o_jan, web.PASTA_FATURAS, 'Condo Novo', '400159784')
        arq_txt = salvar_txt_em_dia(web.PASTA_FATURAS, 'Condo Antigo', '400159783', hoje=date(2026, 12, 10))

        # Bloqueia reset enquanto busca estiver ativa
        web.busca_atual = {'id': 'ativa', 'ativo': True, 'itens': []}
        bloqueado = self.client.post('/api/ciclo/resetar', json={'mes': '2027-01'})
        self.assertEqual(bloqueado.status_code, 409)
        web.busca_atual = None

        resp = self.client.post('/api/ciclo/resetar', json={'mes': '2027-01'})
        self.assertEqual(resp.status_code, 200)
        dados = resp.json()
        self.assertEqual(dados['mes'], '2027-01')
        self.assertEqual(dados['arquivados'], 2)
        self.assertEqual(dados['mantidos'], 1)
        self.assertEqual(dados['erros'], [])

        self.assertFalse(arq_nov.exists())
        self.assertFalse(arq_txt.exists())
        self.assertTrue((web.PASTA_FATURAS / 'Condo Antigo' / 'Historico' / '2026-11' / arq_nov.name).is_file())
        self.assertTrue((web.PASTA_FATURAS / 'Condo Antigo' / 'Historico' / '2026-12' / arq_txt.name).is_file())
        self.assertTrue(arq_jan.is_file())

        lista = {m['matricula']: m for m in self.client.get('/api/matriculas').json()}
        self.assertEqual(set(lista.keys()), {'400159783', '400159784'})
        self.assertIsNone(lista['400159783']['estado'])
        self.assertEqual(lista['400159784']['estado'], 'salvo')
        self.assertEqual(lista['400159784']['competencia'], '2027-01')

    def test_busca_suporta_acima_de_cinquenta_e_permite_cancelar(self):
        with closing(web.conectar()) as banco, banco:
            for i in range(60):
                mat = f'400100{i:03d}'
                banco.execute('INSERT INTO matriculas VALUES (?, ?)', (mat, f'Condo {i:03d}'))

        mats = [f'400100{i:03d}' for i in range(60)]
        with patch.object(web, 'disponivel', return_value=True), patch.object(web, 'executar_busca'):
            resp = self.client.post('/api/buscas', json={'matriculas': mats})
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(len(web.busca_atual['itens']), 60)

        # Sem busca ativa -> cancelar retorna 409
        web.busca_atual = None
        self.assertEqual(self.client.post('/api/buscas/cancelar').status_code, 409)

        # Cancelamento durante execução interrompe antes da segunda matrícula
        trabalho = {
            'id': 'busca-cancel',
            'ativo': True,
            'cancelado': False,
            'itens': [
                {'matricula': '400100000', 'condominio': 'Condo 000', 'estado': 'aguardando', 'mensagem': 'Na fila.'},
                {'matricula': '400100001', 'condominio': 'Condo 001', 'estado': 'aguardando', 'mensagem': 'Na fila.'},
            ],
        }
        web.busca_atual = trabalho
        chamadas = []

        def fake_capturar(matricula, *_args, **_kwargs):
            chamadas.append(matricula)
            res_cancel = self.client.post('/api/buscas/cancelar')
            self.assertEqual(res_cancel.status_code, 200)
            raise web.SemFaturas('Faturas em dia.')

        with patch.object(web, 'capturar_fatura', side_effect=fake_capturar):
            web.executar_busca(trabalho)

        self.assertEqual(chamadas, ['400100000'])
        self.assertFalse(trabalho['ativo'])
        self.assertEqual(trabalho['itens'][0]['estado'], 'em_dia')
        self.assertEqual(trabalho['itens'][1]['estado'], 'pendente')
        self.assertEqual(trabalho['itens'][1]['mensagem'], 'Cancelado pelo usuário.')

    def test_configuracao_ia_persistencia_dpapi_e_remocao(self):
        from sinai.ia_fallback import MODELO_GEMINI
        from sinai.seguranca import dpapi_disponivel

        inicial = self.client.get('/api/configuracao/ia')
        self.assertEqual(inicial.status_code, 200)
        self.assertEqual(
            inicial.json(),
            {'configurado': False, 'modelo': MODELO_GEMINI, 'persistido': False},
        )

        curta = self.client.put('/api/configuracao/ia', json={'api_key': '123'})
        self.assertEqual(curta.status_code, 422)

        with patch.object(web, 'validar_chave_gemini', side_effect=ValueError('Chave inválida.')):
            recusada = self.client.put('/api/configuracao/ia', json={'api_key': 'AIzaInvalida123456'})
        self.assertEqual(recusada.status_code, 422)

        with patch.object(web, 'validar_chave_gemini', return_value=True) as mock_val:
            salva = self.client.put('/api/configuracao/ia', json={'api_key': 'AIzaTesteValida123456'})
        mock_val.assert_called_once_with('AIzaTesteValida123456')
        self.assertEqual(salva.status_code, 200)
        dados = salva.json()
        self.assertTrue(dados['configurado'])
        self.assertEqual(dados['modelo'], MODELO_GEMINI)
        if dpapi_disponivel():
            self.assertTrue(dados['persistido'])
            self.assertEqual(web.carregar_chave_gemini(), 'AIzaTesteValida123456')

        removida = self.client.delete('/api/configuracao/ia')
        self.assertEqual(removida.status_code, 200)
        self.assertEqual(
            removida.json(),
            {'configurado': False, 'modelo': MODELO_GEMINI, 'persistido': False},
        )
        self.assertIsNone(web.gemini_chave_atual)
        self.assertIsNone(web.carregar_chave_gemini())

    def test_faturas_vencidas_persistidas_no_banco_e_expostas_na_api(self):
        with closing(web.conectar()) as banco, banco:
            banco.execute("INSERT INTO matriculas VALUES ('400424312', 'Condo Alvaro Teste')")

        with pymupdf.open() as doc:
            doc.new_page().insert_text(
                (72, 72),
                'Águas do Rio\nMatrícula: 400424312\nReferência: 12/2026\nVencimento: 20/01/2027',
            )
            pdf_atual = doc.tobytes()

        trabalho = {
            'id': 'busca-vencida',
            'ativo': True,
            'cancelado': False,
            'itens': [{
                'matricula': '400424312',
                'condominio': 'Condo Alvaro Teste',
                'estado': 'aguardando',
                'mensagem': 'Na fila.',
            }],
        }
        web.busca_atual = trabalho

        def fake_capturar(matricula: str, condominio: str, destino: Path, **_kwargs):
            origem = self.dados_dir / 'atual.pdf'
            origem.write_bytes(pdf_atual)
            salvo = salvar_pdf(origem, destino, condominio, matricula)
            web.sessao_portal._ultimos_resumos[matricula] = {
                'cartoes': [
                    {'referencia': '2026-11', 'vencimento': '2026-11-25', 'valor': 'R$ 500,00', 'atrasada': True},
                    {'referencia': '2026-12', 'vencimento': '2027-01-20', 'valor': 'R$ 520,00', 'atrasada': False},
                ],
                'vencidas': [
                    {'referencia': '2026-11', 'vencimento': '2026-11-25', 'valor': 'R$ 500,00', 'atrasada': True},
                ],
            }
            return [salvo]

        with patch.object(web, 'capturar_fatura', side_effect=fake_capturar):
            web.executar_busca(trabalho)

        atual = self.client.get('/api/buscas/atual').json()
        item = atual['itens'][0]
        self.assertEqual(item['estado'], 'salvo')
        self.assertIn('1 fatura vencida', item['mensagem'])
        self.assertIn('25/11/2026', item['mensagem'])
        self.assertEqual(len(item['faturas_vencidas']), 1)
        self.assertEqual(item['faturas_vencidas'][0]['valor'], 'R$ 500,00')

        mats = {m['matricula']: m for m in self.client.get('/api/matriculas').json()}
        self.assertEqual(mats['400424312']['estado'], 'salvo')
        self.assertEqual(len(mats['400424312']['faturas_vencidas']), 1)
        self.assertEqual(mats['400424312']['faturas_vencidas'][0]['vencimento'], '2026-11-25')

    def test_sincronizacao_automatica_ao_abrir_e_atualizacao_nome_condominio(self):
        # 1) Sem Superlógica conectado -> não dispara
        sem_sl = self.client.post('/api/matriculas/sincronizar-auto')
        self.assertEqual(sem_sl.status_code, 200)
        self.assertEqual(sem_sl.json(), {'iniciada': False, 'ativo': False, 'motivo': 'desconectado'})

        # Pré-cadastra matrícula existente com nome antigo para validar atualização automática de nome
        web.gravar_matriculas_importadas({'400111222': {'10': 'Condo Nome Antigo'}})

        fake = MagicMock()
        fake.condominios.return_value = [
            {'id': '10', 'nome': 'Condo Nome Atualizado', 'cnpj': '12.345.678/0001-90', 'matriculas': ['400111222']},
            {'id': '20', 'nome': 'Condo Novo Auto', 'cnpj': '98.765.432/0001-11', 'matriculas': []},
        ]

        def fake_despesas(condominio, _inicio, _fim, pagina):
            if condominio == 20:
                return {
                    'despesas': [{'id': 'd20', 'matriculas': ['400333444']}],
                    'tem_proxima': False,
                    'pagina': pagina,
                    'despesas_agua_sem_matricula': 0,
                    'campos_agua_sem_matricula': [],
                }
            return {
                'despesas': [],
                'tem_proxima': False,
                'pagina': pagina,
                'despesas_agua_sem_matricula': 0,
                'campos_agua_sem_matricula': [],
            }

        fake.despesas.side_effect = fake_despesas
        web.superlogica_atual = fake

        # 2) Primeira abertura dispara sincronização automática para todos os condomínios
        iniciada = self.client.post('/api/matriculas/sincronizar-auto')
        self.assertEqual(iniciada.status_code, 200)
        self.assertEqual(iniciada.json(), {'iniciada': True, 'ativo': True, 'total': 2})

        estado = self.client.get('/api/matriculas/sincronizacao').json()
        self.assertFalse(estado['ativo'])
        self.assertTrue(estado['automatica'])
        self.assertEqual(estado['resultado']['inseridas'], 1)
        self.assertEqual(estado['resultado']['existentes'], 1)
        self.assertEqual(
            estado['resultado']['detalhes_inseridas'],
            [{'matricula': '400333444', 'condominio': 'Condo Novo Auto', 'id_condominio': '20'}],
        )

        # Verifica atualização do nome e exposição de id_condominio e cnpj
        mats = {m['matricula']: m for m in self.client.get('/api/matriculas').json()}
        self.assertEqual(mats['400111222']['condominio'], 'Condo Nome Atualizado')
        self.assertEqual(mats['400111222']['id_condominio'], '10')
        self.assertEqual(mats['400111222']['cnpj'], '12.345.678/0001-90')
        self.assertEqual(mats['400333444']['condominio'], 'Condo Novo Auto')
        self.assertEqual(mats['400333444']['id_condominio'], '20')
        self.assertEqual(mats['400333444']['cnpj'], '98.765.432/0001-11')

        # 3) Segunda chamada na mesma sessão não duplica
        repetida = self.client.post('/api/matriculas/sincronizar-auto')
        self.assertEqual(repetida.status_code, 200)
        self.assertEqual(repetida.json(), {'iniciada': False, 'ativo': False, 'motivo': 'ja_executada'})

    def test_cadastro_manual_vinculado_upload_pdf_e_cancelar_sync(self):
        # 1) Cadastro manual vinculado a id_condominio do Superlógica
        criado = self.client.post('/api/matriculas', json={
            'condominio': 'Condo Almir Vinculado',
            'matricula': '400415063',
            'id_condominio': '88',
        })
        self.assertEqual(criado.status_code, 201)
        self.assertEqual(criado.json()['id_condominio'], '88')
        mats = {m['matricula']: m for m in self.client.get('/api/matriculas').json()}
        self.assertEqual(mats['400415063']['origem'], 'superlogica')
        self.assertEqual(mats['400415063']['id_condominio'], '88')

        # 2) Upload manual de PDF: rejeita PDF de outra matrícula (422) e arquiva PDF válido (200)
        with pymupdf.open() as doc:
            doc.new_page().insert_text(
                (72, 72),
                'Águas do Rio\nMatrícula: 999888777\nReferência: 12/2026\nVencimento: 20/01/2027',
            )
            pdf_outro = doc.tobytes()
        with pymupdf.open() as doc:
            doc.new_page().insert_text(
                (72, 72),
                'Águas do Rio\nMatrícula: 400415063\nReferência: 12/2026\nVencimento: 20/01/2027',
            )
            pdf_valido = doc.tobytes()

        rejeitado = self.client.request(
            'POST',
            '/api/matriculas/400415063/pdf',
            raw_body=pdf_outro,
            headers={'content-type': 'application/pdf'},
        )
        self.assertEqual(rejeitado.status_code, 422)

        arquivado = self.client.request(
            'POST',
            '/api/matriculas/400415063/pdf',
            raw_body=pdf_valido,
            headers={'content-type': 'application/pdf'},
        )
        self.assertEqual(arquivado.status_code, 200)
        dados_arq = arquivado.json()
        self.assertEqual(dados_arq['competencia'], '2026-12')
        self.assertEqual(dados_arq['vencimento'], '2027-01-20')
        self.assertTrue((web.PASTA_FATURAS.resolve() / dados_arq['arquivo']).is_file())

        mats_pos = {m['matricula']: m for m in self.client.get('/api/matriculas').json()}
        self.assertEqual(mats_pos['400415063']['estado'], 'salvo')
        self.assertEqual(mats_pos['400415063']['competencia'], '2026-12')

        # 3) Cancelamento de sincronização
        web.sincronizacao_atual = None
        self.assertEqual(self.client.post('/api/matriculas/sincronizar/cancelar').status_code, 409)

        from datetime import date
        trabalho = {
            'ativo': True,
            'cancelado': False,
            'pagina': None,
            'indice': 1,
            'total': 2,
            'condominio': 'Condo 1',
        }
        web.sincronizacao_atual = trabalho
        chamadas_sync = []

        class FakeSlCancel:
            def despesas(self, condominio, _inicio, _fim, pagina):
                chamadas_sync.append(condominio)
                res_c = self.client.post('/api/matriculas/sincronizar/cancelar')
                assert res_c.status_code == 200
                return {'despesas': [], 'tem_proxima': False, 'pagina': pagina}

        fake_cancel = FakeSlCancel()
        fake_cancel.client = self.client
        web.executar_sincronizacao(
            trabalho,
            fake_cancel,
            [{'id': '1', 'nome': 'Condo 1', 'matriculas': []}, {'id': '2', 'nome': 'Condo 2', 'matriculas': []}],
            web.PeriodoSincronizacao(condominio=0, inicio=date(2026, 11, 1), fim=date(2026, 12, 31)),
        )
        self.assertEqual(chamadas_sync, [1])
        self.assertFalse(trabalho['ativo'])
        self.assertTrue(trabalho['cancelada'])

    def test_listar_e_abrir_faturas_salvas_por_condominio_e_historico(self):
        pasta_flor = web.PASTA_FATURAS / 'CONDOMÍNIO DO EDIFÍCIO FLORÂNIA 28'
        pasta_hist = pasta_flor / 'Historico' / '2026-11'
        pasta_mat = web.PASTA_FATURAS / 'CONDOMÍNIO MATURACÁ V'
        pasta_hist.mkdir(parents=True, exist_ok=True)
        pasta_mat.mkdir(parents=True, exist_ok=True)

        pdf_atual = pasta_flor / 'CONDOMÍNIO DO EDIFÍCIO FLORÂNIA 28 - REF 12-2026 - VENC 25-01-2027 - 400157020.pdf'
        pdf_atual.write_bytes(b'%PDF-1.4 atual')
        pdf_hist = pasta_hist / 'CONDOMÍNIO DO EDIFÍCIO FLORÂNIA 28 - REF 11-2026 - VENC 25-11-2026 - 400157020.pdf'
        pdf_hist.write_bytes(b'%PDF-1.4 historico')
        txt_mat = pasta_mat / 'CONDOMÍNIO MATURACÁ V - 12-2026 - 400276345 - EM DIA.txt'
        txt_mat.write_text('Em dia', encoding='utf-8')

        # Busca sem acento pelo nome do condomínio retorna atual + histórico
        res = self.client.get('/api/faturas?q=florania')
        self.assertEqual(res.status_code, 200)
        dados = res.json()
        self.assertEqual(dados['total'], 2)
        self.assertEqual(dados['itens'][0]['matricula'], '400157020')
        self.assertEqual(dados['itens'][0]['vencimento'], '2027-01-25')
        self.assertFalse(dados['itens'][0]['historico'])
        self.assertTrue(dados['itens'][1]['historico'])

        # Sem histórico retorna apenas o arquivo atual
        res_sem_hist = self.client.get('/api/faturas?q=florania&incluir_historico=false')
        self.assertEqual(res_sem_hist.json()['total'], 1)

        # Filtro por matrícula + tipo=txt
        res_txt = self.client.get('/api/faturas?q=400276345&tipo=txt')
        self.assertEqual(res_txt.json()['total'], 1)
        self.assertEqual(res_txt.json()['itens'][0]['tipo'], 'txt')

        # Abrir inline e baixar
        rel = dados['itens'][0]['caminho_rel']
        res_arq = self.client.get(f'/api/faturas/arquivo?caminho={rel}')
        self.assertEqual(res_arq.status_code, 200)
        self.assertEqual(res_arq.body, b'%PDF-1.4 atual')

        # Path traversal bloqueado (404)
        res_trav = self.client.get('/api/faturas/arquivo?caminho=../../sinai.sqlite3')
        self.assertEqual(res_trav.status_code, 404)

    def test_mensagem_sem_faturas_e_busca_avisam_outras_faturas_em_aberto(self):
        from sinai.sessao_portal import mensagem_sem_faturas

        abertas = [{
            'referencia': '2026-12',
            'vencimento': '2026-12-31',
            'valor': 'R$ 7.052,19',
            'atrasada': False,
        }]
        msg = mensagem_sem_faturas(
            {'ultima_ref_paga': '2026-12', 'proxima_ref': '2027-01', 'proximo_venc': '2027-01'},
            ('2026-12', '2027-01'),
            faturas_abertas=abertas,
        )
        self.assertIn('Sem fatura em aberto para 01/2027', msg)
        self.assertIn('Atenção: também há 1 fatura em aberto no portal', msg)
        self.assertIn('12/2026', msg)
        self.assertIn('31/12/2026', msg)
        self.assertIn('R$ 7.052,19', msg)

        # Também avisa quando 1 PDF é salvo e resta outra fatura a vencer em aberto no portal
        trabalho = {
            'id': 'busca-extra-aberta',
            'ativo': True,
            'itens': [{
                'matricula': '401888671',
                'condominio': 'CONDOMÍNIO EDIFÍCIO D. MOURJON',
                'estado': 'aguardando',
                'mensagem': 'Na fila.',
            }],
        }
        web.busca_atual = trabalho

        def fake_capturar(matricula, condominio, destino, alvo=None):
            pasta = destino / condominio
            pasta.mkdir(parents=True, exist_ok=True)
            arq = pasta / 'CONDOMÍNIO EDIFÍCIO D. MOURJON - REF 01-2027 - VENC 20-01-2027 - 401888671.pdf'
            arq.write_bytes(b'%PDF-1.4 teste')
            web.sessao_portal._ultimos_resumos[matricula] = {
                'cartoes': [
                    {'referencia': '2027-01', 'vencimento': '2027-01-20', 'valor': 'R$ 500,00', 'atrasada': False},
                    *abertas,
                ],
                'vencidas': [],
            }
            return [arq]

        with patch.object(web, 'capturar_fatura', side_effect=fake_capturar):
            web.executar_busca(trabalho)

        item = self.client.get('/api/buscas/atual').json()['itens'][0]
        self.assertEqual(item['estado'], 'salvo')
        self.assertIn('Atenção: também há 1 fatura em aberto no portal', item['mensagem'])
        self.assertIn('R$ 7.052,19', item['mensagem'])
        self.assertNotIn('R$ 500,00', item['mensagem'])

    def test_sessao_portal_estado_nao_bloqueia_durante_captura_ativa(self):
        import threading
        import time
        from sinai.sessao_portal import SessaoPortal

        sessao = SessaoPortal()
        liberado = threading.Event()
        iniciado = threading.Event()
        sessao._context = object()
        sessao._ultimo_estado = {
            'disponivel': True,
            'sessao_aberta': True,
            'autenticado': True,
            'url_portal': True,
        }

        def tarefa_lenta():
            iniciado.set()
            liberado.wait(5)
            return 'ok'

        t = threading.Thread(target=lambda: sessao._executar(tarefa_lenta), daemon=True)
        t.start()
        self.assertTrue(iniciado.wait(2))
        try:
            t0 = time.monotonic()
            est = sessao.estado()
            duracao = time.monotonic() - t0
            self.assertLess(duracao, 0.3)
            self.assertTrue(est['sessao_aberta'])
            self.assertTrue(est['autenticado'])
        finally:
            liberado.set()
            t.join(timeout=2)
            sessao._context = None


if __name__ == '__main__':
    unittest.main()
