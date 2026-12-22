import atexit
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pymupdf

_TEMP_INICIAL = tempfile.TemporaryDirectory()
atexit.register(_TEMP_INICIAL.cleanup)
os.environ.setdefault('SINAI_DADOS', _TEMP_INICIAL.name)

import sinai.operacao as op  # noqa: E402
import sinai.web as web  # noqa: E402
from sinai.sessao_portal import CapturaPendente, SemFaturas  # noqa: E402
from sinai.superlogica import despesa  # noqa: E402
from tests.test_web_api import AsgiTestClient  # noqa: E402


def _criar_pdf(matricula: str, referencia: str, vencimento: str = '20/12/2026', concessionaria: str = 'Águas do Rio') -> bytes:
    with pymupdf.open() as doc:
        p = doc.new_page()
        p.insert_text(
            (72, 72),
            f'{concessionaria}\nMatrícula: {matricula}\nReferência: {referencia}\nVencimento: {vencimento}',
        )
        return doc.tobytes()


class FakeSessaoResumo:
    def __init__(self):
        self.resumos: dict[str, dict] = {}

    def limpar_resumo(self, matricula: str) -> None:
        self.resumos.pop(matricula, None)

    def ultimo_resumo(self, matricula: str) -> dict | None:
        return self.resumos.get(matricula)


class OperacaoAutomaticaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dados_dir = Path(self.tmp.name)
        self.patchers = [
            patch.object(web, 'DADOS', self.dados_dir),
            patch.object(web, 'PASTA_FATURAS', self.dados_dir / 'faturas'),
            patch.object(web, 'superlogica_atual', None),
            patch.object(web, 'busca_atual', None),
        ]
        for p in self.patchers:
            p.start()
            self.addCleanup(p.stop)
        op.controlador_operacao.liberar()
        with closing(web.conectar()):
            pass
        self.client = AsgiTestClient(web.app)

    def test_conciliacao_agrupada_separa_paga_de_anexada_e_trata_anexo_desconhecido(self):
        # Duas matrículas no mesmo condomínio (10) -> apenas 1 chamada paginada de despesas!
        web.gravar_matriculas_importadas({
            '400100001': {'10': 'Condo Grupo'},
            '400100002': {'10': 'Condo Grupo'},
            '400200003': {'20': 'Condo Desconhecido'},
        })

        chamadas_condominio: list[int] = []

        class FakeSuperlogica:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                chamadas_condominio.append(condominio)
                if condominio == 10:
                    return {
                        'despesas': [
                            despesa({
                                'id_despesa_des': '101',
                                'st_nome_for': 'Águas do Rio',
                                'st_descricao_des': 'Água Mat. 400100001',
                                'dt_competencia_des': '11/01/2026',
                                'dt_vencimento_des': '11/20/2026',
                                'dt_liquidacao_des': '11/18/2026',
                                'fl_anexo_des': 'S',
                                'vl_valor_pdes': '1200.00',
                            }),
                            despesa({
                                'id_despesa_des': '102',
                                'st_nome_for': 'Águas do Rio',
                                'st_descricao_des': 'Água Mat. 400100001',
                                'dt_competencia_des': '12/01/2026',
                                'dt_vencimento_des': '12/20/2026',
                                'fl_anexo_des': 'S',
                                'vl_valor_pdes': '1250.00',
                            }),
                            despesa({
                                'id_despesa_des': '103',
                                'st_nome_for': 'Águas do Rio',
                                'st_descricao_des': 'Água Mat. 400100002',
                                'dt_competencia_des': '11/01/2026',
                                'dt_vencimento_des': '11/25/2026',
                                'dt_liquidacao_des': '11/24/2026',
                                'fl_anexo_des': 'S',
                                'vl_valor_pdes': '800.00',
                            }),
                            despesa({
                                'id_despesa_des': '104',
                                'st_nome_for': 'Águas do Rio',
                                'st_descricao_des': 'Água Mat. 400100002',
                                'dt_competencia_des': '12/01/2026',
                                'dt_vencimento_des': '12/25/2026',
                                'fl_anexo_des': 'N',
                                'vl_valor_pdes': '850.00',
                            }),
                        ],
                        'tem_proxima': False,
                        'pagina': pagina,
                    }
                # Condomínio 20: sem flag de anexo (tem_anexo=None) -> nunca assumir sem_anexo ou pago
                return {
                    'despesas': [
                        despesa({
                            'id_despesa_des': '201',
                            'st_nome_for': 'Águas do Rio',
                            'st_descricao_des': 'Água Mat. 400200003',
                            'dt_competencia_des': '12/01/2026',
                            'dt_vencimento_des': '12/22/2026',
                            'vl_valor_pdes': '500.00',
                        }),
                    ],
                    'tem_proxima': False,
                    'pagina': pagina,
                }

        web.superlogica_atual = FakeSuperlogica()
        rodada = op.criar_planejamento(
            web.conectar,
            superlogica_cliente=web.superlogica_atual,
            destino_faturas=web.PASTA_FATURAS,
            mes_referencia='2026-12',
            hoje=date(2026, 12, 18),
        )

        # Condomínio 10 consultado apenas UMA vez mesmo tendo 2 matrículas!
        self.assertEqual(chamadas_condominio.count(10), 1)
        self.assertEqual(chamadas_condominio.count(20), 1)

        por_mat = {t['matricula']: t for t in rodada['tarefas']}
        # Mat 1: última paga 11/2026, última anexada 12/2026 -> status anexado
        self.assertEqual(por_mat['400100001']['ultima_ref_paga'], '2026-11')
        self.assertEqual(por_mat['400100001']['ultima_ref_anexada'], '2026-12')
        self.assertEqual(por_mat['400100001']['status'], 'anexado')
        # Mat 2: última paga 11/2026, 12/2026 sem anexo -> aguardando_anexo
        self.assertEqual(por_mat['400100002']['anexo_status'], 'sem_anexo')
        self.assertEqual(por_mat['400100002']['status'], 'aguardando_anexo')
        # Mat 3: anexo desconhecido -> aguardando_anexo com anexo_status='desconhecido'
        self.assertEqual(por_mat['400200003']['anexo_status'], 'desconhecido')
        self.assertEqual(por_mat['400200003']['status'], 'aguardando_anexo')

    def test_fila_persistente_pausa_retomada_sem_duplicidade_e_validacoes(self):
        web.gravar_matriculas_importadas({
            '400100001': {'1': 'Condo A Valido'},
            '400100002': {'2': 'Condo B Em Dia'},
            '400100003': {'3': 'Condo C Nao Localizado'},
            '400100004': {'4': 'Condo D Pdf Errado'},
        })
        rodada = op.criar_planejamento(
            web.conectar,
            superlogica_cliente=None,
            destino_faturas=web.PASTA_FATURAS,
            mes_referencia='2026-12',
            modo='piloto',
            limite_lote=2,
            hoje=date(2026, 12, 18),
        )
        # Modo piloto respeita teto de até 3 matrículas!
        self.assertEqual(rodada['total_tarefas'], 3)

        # Cria rodada completa para testar retomada sem duplicidade e todos os desfechos
        rodada_all = op.criar_planejamento(
            web.conectar,
            superlogica_cliente=None,
            destino_faturas=web.PASTA_FATURAS,
            mes_referencia='2026-12',
            modo='planejamento',
            limite_lote=2,
            hoje=date(2026, 12, 18),
        )
        self.assertEqual(rodada_all['total_tarefas'], 4)

        sessao_fake = FakeSessaoResumo()
        chamadas: list[str] = []

        def fake_capturar(matricula, condominio, destino, alvo=None):
            chamadas.append(matricula)
            pasta = destino / condominio
            pasta.mkdir(parents=True, exist_ok=True)
            if matricula == '400100001':
                arq = pasta / f'{condominio} - REF 12-2026 - VENC 20-12-2026 - {matricula}.pdf'
                arq.write_bytes(_criar_pdf(matricula, '12/2026', '20/12/2026'))
                # Solicita pausa logo após a 1ª matrícula para testar retomada sem duplicidade!
                op.controlador_operacao.solicitar_pausa()
                return [arq]
            if matricula == '400100002':
                raise SemFaturas('Faturas em dia: Você não possui faturas em aberto.')
            if matricula == '400100003':
                raise CapturaPendente('O número cadastrado não foi encontrado nesta sessão da Agência Virtual.')
            # Mat 4: PDF com matrícula ERRADA -> deve ir para divergencia!
            arq_errado = pasta / f'{condominio} - REF 12-2026 - VENC 20-12-2026 - {matricula}.pdf'
            arq_errado.write_bytes(_criar_pdf('999888777', '12/2026', '20/12/2026'))
            return [arq_errado]

        # Execução 1: processa 1ª e pausa
        op.controlador_operacao.reservar(rodada_all['id'])
        res_pausa = op.controlador_operacao.executar_rodada(
            rodada_all['id'],
            conectar_fn=web.conectar,
            capturar_fn=fake_capturar,
            sessao_portal_obj=sessao_fake,
            destino_faturas=web.PASTA_FATURAS,
            pasta_relatorios=self.dados_dir / 'relatorios',
            dormir_fn=lambda _: None,
        )
        self.assertEqual(res_pausa['status'], 'pausada')
        self.assertEqual(chamadas, ['400100001'])

        # Execução 2 (retomada): NÃO repete 400100001 e conclui as demais!
        op.controlador_operacao.reservar(rodada_all['id'])
        res_final = op.controlador_operacao.executar_rodada(
            rodada_all['id'],
            conectar_fn=web.conectar,
            capturar_fn=fake_capturar,
            sessao_portal_obj=sessao_fake,
            destino_faturas=web.PASTA_FATURAS,
            pasta_relatorios=self.dados_dir / 'relatorios',
            dormir_fn=lambda _: None,
        )
        self.assertEqual(res_final['status'], 'concluida')
        self.assertEqual(chamadas, ['400100001', '400100002', '400100003', '400100004'])

        por_mat = {t['matricula']: t for t in res_final['tarefas']}
        self.assertEqual(por_mat['400100001']['status'], 'baixado_validado')
        self.assertEqual(por_mat['400100002']['status'], 'em_dia_confirmado')
        self.assertEqual(por_mat['400100003']['status'], 'nao_localizado')
        self.assertEqual(por_mat['400100004']['status'], 'divergencia')
        self.assertIn('Matrícula divergente', por_mat['400100004']['motivo'])

        # Relatórios HTML e CSV gerados e baixáveis via API sem credenciais
        resp_html = self.client.get(f"/api/operacao/rodadas/{rodada_all['id']}/relatorio/html")
        resp_csv = self.client.get(f"/api/operacao/rodadas/{rodada_all['id']}/relatorio/csv")
        self.assertEqual(resp_html.status_code, 200)
        self.assertEqual(resp_csv.status_code, 200)
        self.assertIn('Condo A Valido', resp_html.text)
        self.assertIn('baixado_validado', resp_csv.text)
        self.assertIn('nao_localizado', resp_csv.text)
        self.assertNotIn('app_token', resp_html.text)

    def test_pausa_em_sessao_expirada_e_falha_sistemica_com_retentativas(self):
        web.gravar_matriculas_importadas({
            '400300001': {'1': 'Condo Login'},
            '400300002': {'2': 'Condo Segundo'},
        })
        rodada_login = op.criar_planejamento(
            web.conectar,
            superlogica_cliente=None,
            destino_faturas=web.PASTA_FATURAS,
            mes_referencia='2026-12',
            hoje=date(2026, 12, 18),
        )
        sessao_fake = FakeSessaoResumo()

        def falhar_login(*_args, **_kwargs):
            raise CapturaPendente('Sessão da Águas do Rio precisa de login.')

        op.controlador_operacao.reservar(rodada_login['id'])
        res_login = op.controlador_operacao.executar_rodada(
            rodada_login['id'],
            conectar_fn=web.conectar,
            capturar_fn=falhar_login,
            sessao_portal_obj=sessao_fake,
            destino_faturas=web.PASTA_FATURAS,
            pasta_relatorios=self.dados_dir / 'relatorios',
            dormir_fn=lambda _: None,
        )
        self.assertEqual(res_login['status'], 'pausada')
        self.assertIn('Autenticação humana', res_login['motivo_pausa'])
        self.assertEqual(res_login['tarefas'][0]['status'], 'autenticacao_necessaria')
        # 2ª matrícula nem foi tentada porque pausou imediatamente
        self.assertEqual(res_login['tarefas'][1]['tentativas'], 0)

        # Agora testa falha temporária seguida de sucesso na 2ª tentativa (backoff)
        web.gravar_matriculas_importadas({'400400001': {'9': 'Condo Backoff'}})
        rodada_retry = op.criar_planejamento(
            web.conectar,
            superlogica_cliente=None,
            destino_faturas=web.PASTA_FATURAS,
            mes_referencia='2026-12',
            matriculas_filtro=['400400001'],
            hoje=date(2026, 12, 18),
        )
        esperas: list[float] = []
        tent = {'n': 0}

        def falhar_uma_vez(matricula, condominio, destino, alvo=None):
            tent['n'] += 1
            if tent['n'] == 1:
                raise CapturaPendente('Timeout temporário do portal.')
            pasta = destino / condominio
            pasta.mkdir(parents=True, exist_ok=True)
            arq = pasta / f'{condominio} - REF 12-2026 - VENC 20-12-2026 - {matricula}.pdf'
            arq.write_bytes(_criar_pdf(matricula, '12/2026', '20/12/2026'))
            return [arq]

        op.controlador_operacao.reservar(rodada_retry['id'])
        res_retry = op.controlador_operacao.executar_rodada(
            rodada_retry['id'],
            conectar_fn=web.conectar,
            capturar_fn=falhar_uma_vez,
            sessao_portal_obj=sessao_fake,
            destino_faturas=web.PASTA_FATURAS,
            pasta_relatorios=self.dados_dir / 'relatorios',
            dormir_fn=esperas.append,
        )
        self.assertEqual(res_retry['status'], 'concluida')
        self.assertEqual(res_retry['tarefas'][0]['status'], 'baixado_validado')
        self.assertEqual(res_retry['tarefas'][0]['tentativas'], 2)
        self.assertEqual(len(esperas), 1)

    def test_permissoes_concorrencia_e_backup_portavel_sem_credenciais(self):
        # Página /operacao acessível com CSP
        resp_pg = self.client.get('/operacao')
        self.assertEqual(resp_pg.status_code, 200)
        self.assertIn('Operação Automática', resp_pg.text)

        # Modo automático completo bloqueado (403) enquanto piloto_aprovado=False
        with patch.object(web, 'disponivel', return_value=True):
            resp_auto = self.client.post('/api/operacao/iniciar', json={'modo': 'automatico'})
        self.assertEqual(resp_auto.status_code, 403)

        # Agendamento não ativa sem piloto_aprovado=True
        resp_cfg = self.client.put('/api/operacao/config', json={'agendamento_ativo': True, 'piloto_aprovado': False})
        self.assertEqual(resp_cfg.status_code, 200)
        self.assertFalse(resp_cfg.json()['agendamento_ativo'])

        # Bloqueio de concorrência com busca manual ativa
        web.busca_atual = {'id': 'abc', 'ativo': True, 'itens': []}
        with patch.object(web, 'disponivel', return_value=True):
            resp_conc = self.client.post('/api/operacao/iniciar', json={'modo': 'piloto'})
        self.assertEqual(resp_conc.status_code, 409)
        web.busca_atual = None

        # Bloqueio inverso: busca manual recusada se operação automática ativa
        self.client.post('/api/matriculas', json={'condominio': 'Condo Trava', 'matricula': '400500001'})
        op.controlador_operacao.reservar('rodada-ativa')
        try:
            with patch.object(web, 'disponivel', return_value=True):
                resp_busca = self.client.post('/api/buscas', json={'matriculas': ['400500001']})
            self.assertEqual(resp_busca.status_code, 409)
        finally:
            op.controlador_operacao.liberar()

        # Backup portável remove tokens/chaves sensíveis da cópia
        with closing(web.conectar()) as banco, banco:
            banco.execute("INSERT INTO configuracoes VALUES ('superlogica_app_token_enc', 'dpapi:SEGREDO1')")
            banco.execute("INSERT INTO configuracoes VALUES ('superlogica_access_token_enc', 'dpapi:SEGREDO2')")
            banco.execute("INSERT INTO configuracoes VALUES ('gemini_api_key_enc', 'dpapi:SEGREDO3')")
        resp_bkp = self.client.post('/api/operacao/backup')
        self.assertEqual(resp_bkp.status_code, 200)
        caminho_bkp = Path(resp_bkp.json()['arquivo'])
        self.assertTrue(caminho_bkp.is_file())
        with closing(sqlite3.connect(caminho_bkp)) as bkp_db:
            chaves = {r[0] for r in bkp_db.execute('SELECT chave FROM configuracoes').fetchall()}
        self.assertNotIn('superlogica_app_token_enc', chaves)
        self.assertNotIn('superlogica_access_token_enc', chaves)
        self.assertNotIn('gemini_api_key_enc', chaves)


if __name__ == '__main__':
    unittest.main()
