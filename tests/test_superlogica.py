import unittest
from datetime import date
from unittest.mock import patch

from sinai.sincronizacao import coletar_matriculas, coletar_matriculas_lote, coletar_pendentes_sem_anexo
from sinai.superlogica import (
    FalhaSuperlogica,
    Superlogica,
    despesa,
    despesa_agua_ja_anexada,
    eh_contexto_agua,
    matriculas_agua,
    proxima_referencia_agua,
    tem_anexo_despesa,
)


class MatriculasAguaTests(unittest.TestCase):
    def test_formatos_texto_livre_e_fornecedores(self):
        casos = [
            (
                {'st_nome_for': 'Águas do Rio', 'st_complemento_des': 'Mat. 400159783'},
                {'400159783'},
            ),
            (
                {'fornecedor': 'AEGEA Saneamento', 'st_observacao_des': 'Matrícula nº 400.159.783-0'},
                {'400159783'},
            ),
            (
                {'st_descricao_des': 'Consumo mensal', 'st_historico_des': 'Hidrômetro: 401604004'},
                {'401604004'},
            ),
            (
                {'st_nome_fav': 'CEDAE', 'st_complemento_pdes': 'Cód. cliente: 55667788-2'},
                {'55667788'},
            ),
            (
                {'st_descricao_des': 'Matrícula de água nº 99887766'},
                {'99887766'},
            ),
        ]
        for payload, esperado in casos:
            with self.subTest(payload=payload):
                self.assertEqual(matriculas_agua(payload), esperado)

    def test_chaves_estruturadas_e_apropriacao_aninhada(self):
        dados = {
            'st_matriculaagua_des': 'Mat. 400.159.783-0',
            'apropriacao': [
                {
                    'st_descricao_cont': 'Água e Esgoto',
                    'st_complemento_apro': 'Instalação 123456789',
                    'consumo': {'medidor': '987654321-5'},
                },
                {
                    'st_descricao_cont': 'Energia elétrica',
                    'st_matricula_des': '111222333',
                },
            ],
        }
        self.assertEqual(
            matriculas_agua(dados),
            {'400159783', '123456789', '987654321'},
        )

    def test_casos_negativos_gas_energia_datas_e_valores(self):
        negativos = [
            {
                'st_nome_for': 'Naturgy Gás',
                'st_descricao_des': 'Fornecimento de gás - Mat. 400159783',
                'st_matricula_des': '400159783',
            },
            {
                'st_nome_for': 'Light Serviços de Eletricidade',
                'st_descricao_des': 'Energia elétrica - Instalação 401604004',
                'st_instalacao_des': '401604004',
            },
            {
                'st_nome_for': 'Águas do Rio',
                'st_descricao_des': 'Vencimento 10/12/2026 - Matrícula 10/12/2026',
                'st_observacao_des': 'Valor R$ 1.250,00 - Inscrição 1.250,00',
            },
        ]
        for payload in negativos:
            with self.subTest(payload=payload):
                self.assertEqual(matriculas_agua(payload), set())

    def test_eh_contexto_agua_respeita_exclusao_outro(self):
        self.assertTrue(eh_contexto_agua({'st_nome_for': 'Águas do Rio'}))
        self.assertTrue(eh_contexto_agua({'fornecedor': 'AEGEA'}))
        self.assertFalse(eh_contexto_agua({'st_nome_for': 'Enel Energia'}, contexto_agua=True))
        self.assertTrue(eh_contexto_agua({'st_descricao_des': 'Taxa extra'}, contexto_agua=True))

    def test_variacoes_reais_superlogica_matric_mt_mtr_barra_cnpj_e_numero_puro(self):
        casos = [
            ('Matric. 401297191', {'401297191'}),
            ('matric.:400415275-4', {'400415275'}),
            ('MT: 401328859-1', {'401328859'}),
            ('MT 401166524 - 9 CNPJ: 02301858000111', {'401166524'}),
            ('CPF-095.970.187-72 MT:400381709', {'400381709'}),
            ('Mat.: 401620056/ CNPJ: 00214621000178', {'401620056'}),
            ('Matrícula:400180708/ CNPJ:  01.401.615/0001-92', {'400180708'}),
            ('CPF 08262120779 / MTR 400121447-3 ', {'400121447'}),
            ('Matrícular: 400181237-1', {'400181237'}),
            ('400067273', {'400067273'}),
            ('401560271-3 / CNPJ: 07551889000144', {'401560271'}),
            # CPF (11 dígitos) e CNPJ (14 dígitos) puros NÃO devem virar matrícula
            ('08262120779', set()),
            ('00214621000178', set()),
        ]
        for complemento, esperado in casos:
            payload = {
                'apropriacao': [
                    {'st_descricao_cont': ' Agua-Esgoto', 'st_complemento_apro': complemento}
                ]
            }
            with self.subTest(complemento=complemento):
                self.assertEqual(matriculas_agua(payload), esperado)


class DespesaESuperlogicaTests(unittest.TestCase):
    def test_despesa_inclui_eh_agua_e_matriculas(self):
        item_agua = despesa({
            'id_despesa_des': '101',
            'st_nome_for': 'Águas do Rio',
            'st_descricao_des': 'Fatura mensal Mat. 400.159.783-0',
            'dt_vencimento_des': '12/15/2026',
            'vl_valor_des': '500.00',
        })
        self.assertTrue(item_agua['eh_agua'])
        self.assertEqual(item_agua['matriculas'], ['400159783'])
        self.assertEqual(item_agua['vencimento'], '2026-12-15')

        item_gas = despesa({
            'id_despesa_des': '102',
            'st_nome_for': 'Naturgy Gás',
            'st_descricao_des': 'Gás encanado Mat. 999888777',
            'dt_vencimento_des': '12/20/2026',
        })
        self.assertFalse(item_gas['eh_agua'])
        self.assertEqual(item_gas['matriculas'], [])

    def test_despesa_data_liquidacao_liquidada_e_referencias_texto(self):
        liquidada_data = despesa({
            'id_despesa_des': '201',
            'st_nome_for': 'Águas do Rio',
            'st_complemento_pdes': 'Fatura Ref. 10/2026 Mat. 400159783',
            'st_observacao_des': 'Competência DEZ/2026',
            'dt_liquidacao_pdes': '11/14/2026',
            'st_status_des': 'Aberta',
        })
        self.assertEqual(liquidada_data['data_liquidacao'], '2026-11-14')
        self.assertFalse(liquidada_data['liquidada'])  # status 'Aberta' exclui mesmo com data

        paga_data = despesa({
            'id_despesa_des': '202',
            'st_nome_for': 'Águas do Rio',
            'st_descricao_des': 'Consumo mensal',
            'st_historico_des': 'Ref. 10/2026',
            'st_referencia_des': '11/2026',
            'dt_liquidacao_des': '11/14/2026',
        })
        self.assertEqual(paga_data['data_liquidacao'], '2026-11-14')
        self.assertTrue(paga_data['liquidada'])
        self.assertEqual(paga_data['referencias_texto'], ['2026-10', '2026-11'])

        paga_status = despesa({
            'id_despesa_des': '203',
            'st_nome_for': 'Águas do Rio',
            'st_status_des': 'Pago',
        })
        self.assertIsNone(paga_status['data_liquidacao'])
        self.assertTrue(paga_status['liquidada'])

        cancelada = despesa({
            'id_despesa_des': '204',
            'st_nome_for': 'Águas do Rio',
            'dt_liquidacao_des': '11/10/2026',
            'st_status_des': 'Cancelada',
        })
        self.assertFalse(cancelada['liquidada'])

        pendente = despesa({
            'id_despesa_des': '205',
            'st_nome_for': 'Águas do Rio',
            'st_status_des': 'A pagar',
        })
        self.assertFalse(pendente['liquidada'])

    def test_superlogica_despesas_contabiliza_agua_sem_matricula(self):
        cliente = Superlogica('app', 'access')
        pagina_api = [
            {
                'id_despesa_des': '1',
                'st_nome_for': 'Águas do Rio',
                'st_descricao_des': 'Consumo sem código informado',
                'campo_extra_agua': 'X',
                'chave-invalida': 'ignorar',
            },
            {
                'id_despesa_des': '2',
                'st_nome_for': 'AEGEA',
                'st_descricao_des': 'Matrícula 400159783',
                'campo_com_matricula': 'Y',
            },
            {
                'id_despesa_des': '3',
                'st_nome_for': 'Light Energia',
                'st_descricao_des': 'Conta de luz',
                'campo_energia': 'Z',
            },
        ]
        with patch.object(cliente, '_get', return_value=pagina_api):
            res = cliente.despesas(10, date(2026, 11, 1), date(2026, 11, 30), 1)

        self.assertEqual(res['despesas_agua_sem_matricula'], 1)
        self.assertEqual(
            res['campos_agua_sem_matricula'],
            ['campo_extra_agua', 'id_despesa_des', 'st_descricao_des', 'st_nome_for'],
        )
        self.assertNotIn('campo_energia', res['campos_agua_sem_matricula'])
        self.assertNotIn('chave-invalida', res['campos_agua_sem_matricula'])


class ColetarMatriculasLoteTests(unittest.TestCase):
    def test_lote_multi_condominio_conflito_e_diagnostico_agua(self):
        class FakeCliente:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                if condominio == 1:
                    return {
                        'despesas': [
                            {'id': '10', 'matriculas': ['400159783']},
                            {'id': '11', 'matriculas': ['111222333']},
                        ],
                        'tem_proxima': False,
                        'pagina': pagina,
                        'despesas_agua_sem_matricula': 2,
                        'campos_agua_sem_matricula': ['st_descricao_des', 'st_observacao_des'],
                    }
                if condominio == 2:
                    if pagina == 1:
                        return {
                            'despesas': [{'id': '20', 'matriculas': ['400159783']}],
                            'tem_proxima': True,
                            'pagina': 1,
                            'despesas_agua_sem_matricula': 0,
                            'campos_agua_sem_matricula': [],
                        }
                    return {
                        'despesas': [{'id': '21', 'matriculas': ['555666777']}],
                        'tem_proxima': False,
                        'pagina': 2,
                        'despesas_agua_sem_matricula': 1,
                        'campos_agua_sem_matricula': ['st_historico_des'],
                    }
                raise FalhaSuperlogica(502, 'Erro temporário no condomínio 3')

        condominios = [
            {'id': '1', 'nome': 'Condo A', 'matriculas': []},
            {'id': '2', 'nome': 'Condo B', 'matriculas': ['888999000']},
            {'id': '3', 'nome': 'Condo C', 'matriculas': []},
        ]
        progresso_chamadas = []

        matriculas_api, falhas, diagnostico = coletar_matriculas_lote(
            FakeCliente(),
            condominios,
            date(2026, 11, 1),
            date(2026, 11, 30),
            lambda nome, indice, total, pagina: progresso_chamadas.append((nome, indice, total, pagina)),
        )

        self.assertEqual(
            progresso_chamadas,
            [
                ('Condo A', 1, 3, 1),
                ('Condo B', 2, 3, 1),
                ('Condo B', 2, 3, 2),
                ('Condo C', 3, 3, 1),
            ],
        )
        self.assertEqual(matriculas_api['400159783'], {'1': 'Condo A', '2': 'Condo B'})
        self.assertEqual(matriculas_api['111222333'], {'1': 'Condo A'})
        self.assertEqual(matriculas_api['555666777'], {'2': 'Condo B'})
        self.assertEqual(matriculas_api['888999000'], {'2': 'Condo B'})
        self.assertEqual(falhas, [{'condominio': 'Condo C', 'mensagem': 'Erro temporário no condomínio 3'}])
        self.assertEqual(
            diagnostico,
            [
                {
                    'condominio': 'Condo A',
                    'despesas': 2,
                    'campos': ['st_descricao_des', 'st_observacao_des'],
                },
                {
                    'condominio': 'Condo B',
                    'despesas': 1,
                    'campos': ['st_historico_des'],
                },
            ],
        )

    def test_coletar_matriculas_unitario_e_interrupcao(self):
        class FakeClienteOk:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                return {
                    'despesas': [{'id': '1', 'matriculas': ['400159783']}],
                    'tem_proxima': False,
                    'pagina': pagina,
                }

        paginas = []
        matriculas_api, falhas = coletar_matriculas(
            FakeClienteOk(),
            {'id': '10', 'nome': 'Condo Único', 'matriculas': []},
            date(2026, 11, 1),
            date(2026, 11, 30),
            paginas.append,
        )
        self.assertEqual(paginas, [1])
        self.assertEqual(matriculas_api, {'400159783': {'10': 'Condo Único'}})
        self.assertEqual(falhas, [])

        class FakeClienteInterrompe:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                raise FalhaSuperlogica(503, 'Limite excedido', interromper=True)

        with self.assertRaises(FalhaSuperlogica):
            coletar_matriculas_lote(
                FakeClienteInterrompe(),
                [{'id': '10', 'nome': 'Condo Único', 'matriculas': []}],
                date(2026, 11, 1),
                date(2026, 11, 30),
                lambda *_: None,
            )


class ProximaReferenciaAguaTests(unittest.TestCase):
    def test_pago_outubro_vencimento_novembro_aponta_novembro_dezembro(self):
        class FakeCliente:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                return {
                    'despesas': [
                        despesa({
                            'id_despesa_des': '1',
                            'st_nome_for': 'Águas do Rio',
                            'st_descricao_des': 'Consumo água Mat. 400159783',
                            'dt_competencia_des': '10/01/2026',
                            'dt_vencimento_des': '11/15/2026',
                            'dt_liquidacao_des': '11/14/2026',
                        }),
                        despesa({
                            'id_despesa_des': '2',
                            'st_nome_for': 'Águas do Rio',
                            'st_descricao_des': 'Consumo água Mat. 400159783',
                            'dt_competencia_des': '11/01/2026',
                            'dt_vencimento_des': '12/15/2026',
                            'st_status_des': 'Aberta',
                        }),
                    ],
                    'tem_proxima': False,
                    'pagina': pagina,
                }

        alvo = proxima_referencia_agua(FakeCliente(), 10, '400159783', hoje=date(2026, 12, 9))
        self.assertEqual(
            alvo,
            {
                'ultima_ref_paga': '2026-10',
                'ultimo_venc_pago': '2026-11',
                'proxima_ref': '2026-11',
                'proximo_venc': '2026-12',
            },
        )

    def test_virada_de_ano_dezembro_para_janeiro(self):
        class FakeCliente:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                return {
                    'despesas': [
                        despesa({
                            'id_despesa_des': '10',
                            'st_nome_for': 'Águas do Rio',
                            'st_descricao_des': 'Mat. 400159783',
                            'dt_competencia_des': '12/01/2026',
                            'dt_vencimento_des': '12/28/2026',
                            'dt_liquidacao_des': '12/28/2026',
                        }),
                    ],
                    'tem_proxima': False,
                    'pagina': pagina,
                }

        alvo = proxima_referencia_agua(FakeCliente(), 10, '400159783', hoje=date(2027, 1, 5))
        self.assertEqual(
            alvo,
            {
                'ultima_ref_paga': '2026-12',
                'ultimo_venc_pago': '2026-12',
                'proxima_ref': '2027-01',
                'proximo_venc': '2027-01',
            },
        )

    def test_multi_matricula_vs_unica_matricula_ignora_nao_pagas_e_falhas(self):
        itens = [
            # Outra matrícula (paga mais recente, mas não deve contaminar 400159783)
            despesa({
                'id_despesa_des': '1',
                'st_nome_for': 'Águas do Rio',
                'st_descricao_des': 'Mat. 999888777',
                'dt_competencia_des': '11/01/2026',
                'dt_vencimento_des': '12/10/2026',
                'dt_liquidacao_des': '12/08/2026',
            }),
            # Água sem matrícula explícita (paga em nov/2026)
            despesa({
                'id_despesa_des': '2',
                'st_nome_for': 'Águas do Rio',
                'st_descricao_des': 'Consumo de água mensal',
                'st_observacao_des': 'Ref. 10/2026',
                'dt_vencimento_des': '11/20/2026',
                'st_status_des': 'Liquidada',
            }),
            # Cancelada com matrícula alvo (deve ser ignorada)
            despesa({
                'id_despesa_des': '3',
                'st_nome_for': 'Águas do Rio',
                'st_descricao_des': 'Mat. 400159783',
                'dt_competencia_des': '11/01/2026',
                'dt_vencimento_des': '12/15/2026',
                'dt_liquidacao_des': '12/10/2026',
                'st_status_des': 'Cancelada',
            }),
            # Energia paga (não é água)
            despesa({
                'id_despesa_des': '4',
                'st_nome_for': 'Light Energia',
                'st_descricao_des': 'Mat. 400159783',
                'dt_competencia_des': '11/01/2026',
                'dt_liquidacao_des': '12/01/2026',
            }),
        ]

        class FakeClienteMulti:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                return {'despesas': itens, 'tem_proxima': False, 'pagina': pagina}

        # Multi-matrícula não aceita despesa sem matrícula explícita
        self.assertIsNone(
            proxima_referencia_agua(FakeClienteMulti(), 10, '400159783', unica_matricula=False, hoje=date(2026, 12, 9))
        )

        # Condomínio de matrícula única aceita despesa de água sem matrícula explícita
        alvo_unica = proxima_referencia_agua(
            FakeClienteMulti(), 10, '400159783', unica_matricula=True, hoje=date(2026, 12, 9),
        )
        self.assertEqual(
            alvo_unica,
            {
                'ultima_ref_paga': '2026-10',
                'ultimo_venc_pago': '2026-11',
                'proxima_ref': '2026-11',
                'proximo_venc': '2026-12',
            },
        )

        # Condomínio multi-matrícula separa corretamente quando a matrícula alvo aparece
        itens.append(
            despesa({
                'id_despesa_des': '5',
                'st_nome_for': 'Águas do Rio',
                'st_descricao_des': 'Mat. 400159783',
                'dt_competencia_des': '09/01/2026',
                'dt_vencimento_des': '10/15/2026',
                'dt_liquidacao_des': '10/14/2026',
            })
        )
        alvo_multi = proxima_referencia_agua(
            FakeClienteMulti(), 10, '400159783', unica_matricula=False, hoje=date(2026, 12, 9),
        )
        self.assertEqual(alvo_multi['ultima_ref_paga'], '2026-09')
        self.assertEqual(alvo_multi['proxima_ref'], '2026-10')
        self.assertEqual(alvo_multi['proximo_venc'], '2026-11')

        # Falha da API retorna None
        class FakeClienteErro:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                raise FalhaSuperlogica(502, 'Erro de conexão')

        self.assertIsNone(
            proxima_referencia_agua(FakeClienteErro(), 10, '400159783', hoje=date(2026, 12, 9))
        )


class CondominiosPaginacaoECnpjTests(unittest.TestCase):
    def test_preserva_cnpj_duplicado_e_nao_para_em_pagina_menor_que_tamanho(self):
        from sinai.superlogica import Superlogica

        paginas_recebidas = {
            1: [
                {'id_condominio_cond': '101', 'st_nome_cond': 'Condo Mesmo CNPJ', 'st_cpf_cond': '12.345.678/0001-99'},
                {'id_condominio_cond': '102', 'st_nome_cond': 'Condo Mesmo CNPJ', 'st_cpf_cond': '12.345.678/0001-99'},
            ],
            2: [
                {'id_condominio_cond': '103', 'st_nome_cond': 'Condo Terceiro', 'st_cpf_cond': '12.345.678/0001-99'},
            ],
            3: [],
        }

        cliente = Superlogica('app', 'acc')
        chamadas = []

        def fake_get(rota, params):
            chamadas.append(params['pagina'])
            return paginas_recebidas.get(params['pagina'], [])

        cliente._get = fake_get
        lista = cliente.condominios()

        self.assertEqual(chamadas, [1, 2, 3])
        self.assertEqual([c['id'] for c in lista], ['101', '102', '103'])
        self.assertTrue(all(c['cnpj'] == '12.345.678/0001-99' for c in lista))

    def test_encerra_limpo_se_api_repetir_registros_na_pagina_seguinte(self):
        from sinai.superlogica import Superlogica

        cliente = Superlogica('app', 'acc')
        chamadas = []

        def fake_get(rota, params):
            chamadas.append(params['pagina'])
            return [
                {'id_condominio_cond': '1', 'st_nome_cond': 'Condo Alpha'},
                {'id_condominio_cond': '2', 'st_nome_cond': 'Condo Beta'},
            ]

        cliente._get = fake_get
        lista = cliente.condominios()

        self.assertEqual(chamadas, [1, 2])
        self.assertEqual([c['id'] for c in lista], ['1', '2'])


class TemAnexoDespesaTests(unittest.TestCase):
    def test_listas_e_contagens(self):
        self.assertIs(tem_anexo_despesa({'anexos': []}), False)
        self.assertIs(tem_anexo_despesa({'anexos': [{'id': '1'}]}), True)
        self.assertIs(tem_anexo_despesa({'qtd_anexos_des': 0}), False)
        self.assertIs(tem_anexo_despesa({'qtd_anexos_des': 2}), True)

    def test_flags_textuais(self):
        self.assertIs(tem_anexo_despesa({'fl_anexo_des': 'S'}), True)
        self.assertIs(tem_anexo_despesa({'fl_anexo_des': 'N'}), False)
        self.assertIs(tem_anexo_despesa({'fl_comprovante_des': '1'}), True)
        self.assertIs(tem_anexo_despesa({'fl_comprovante_des': '0'}), False)

    def test_url_e_nome_de_arquivo(self):
        self.assertIs(tem_anexo_despesa({'st_url_anexo_des': 'https://exemplo.com/fatura.pdf'}), True)
        self.assertIs(tem_anexo_despesa({'st_nome_arquivo_des': 'fatura-dezembro.pdf'}), True)
        self.assertIs(tem_anexo_despesa({'st_arquivo_des': ''}), False)

    def test_ignora_campos_documento_e_retorna_none_sem_chave_anexo(self):
        self.assertIsNone(
            tem_anexo_despesa({
                'st_documento_des': '12345',
                'st_notafiscal_des': '98765',
                'st_descricao_des': 'Águas do Rio',
            })
        )
        self.assertIs(
            tem_anexo_despesa({
                'st_documento_des': '12345',
                'st_notafiscal_des': '98765',
                'anexos': [],
            }),
            False,
        )
        self.assertIsNone(tem_anexo_despesa({}))

    def test_despesa_expoe_tem_anexo(self):
        item = despesa({
            'id_despesa_des': '900',
            'st_nome_for': 'Águas do Rio',
            'st_descricao_des': 'Mat. 400159783',
            'fl_anexo_des': 'N',
        })
        self.assertIs(item['tem_anexo'], False)


class ColetarPendentesSemAnexoTests(unittest.TestCase):
    def test_intervalo_mes_filtra_agua_sem_anexo_e_rastreia_campos(self):
        chamadas = []

        class FakeCliente:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                chamadas.append((condominio, inicio, fim, pagina))
                if condominio == 1:
                    return {
                        'despesas': [
                            despesa({
                                'id_despesa_des': '1',
                                'st_nome_for': 'Águas do Rio',
                                'st_descricao_des': 'Água Mat. 400159783',
                                'dt_vencimento_des': '12/10/2026',
                                'vl_valor_des': '350.00',
                                'fl_anexo_des': 'N',
                            }),
                            despesa({
                                'id_despesa_des': '2',
                                'st_nome_for': 'Águas do Rio',
                                'st_descricao_des': 'Água Mat. 999888777',
                                'dt_vencimento_des': '12/12/2026',
                                'vl_valor_des': '410.00',
                                'fl_anexo_des': 'S',
                            }),
                            despesa({
                                'id_despesa_des': '3',
                                'st_nome_for': 'Light Energia',
                                'st_descricao_des': 'Energia Mat. 111222333',
                                'dt_vencimento_des': '12/15/2026',
                                'fl_anexo_des': 'N',
                            }),
                        ],
                        'tem_proxima': False,
                        'pagina': pagina,
                    }
                return {
                    'despesas': [
                        despesa({
                            'id_despesa_des': '4',
                            'st_nome_for': 'AEGEA',
                            'st_descricao_des': 'Consumo mensal sem matrícula e sem campo anexo',
                            'dt_vencimento_des': '12/20/2026',
                            'vl_valor_des': '200.00',
                        }),
                    ],
                    'tem_proxima': False,
                    'pagina': pagina,
                }

        progresso = []
        resultado = coletar_pendentes_sem_anexo(
            FakeCliente(),
            [
                {'id': '1', 'nome': 'Condo A'},
                {'id': '2', 'nome': 'Condo B'},
            ],
            '2026-12',
            lambda nome, indice, total, pagina: progresso.append((nome, indice, total, pagina)),
        )

        self.assertEqual(
            chamadas,
            [
                (1, date(2026, 12, 1), date(2026, 12, 31), 1),
                (2, date(2026, 12, 1), date(2026, 12, 31), 1),
            ],
        )
        self.assertEqual(progresso, [('Condo A', 1, 2, 1), ('Condo B', 2, 2, 1)])
        self.assertTrue(resultado['campo_anexo_detectado'])
        self.assertEqual(resultado['matriculas_encontradas'], {'400159783': {'1': 'Condo A'}})
        self.assertEqual(resultado['falhas'], [])
        self.assertEqual(len(resultado['itens']), 2)
        self.assertEqual(resultado['itens'][0]['id_condominio'], '1')
        self.assertEqual(resultado['itens'][0]['matriculas'], ['400159783'])
        self.assertIs(resultado['itens'][0]['tem_anexo'], False)
        self.assertEqual(resultado['itens'][1]['id_condominio'], '2')
        self.assertEqual(resultado['itens'][1]['matriculas'], [])
        self.assertIsNone(resultado['itens'][1]['tem_anexo'])

    def test_campo_anexo_nao_detectado_e_falha_nao_interruptiva(self):
        class FakeClienteSemCampo:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                if condominio == 2:
                    raise FalhaSuperlogica(502, 'Erro temporário')
                return {
                    'despesas': [
                        despesa({
                            'id_despesa_des': '10',
                            'st_nome_for': 'CEDAE',
                            'st_descricao_des': 'Água Mat. 555666777',
                        }),
                    ],
                    'tem_proxima': False,
                    'pagina': pagina,
                }

        resultado = coletar_pendentes_sem_anexo(
            FakeClienteSemCampo(),
            [
                {'id': '1', 'nome': 'Condo Ok'},
                {'id': '2', 'nome': 'Condo Erro'},
            ],
            '2026-12',
            lambda *_: None,
        )
        self.assertFalse(resultado['campo_anexo_detectado'])
        self.assertEqual(resultado['matriculas_encontradas'], {'555666777': {'1': 'Condo Ok'}})
        self.assertEqual(len(resultado['itens']), 1)
        self.assertEqual(resultado['falhas'], [{'condominio': 'Condo Erro', 'mensagem': 'Erro temporário'}])


class DespesaAguaJaAnexadaTests(unittest.TestCase):
    def test_retorna_metadados_quando_agua_tem_anexo_e_ignora_sem_anexo_ou_nao_agua(self):
        chamadas = []

        class FakeCliente:
            def __init__(self, itens_por_pagina):
                self._itens = itens_por_pagina

            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                chamadas.append((condominio, inicio, fim, pagina))
                itens = self._itens.get(pagina, [])
                return {
                    'despesas': itens,
                    'tem_proxima': pagina < max(self._itens),
                    'pagina': pagina,
                }

        # Página 1: energia com anexo + água sem anexo; Página 2: água com anexo para 400159783
        cliente = FakeCliente({
            1: [
                despesa({
                    'id_despesa_des': '1',
                    'st_nome_for': 'Light Energia',
                    'st_descricao_des': 'Energia Mat. 400159783',
                    'dt_vencimento_des': '12/10/2026',
                    'fl_anexo_des': 'S',
                }),
                despesa({
                    'id_despesa_des': '2',
                    'st_nome_for': 'Águas do Rio',
                    'st_descricao_des': 'Água Mat. 400159783',
                    'dt_vencimento_des': '12/12/2026',
                    'fl_anexo_des': 'N',
                }),
            ],
            2: [
                despesa({
                    'id_despesa_des': '3',
                    'st_nome_for': 'Águas do Rio',
                    'st_descricao_des': 'Fatura água Mat. 400159783',
                    'dt_vencimento_des': '12/15/2026',
                    'anexos': [{'id': '99'}],
                }),
            ],
        })

        alvo = {'proxima_ref': '2026-11', 'proximo_venc': '2026-12'}
        resultado = despesa_agua_ja_anexada(
            cliente, 10, '400159783-0', alvo=alvo, hoje=date(2026, 12, 9),
        )
        self.assertEqual(
            chamadas,
            [
                (10, date(2026, 12, 1), date(2026, 12, 31), 1),
                (10, date(2026, 12, 1), date(2026, 12, 31), 2),
            ],
        )
        self.assertEqual(
            resultado,
            {
                'mes': '2026-12',
                'descricao': 'Fatura água Mat. 400159783',
                'vencimento': '2026-12-15',
            },
        )

        # Sem anexo e apenas energia com anexo -> retorna None
        cliente_sem_anexo = FakeCliente({
            1: [
                despesa({
                    'id_despesa_des': '10',
                    'st_nome_for': 'Light Energia',
                    'st_descricao_des': 'Energia Mat. 400159783',
                    'fl_anexo_des': 'S',
                }),
                despesa({
                    'id_despesa_des': '11',
                    'st_nome_for': 'Águas do Rio',
                    'st_descricao_des': 'Água Mat. 400159783',
                    'fl_anexo_des': 'N',
                }),
            ],
        })
        self.assertIsNone(
            despesa_agua_ja_anexada(cliente_sem_anexo, 10, '400159783', hoje=date(2026, 12, 9))
        )

    def test_unica_matricula_true_vs_false_e_falha_superlogica(self):
        class FakeClienteSemMatriculaExplicita:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                return {
                    'despesas': [
                        despesa({
                            'id_despesa_des': '20',
                            'st_nome_for': 'AEGEA',
                            'st_descricao_des': 'Consumo mensal sem código',
                            'dt_vencimento_des': '12/20/2026',
                            'fl_anexo_des': 'S',
                        }),
                    ],
                    'tem_proxima': False,
                    'pagina': pagina,
                }

        cliente = FakeClienteSemMatriculaExplicita()
        self.assertIsNone(
            despesa_agua_ja_anexada(
                cliente, 20, '400159783', unica_matricula=False, hoje=date(2026, 12, 9),
            )
        )
        self.assertEqual(
            despesa_agua_ja_anexada(
                cliente, 20, '400159783', unica_matricula=True, hoje=date(2026, 12, 9),
            ),
            {
                'mes': '2026-12',
                'descricao': 'Consumo mensal sem código',
                'vencimento': '2026-12-20',
            },
        )

        class FakeClienteErro:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                raise FalhaSuperlogica(502, 'Indisponível')

        self.assertIsNone(
            despesa_agua_ja_anexada(FakeClienteErro(), 20, '400159783', hoje=date(2026, 12, 9))
        )

    def test_bomba_dagua_nao_eh_contexto_agua_e_nao_bloqueia_matricula_exata(self):
        bomba = {
            'id_despesa_des': '83125',
            'dt_vencimento_pdes': '01/15/2027',
            'apropriacao': [{
                'st_descricao_cont': ' Bombas',
                'st_complemento_apro': "referente a compra de equipamento para manutenção das bombas d'água",
            }],
            'arquivos': [{'id_arquivo_arq': '175970'}],
        }
        caixa = {
            'st_descricao_des': "Limpeza de caixa d'água semestral",
            'arquivos': [{'id_arquivo_arq': '1'}],
        }
        mineral = {
            'st_descricao_des': 'Compra de água mineral para portaria',
        }
        agua_real = {
            'id_despesa_des': '82631',
            'dt_vencimento_pdes': '01/14/2027',
            'apropriacao': [{
                'st_descricao_cont': ' Agua-Esgoto',
                'st_complemento_apro': 'MAT: 401102913-0/ CNPJ: 07.517.274/0001-00',
            }],
            'arquivos': [],
        }

        self.assertFalse(eh_contexto_agua(bomba))
        self.assertFalse(eh_contexto_agua(caixa))
        self.assertFalse(eh_contexto_agua(mineral))
        self.assertTrue(eh_contexto_agua(agua_real))

        generica_anexada = {
            'id_despesa_des': '99999',
            'dt_vencimento_pdes': '01/10/2027',
            'apropriacao': [{
                'st_descricao_cont': ' Agua-Esgoto',
                'st_complemento_apro': 'Despesa geral sem matricula',
            }],
            'arquivos': [{'id_arquivo_arq': '555'}],
        }

        class FakeClienteMisto:
            def despesas(self, condominio: int, inicio: date, fim: date, pagina: int) -> dict:
                return {
                    'despesas': [despesa(bomba), despesa(generica_anexada), despesa(agua_real)],
                    'tem_proxima': False,
                    'pagina': pagina,
                }

        alvo = {'proxima_ref': '2027-01', 'proximo_venc': '2027-01'}
        self.assertIsNone(
            despesa_agua_ja_anexada(
                FakeClienteMisto(), 116, '401102913', unica_matricula=True, alvo=alvo, hoje=date(2026, 12, 23),
            )
        )


if __name__ == '__main__':
    unittest.main()
