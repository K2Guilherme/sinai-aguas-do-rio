import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

import pymupdf

from sinai.arquivo import (
    extrair_metadados_arquivo,
    pdf_ja_salvo_no_periodo,
    resetar_pasta_para_mes,
    salvar_pdf,
    salvar_txt_em_dia,
)
from sinai.faturas import (
    Leitura,
    extrair_competencias_texto,
    extrair_meses_cartao,
    extrair_resumo_cartao,
    fatura_corresponde_alvo,
    fatura_no_periodo,
    formatar_janela_referencias,
    formatar_mes_br,
    formatar_resumo_fatura,
    ler_pdf,
    normalizar_matricula,
    proximo_mes,
    referencias_permitidas,
)


def criar_pdf_memoria(paginas: list[str], *, senha: str | None = None) -> bytes:
    with pymupdf.open() as doc:
        for texto in paginas:
            pagina = doc.new_page()
            pagina.insert_text((72, 72), texto, fontsize=11)
        if senha:
            return doc.tobytes(
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                user_pw=senha,
                owner_pw=senha,
            )
        return doc.tobytes()


class NormalizarMatriculaTests(unittest.TestCase):
    def test_formatos_validos_com_e_sem_digito(self):
        casos = [
            ('400159783', '400159783'),
            ('  400159783-0  ', '400159783'),
            ('400159783 ~ 4', '400159783'),
            ('400159783–9', '400159783'),
            ('400159783.1', '400159783'),
            ('123', '123'),
            ('123456789012345-8', '123456789012345'),
        ]
        for entrada, esperado in casos:
            with self.subTest(entrada=entrada):
                self.assertEqual(normalizar_matricula(entrada), esperado)

    def test_entradas_invalidas_levantam_value_error(self):
        invalidos = [
            '',
            '   ',
            '12',
            '1234567890123456',
            'abc12345',
            '400159783-12',
            '400.159.783-0',
            '400159783/0',
            'MAT-400159783',
        ]
        for entrada in invalidos:
            with self.subTest(entrada=entrada):
                with self.assertRaises(ValueError):
                    normalizar_matricula(entrada)


class LerPdfTests(unittest.TestCase):
    def test_fatura_valida_aguas_do_rio(self):
        conteudo = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159783-0\nReferência: 11/2026\nValor: R$ 350,00'
        ])
        leitura = ler_pdf(conteudo)
        self.assertTrue(leitura.concessionaria_identificada)
        self.assertEqual(leitura.matriculas, frozenset({'400159783'}))
        self.assertEqual(leitura.competencia, '2026-11')

    def test_fatura_valida_dominio_e_rotulo_acima_do_valor(self):
        with pymupdf.open() as doc:
            pagina = doc.new_page()
            pagina.insert_text((72, 72), 'Portal aguadorio? nao, aguadorio nao; aguasdorio.com.br', fontsize=10)
            pagina.insert_text((72, 100), 'Matrícula', fontsize=10)
            pagina.insert_text((72, 113), '401604004-2', fontsize=10)
            pagina.insert_text((200, 100), 'Referência', fontsize=10)
            pagina.insert_text((200, 113), '03/2026', fontsize=10)
            conteudo = doc.tobytes()

        leitura = ler_pdf(conteudo)
        self.assertTrue(leitura.concessionaria_identificada)
        self.assertEqual(leitura.matriculas, frozenset({'401604004'}))
        self.assertEqual(leitura.competencia, '2026-03')

    def test_concessionaria_ausente(self):
        conteudo = criar_pdf_memoria([
            'Concessionária Genérica S.A.\nMatrícula: 400159783\nReferência: 10/2026'
        ])
        leitura = ler_pdf(conteudo)
        self.assertFalse(leitura.concessionaria_identificada)
        self.assertEqual(leitura.matriculas, frozenset({'400159783'}))
        self.assertEqual(leitura.competencia, '2026-10')

    def test_multipagina_valida_e_referencias_conflitantes(self):
        conteudo_ok = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159783',
            'Demonstrativo\nReferência: 09/2026',
        ])
        leitura_ok = ler_pdf(conteudo_ok)
        self.assertTrue(leitura_ok.concessionaria_identificada)
        self.assertEqual(leitura_ok.matriculas, frozenset({'400159783'}))
        self.assertEqual(leitura_ok.competencia, '2026-09')

        conteudo_conflito = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159783\nReferência: 09/2026',
            'Referência: 10/2026',
        ])
        leitura_conflito = ler_pdf(conteudo_conflito)
        self.assertIsNone(leitura_conflito.competencia)

    def test_excede_vinte_paginas(self):
        conteudo = criar_pdf_memoria(['Águas do Rio'] * 21)
        with self.assertRaises(ValueError):
            ler_pdf(conteudo)

    def test_bytes_invalidos_ou_corrompidos_ou_com_senha(self):
        with self.assertRaises(ValueError):
            ler_pdf(b'not a pdf at all')
        with self.assertRaises(ValueError):
            ler_pdf(b'%PDF-1.4\ncorrupted-body-without-xref')

        protegido = criar_pdf_memoria(['Águas do Rio\nMatrícula: 400159783'], senha='123')
        with self.assertRaises(ValueError):
            ler_pdf(protegido)


class SalvarPdfTests(unittest.TestCase):
    def test_criacao_diretorio_formato_nome_e_idempotencia(self):
        conteudo_com_venc = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159783-0\nReferência: 12/2026\nVencimento: 15/01/2027'
        ])
        conteudo_sem_venc = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159783-0\nReferência: 12/2026'
        ])

        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp).resolve()
            origem = raiz / 'download.pdf'
            origem_sem_venc = raiz / 'download_sem_venc.pdf'
            destino = raiz / 'faturas'
            origem.write_bytes(conteudo_com_venc)
            origem_sem_venc.write_bytes(conteudo_sem_venc)

            salvo = salvar_pdf(origem, destino, '  Edifício   Solar  ', '400159783-0')
            esperado = destino / 'Edifício Solar' / 'Edifício Solar - REF 12-2026 - VENC 15-01-2027 - 400159783.pdf'
            self.assertEqual(salvo, esperado)
            self.assertTrue(salvo.is_file())
            self.assertEqual(salvo.read_bytes(), conteudo_com_venc)

            repetido = salvar_pdf(origem, destino, 'Edifício Solar', '400159783')
            self.assertEqual(repetido, esperado)

            salvo_sem_venc = salvar_pdf(origem_sem_venc, destino, 'Edifício Solar', '400159783')
            esperado_sem_venc = destino / 'Edifício Solar' / 'Edifício Solar - REF 12-2026 - 400159783.pdf'
            self.assertEqual(salvo_sem_venc, esperado_sem_venc)
            self.assertEqual(salvo_sem_venc.read_bytes(), conteudo_sem_venc)

    def test_colisao_pdf_diferente_mesmo_mes_gera_sufixo_incremental_e_mantem_idempotencia(self):
        conteudo_a = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159783-0\nReferência: 12/2026\nVencimento: 10/01/2027\nValor: R$ 100,00'
        ])
        conteudo_b = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159783-0\nReferência: 12/2026\nVencimento: 10/01/2027\nValor: R$ 250,00'
        ])
        self.assertNotEqual(conteudo_a, conteudo_b)

        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp).resolve()
            origem_a = raiz / 'a.pdf'
            origem_b = raiz / 'b.pdf'
            destino = raiz / 'faturas'
            origem_a.write_bytes(conteudo_a)
            origem_b.write_bytes(conteudo_b)

            salvo_a = salvar_pdf(origem_a, destino, 'Edifício Solar', '400159783')
            esperado_a = destino / 'Edifício Solar' / 'Edifício Solar - REF 12-2026 - VENC 10-01-2027 - 400159783.pdf'
            self.assertEqual(salvo_a, esperado_a)

            salvo_b = salvar_pdf(origem_b, destino, 'Edifício Solar', '400159783')
            esperado_b = destino / 'Edifício Solar' / 'Edifício Solar - REF 12-2026 - VENC 10-01-2027 - 400159783 (2).pdf'
            self.assertEqual(salvo_b, esperado_b)
            self.assertEqual(salvo_b.read_bytes(), conteudo_b)

            self.assertEqual(salvar_pdf(origem_a, destino, 'Edifício Solar', '400159783'), esperado_a)
            self.assertEqual(salvar_pdf(origem_b, destino, 'Edifício Solar', '400159783'), esperado_b)

    def test_rejeita_matricula_divergente_ou_sem_concessionaria(self):
        conteudo = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159783\nReferência: 12/2026'
        ])
        sem_conc = criar_pdf_memoria([
            'Outra Empresa\nMatrícula: 400159783\nReferência: 12/2026'
        ])

        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp)
            origem = raiz / 'fatura.pdf'
            destino = raiz / 'faturas'

            origem.write_bytes(conteudo)
            with self.assertRaises(ValueError):
                salvar_pdf(origem, destino, 'Condomínio Azul', '999999999')

            origem.write_bytes(sem_conc)
            with self.assertRaises(ValueError):
                salvar_pdf(origem, destino, 'Condomínio Azul', '400159783')

    def test_sanitizacao_caracteres_invalidos_e_nomes_reservados_windows(self):
        conteudo = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 401604004\nReferência: 01/2026'
        ])

        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp)
            origem = raiz / 'fatura.pdf'
            destino = raiz / 'faturas'
            origem.write_bytes(conteudo)

            salvo_chars = salvar_pdf(origem, destino, 'Cond: <Teste> / "Sul" | * ?', '401604004')
            self.assertEqual(salvo_chars.parent.name, 'Cond Teste Sul')
            self.assertEqual(
                salvo_chars.name,
                'Cond Teste Sul - REF 01-2026 - 401604004.pdf',
            )

            salvo_reservado = salvar_pdf(origem, destino, 'CON', '401604004')
            self.assertEqual(salvo_reservado.parent.name, 'Condomínio CON')
            self.assertEqual(
                salvo_reservado.name,
                'Condomínio CON - REF 01-2026 - 401604004.pdf',
            )

            with self.assertRaises(ValueError):
                salvar_pdf(origem, destino, '///...:::', '401604004')


class ReferenciasPermitidasTests(unittest.TestCase):
    def test_referencias_permitidas_meio_do_ano_e_viradas_de_ano(self):
        self.assertEqual(
            referencias_permitidas(date(2026, 6, 15)),
            ('2026-05', '2026-06', '2026-07', '2026-08'),
        )
        self.assertEqual(
            referencias_permitidas(date(2026, 1, 5)),
            ('2025-12', '2026-01', '2026-02', '2026-03'),
        )
        jan_dez = referencias_permitidas(date(2026, 12, 9))
        self.assertEqual(jan_dez, ('2026-11', '2026-12', '2027-01', '2027-02'))
        self.assertEqual(formatar_janela_referencias(jan_dez), '11/2026 a 02/2027')

    def test_ler_pdf_extrai_vencimento_e_fatura_no_periodo(self):
        conteudo = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159783\nReferência: 10/2026\nVencimento: 10/12/2026'
        ])
        leitura = ler_pdf(conteudo)
        self.assertEqual(leitura.competencia, '2026-10')
        self.assertEqual(leitura.vencimento, '2026-12-10')
        self.assertEqual(leitura.mes_vencimento, '2026-12')
        permitidas = set(referencias_permitidas(date(2026, 12, 9)))
        self.assertTrue(fatura_no_periodo(leitura, permitidas))
        self.assertFalse(fatura_no_periodo(leitura, {'2026-08', '2026-09'}))

    def test_extrair_meses_cartao_layout_portal(self):
        card_nov = (
            '26 DE NOVEMBRO\n'
            'ATRASADA\n'
            'Consumo: 450 m3\n'
            'Vencimento: 25/11/2026\n'
            'EMITIR 2ª VIA'
        )
        self.assertEqual(extrair_meses_cartao(card_nov, hoje=date(2026, 12, 9)), {'2026-11'})

        card_sem_ano_nov = '26 DE NOVEMBRO\nATRASADA\nEMITIR 2ª VIA'
        self.assertEqual(extrair_meses_cartao(card_sem_ano_nov, hoje=date(2026, 12, 9)), {'2026-11'})

        card_sem_ano_jan = '10 DE JANEIRO\nA VENCER\nEMITIR 2ª VIA'
        self.assertEqual(extrair_meses_cartao(card_sem_ano_jan, hoje=date(2026, 12, 9)), {'2027-01'})

        card_antigo = '20 DE AGOSTO\nATRASADA\nVencimento: 20/08/2026\nEMITIR 2ª VIA'
        self.assertEqual(extrair_meses_cartao(card_antigo, hoje=date(2026, 12, 9)), {'2026-08'})

    def test_proximo_mes_e_formatar_mes_br(self):
        self.assertEqual(proximo_mes('2026-10'), '2026-11')
        self.assertEqual(proximo_mes('2026-12'), '2027-01')
        self.assertEqual(formatar_mes_br('2026-11'), '11/2026')
        self.assertEqual(formatar_mes_br('2027-01'), '01/2027')
        with self.assertRaises(ValueError):
            proximo_mes('2026-13')
        with self.assertRaises(ValueError):
            formatar_mes_br('2026-00')

    def test_fatura_corresponde_alvo_superlogica_e_fallback(self):
        permitidas = {'2026-11', '2026-12', '2027-01'}
        fatura_nov = Leitura(frozenset({'400159783'}), '2026-11', True, '2026-12-15')
        fatura_jan = Leitura(frozenset({'400159783'}), '2027-01', True, '2027-02-15')
        fatura_sem_comp = Leitura(frozenset({'400159783'}), None, True, '2026-12-15')
        fatura_out_venc_dez = Leitura(frozenset({'400159783'}), '2026-10', True, '2026-12-15')
        fatura_sem_datas = Leitura(frozenset({'400159783'}), None, True, None)

        # Modo alvo Superlógica: busca apenas Nov/2026 (venc Dez/2026)
        self.assertTrue(fatura_corresponde_alvo(fatura_nov, {'2026-11'}, {'2026-12'}, permitidas))
        self.assertFalse(fatura_corresponde_alvo(fatura_jan, {'2026-11'}, {'2026-12'}, permitidas))
        self.assertTrue(fatura_corresponde_alvo(fatura_sem_comp, {'2026-11'}, {'2026-12'}, permitidas))
        self.assertFalse(fatura_corresponde_alvo(fatura_out_venc_dez, {'2026-11'}, {'2026-12'}, permitidas))
        self.assertTrue(fatura_corresponde_alvo(fatura_sem_comp, {'2026-12'}, None, permitidas))
        self.assertFalse(fatura_corresponde_alvo(fatura_sem_datas, {'2026-11'}, {'2026-12'}, permitidas))

        # Modo fallback (janela de 3 meses)
        self.assertTrue(fatura_corresponde_alvo(fatura_nov, None, None, permitidas))
        self.assertTrue(fatura_corresponde_alvo(fatura_jan, None, None, permitidas))
        self.assertFalse(fatura_corresponde_alvo(
            Leitura(frozenset({'400159783'}), '2026-08', True, '2026-09-10'),
            None,
            None,
            permitidas,
        ))


class SalvarTxtEmDiaTests(unittest.TestCase):
    def test_cria_e_sobrescreve_txt_informativo_em_dia(self):
        with tempfile.TemporaryDirectory() as tmp:
            destino = Path(tmp).resolve() / 'faturas'
            arquivo = salvar_txt_em_dia(
                destino,
                'Edifício: <Solar> / Teste',
                '400159783-0',
                detalhe='Faturas em dia: Você está com as faturas em dia.',
                hoje=date(2026, 12, 9),
                instante=datetime(2026, 12, 9, 15, 15, 30),
            )
            self.assertEqual(arquivo.parent.name, 'Edifício Solar Teste')
            self.assertEqual(
                arquivo.name,
                'Edifício Solar Teste - 12-2026 - 400159783 - EM DIA.txt',
            )
            texto = arquivo.read_text(encoding='utf-8')
            self.assertIn('Condomínio: Edifício: <Solar> / Teste', texto)
            self.assertIn('Matrícula: 400159783', texto)
            self.assertIn('Situação: Faturas em dia', texto)
            self.assertIn('Detalhe: Faturas em dia: Você está com as faturas em dia.', texto)
            self.assertNotIn('Referência alvo:', texto)
            self.assertNotIn('Última paga (Superlógica):', texto)
            self.assertIn('Período verificado: 11/2026 a 02/2027', texto)
            self.assertIn('Consultado em: 09/12/2026 15:15:30', texto)

            atualizado = salvar_txt_em_dia(
                destino,
                'Edifício: <Solar> / Teste',
                '400159783',
                detalhe='Sem fatura em aberto para 11/2026 (última paga: 10/2026).',
                hoje=date(2026, 12, 9),
                instante=datetime(2026, 12, 9, 16, 0, 0),
                referencia_alvo='11/2026',
                ultima_paga='10/2026',
            )
            self.assertEqual(atualizado, arquivo)
            texto2 = atualizado.read_text(encoding='utf-8')
            self.assertIn('Sem fatura em aberto para 11/2026 (última paga: 10/2026).', texto2)
            self.assertIn('Referência alvo: 11/2026', texto2)
            self.assertIn('Última paga (Superlógica): 10/2026', texto2)
            self.assertIn('Consultado em: 09/12/2026 16:00:00', texto2)

    def test_extrair_competencias_texto(self):
        self.assertEqual(extrair_competencias_texto('Fatura Ref. 12/2026 Vencimento 15/12/2026'), {'2026-12'})
        self.assertEqual(extrair_competencias_texto('Competência DEZ/2026'), {'2026-12'})
        self.assertEqual(extrair_competencias_texto('Janeiro 2027 - R$ 410,00'), {'2027-01'})
        self.assertEqual(extrair_competencias_texto('NOVEMBRO/26'), {'2026-11'})
        self.assertEqual(extrair_competencias_texto('DEZEMBRO/26'), {'2026-12'})
        self.assertEqual(extrair_competencias_texto('JAN/27'), {'2027-01'})
        self.assertEqual(extrair_competencias_texto('Vencimento 15 de dezembro de 2026 · 15/12/2026'), set())

    def test_extrair_resumo_cartao_dona_isabel_e_atrasada_maturaca(self):
        card_dez = (
            'DEZEMBRO/26\nEM ABERTO\nR$ 2.154,92\n'
            'Consumo: 180 m3\nVencimento: 10/02/2027\nEMITIR 2ª VIA'
        )
        res_dez = extrair_resumo_cartao(card_dez, hoje=date(2026, 12, 14))
        self.assertEqual(res_dez['referencia'], '2026-12')
        self.assertEqual(res_dez['vencimento'], '2027-02-10')
        self.assertEqual(res_dez['valor'], 'R$ 2.154,92')
        self.assertFalse(res_dez['atrasada'])
        self.assertEqual(res_dez['meses'], {'2026-12', '2027-02'})

        card_atrasada = (
            'SETEMBRO/26\nATRASADA\nR$ 1.623,90\n'
            'Consumo: 360 m3\nVencimento: 02/10/2026\nEMITIR 2ª VIA'
        )
        res_atr = extrair_resumo_cartao(card_atrasada, hoje=date(2026, 12, 14))
        self.assertEqual(res_atr['referencia'], '2026-09')
        self.assertEqual(res_atr['vencimento'], '2026-10-02')
        self.assertEqual(res_atr['valor'], 'R$ 1.623,90')
        self.assertTrue(res_atr['atrasada'])
        self.assertEqual(
            formatar_resumo_fatura(res_atr),
            'REF 09/2026 · Venc. 02/10/2026 · R$ 1.623,90',
        )


class PdfJaSalvoNoPeriodoTests(unittest.TestCase):
    def test_retorna_none_quando_pasta_nao_existe_sem_criar_diretorio(self):
        with tempfile.TemporaryDirectory() as tmp:
            destino = Path(tmp).resolve() / 'faturas'
            resultado = pdf_ja_salvo_no_periodo(
                destino, 'Condomínio Inexistente', '400159783', hoje=date(2026, 12, 9),
            )
            self.assertIsNone(resultado)
            self.assertFalse(destino.exists())

    def test_ignora_mes_antigo_e_matricula_divergente_e_encontra_pdf_do_alvo_ou_periodo(self):
        pdf_antigo = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159783-0\nReferência: 08/2026\nVencimento: 15/08/2026'
        ])
        pdf_outra_matricula = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 999888777-0\nReferência: 11/2026\nVencimento: 15/12/2026'
        ])
        pdf_nov = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159783-0\nReferência: 11/2026\nVencimento: 15/12/2026'
        ])
        pdf_dez = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159783-0\nReferência: 12/2026\nVencimento: 15/01/2027'
        ])

        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp).resolve()
            destino = raiz / 'faturas'
            orig_antigo = raiz / 'antigo.pdf'
            orig_outra = raiz / 'outra.pdf'
            orig_nov = raiz / 'nov.pdf'
            orig_dez = raiz / 'dez.pdf'
            orig_antigo.write_bytes(pdf_antigo)
            orig_outra.write_bytes(pdf_outra_matricula)
            orig_nov.write_bytes(pdf_nov)
            orig_dez.write_bytes(pdf_dez)

            salvar_pdf(orig_antigo, destino, 'Condomínio Solar', '400159783')
            salvar_pdf(orig_outra, destino, 'Condomínio Solar', '999888777')

            # Apenas PDF antigo e PDF de outra matrícula -> deve retornar None
            self.assertIsNone(
                pdf_ja_salvo_no_periodo(
                    destino, 'Condomínio Solar', '400159783-0', hoje=date(2026, 12, 9),
                )
            )

            # Salva PDF de 12/2026: corresponde ao fallback de 3 meses, mas não ao alvo 11/2026
            salvo_dez = salvar_pdf(orig_dez, destino, 'Condomínio Solar', '400159783')
            alvo_nov = {'proxima_ref': '2026-11', 'proximo_venc': '2026-12'}
            self.assertIsNone(
                pdf_ja_salvo_no_periodo(
                    destino, 'Condomínio Solar', '400159783', alvo=alvo_nov, hoje=date(2026, 12, 9),
                )
            )
            self.assertEqual(
                pdf_ja_salvo_no_periodo(
                    destino, 'Condomínio Solar', '400159783', alvo=None, hoje=date(2026, 12, 9),
                ),
                salvo_dez,
            )

            # Salva PDF de 11/2026: agora encontra exatamente para o alvo 11/2026
            salvo_nov = salvar_pdf(orig_nov, destino, 'Condomínio Solar', '400159783')
            self.assertEqual(
                pdf_ja_salvo_no_periodo(
                    destino, 'Condomínio Solar', '400159783-0', alvo=alvo_nov, hoje=date(2026, 12, 9),
                ),
                salvo_nov,
            )


class ResetarPastaParaMesTests(unittest.TestCase):
    def test_extrai_metadados_e_reseta_ciclo_arquivando_meses_anteriores(self):
        pdf_dez = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159783\nReferência: 12/2026\nVencimento: 28/12/2026'
        ])
        pdf_jan = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159783\nReferência: 01/2027\nVencimento: 15/02/2027'
        ])
        pdf_venc_futuro = criar_pdf_memoria([
            'Águas do Rio\nMatrícula: 400159784\nReferência: 12/2026\nVencimento: 10/01/2027'
        ])

        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp).resolve()
            destino = raiz / 'faturas'
            o_dez = raiz / 'dez.pdf'
            o_jan = raiz / 'jan.pdf'
            o_vf = raiz / 'vf.pdf'
            o_dez.write_bytes(pdf_dez)
            o_jan.write_bytes(pdf_jan)
            o_vf.write_bytes(pdf_venc_futuro)

            arq_dez = salvar_pdf(o_dez, destino, 'Condo Alfa', '400159783')
            arq_jan = salvar_pdf(o_jan, destino, 'Condo Alfa', '400159783')
            arq_vf = salvar_pdf(o_vf, destino, 'Condo Beta', '400159784')
            arq_txt_dez = salvar_txt_em_dia(
                destino, 'Condo Alfa', '400159783', hoje=date(2026, 12, 10)
            )

            # Colisão pré-existente no Historico para validar sufixo (2)
            hist_dez = destino / 'Condo Alfa' / 'Historico' / '2026-12'
            hist_dez.mkdir(parents=True, exist_ok=True)
            (hist_dez / arq_dez.name).write_bytes(b'antigo')

            meta_jan = extrair_metadados_arquivo(arq_jan)
            self.assertEqual(meta_jan['tipo'], 'pdf')
            self.assertEqual(meta_jan['competencia'], '2027-01')
            self.assertEqual(meta_jan['vencimento'], '2027-02-15')
            self.assertEqual(meta_jan['matricula'], '400159783')

            meta_txt = extrair_metadados_arquivo(arq_txt_dez)
            self.assertEqual(meta_txt['tipo'], 'em_dia')
            self.assertEqual(meta_txt['competencia'], '2026-12')
            self.assertEqual(meta_txt['matricula'], '400159783')

            res = resetar_pasta_para_mes(destino, '2027-01')
            self.assertEqual(res['mes'], '2027-01')
            self.assertEqual(res['arquivados'], 2)
            self.assertEqual(res['erros'], [])

            # Mantidos: jan.pdf (REF 01-2027) e vf.pdf (VENC 10-01-2027)
            mantidos_mats = {(m['matricula'], m['tipo']) for m in res['mantidos']}
            self.assertEqual(mantidos_mats, {('400159783', 'pdf'), ('400159784', 'pdf')})
            self.assertTrue(arq_jan.is_file())
            self.assertTrue(arq_vf.is_file())

            # Arquivados movidos para Historico/2026-12 (com colisão resolvida)
            self.assertFalse(arq_dez.exists())
            self.assertFalse(arq_txt_dez.exists())
            self.assertTrue((hist_dez / f'{arq_dez.stem} (2).pdf').is_file())
            self.assertTrue((hist_dez / arq_txt_dez.name).is_file())


if __name__ == '__main__':
    unittest.main()
