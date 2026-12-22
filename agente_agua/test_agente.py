import tempfile
import unittest
from pathlib import Path
from agente import Supervisor, DEFAULTS, local_parser, planejar, API, Bloqueio, classificar
from demo import FakeAPI, MES

class AgenteTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.api=FakeAPI()
        self.cfg=dict(DEFAULTS,sincronizar_vinculos=False)
        self.s=Supervisor(self.api,self.root,self.cfg,local_parser(),sleep=lambda _:None)
    def rodar(self,**kwargs):
        return self.s.run(MES,limite=None,**kwargs)
    def test_fluxo_completo(self):
        rows,errs=self.rodar()
        self.assertFalse(errs)
        self.assertEqual([r["estado"] for r in rows],["pronto","pronto","ja_anexado","anexo_incerto","sem_fatura","vinculo_pendente","revisar","revisar"])
        self.assertEqual(len(list((self.root/MES/"PARA_ANEXAR").rglob("*.pdf"))),2)
        self.assertEqual(self.api.tries["100002"],2)
    def test_planejamento_sem_post(self):
        rows,errs=self.rodar(plano=True)
        self.assertFalse(errs); self.assertTrue(rows)
        self.assertFalse(any(c[0]=="POST" for c in self.api.calls))
        self.assertFalse(list(self.root.rglob("*.pdf")))
    def test_nao_interrompe_busca_externa(self):
        self.api.job={"id":"a"*32,"ativo":True,"itens":[]}
        _,errs=self.rodar()
        self.assertTrue(errs)
        self.assertFalse(any(c[0]=="POST" for c in self.api.calls))
    def test_login_expirado(self):
        self.api.auth=False
        rows,errs=self.rodar()
        self.assertTrue(errs)
        self.assertFalse(any(c[0]=="POST" for c in self.api.calls))
        self.assertFalse(any(r["estado"]=="pronto" for r in rows))
    def test_erro_api_sem_nova_captura(self):
        self.api.fail_get=True
        _,errs=self.rodar()
        self.assertTrue(errs)
        self.assertFalse(any(c[0]=="POST" for c in self.api.calls))
    def test_post_sem_resposta_nao_repetir(self):
        self.api.fail_post=True
        _,errs=self.rodar(); self.assertTrue(errs)
        self.assertIsNone(self.s.mem.d["ativo"]["id"])
        n=len([c for c in self.api.calls if c[0]=="POST"])
        self.s=Supervisor(self.api,self.root,self.cfg,local_parser(),sleep=lambda _:None)
        _,errs=self.rodar(); self.assertTrue(errs)
        self.assertEqual(n,len([c for c in self.api.calls if c[0]=="POST"]))
    def test_retomada_de_job(self):
        rows,_=planejar(self.api,MES)
        row=rows[0]
        ret=self.api.post("/api/buscas",{"matriculas":[row["matricula"]],"navegadores":1})
        self.s.mem.d["ativo"]=dict(mes=MES,id=ret["id"],rows=[row],anterior=None)
        self.s.mem.salvar()
        self.s=Supervisor(self.api,self.root,self.cfg,local_parser(),sleep=lambda _:None)
        self.rodar()
        self.assertEqual(self.api.tries["100001"],1)
        self.assertIsNone(self.s.mem.d["ativo"])
    def test_reexecucao_sem_pdf_duplicado(self):
        self.rodar()
        self.s=Supervisor(self.api,self.root,self.cfg,local_parser(),sleep=lambda _:None)
        self.rodar()
        self.assertEqual(self.api.tries["100001"],1)
        self.assertEqual(self.api.tries["100002"],2)
        self.assertEqual(len(list((self.root/MES/"PARA_ANEXAR").rglob("*.pdf"))),2)
    def test_arquiva_so_apos_anexo_confirmado(self):
        self.rodar()
        self.api.exp["1"][0]["tem_anexo"]=True
        self.rodar()
        self.assertEqual(len(list((self.root/MES/"PARA_ANEXAR").rglob("*.pdf"))),1)
        self.assertEqual(len(list((self.root/MES/"ARQUIVADOS").rglob("*.pdf"))),1)
    def test_pendencia_sem_quitacao(self):
        rows,_=self.rodar()
        self.assertEqual(rows[4]["estado"],"sem_fatura")
        self.assertFalse(list(self.root.rglob("*.txt")))
    def test_lote_adaptativo(self):
        self.rodar()
        self.assertGreaterEqual(self.s.mem.d["contadores"].get("autoajuste_lote",0),1)
        self.assertGreaterEqual(self.s.mem.d["lote"],1)
    def test_despesa_duplicada_nao_atribui(self):
        self.api.exp["1"].append(dict(self.api.exp["1"][0],id="outro"))
        rows,errs=self.rodar()
        self.assertEqual([r["estado"] for r in rows[:2]],["revisar","revisar"])
        self.assertEqual(self.api.tries["100001"],0)
    def test_sincroniza_vinculo_pendente_uma_vez(self):
        self.cfg["sincronizar_vinculos"]=True
        self.rodar(); self.rodar()
        self.assertEqual(len([c for c in self.api.calls if c[:2]==("POST","/api/matriculas/sincronizar")]),1)
    def test_desaparecimento_despesa_separa_copia(self):
        self.rodar()
        self.api.exp["1"]=[]
        rows,errs=self.rodar()
        self.assertTrue(errs)
        self.assertEqual(len(list((self.root/MES/"REVISAR").rglob("*.pdf"))),1)
        self.assertEqual(len(list((self.root/MES/"PARA_ANEXAR").rglob("*.pdf"))),1)
    def test_anexo_agora_incerto_separa_copia(self):
        self.rodar()
        self.api.exp["1"][0]["tem_anexo"]=None
        rows,errs=self.rodar()
        self.assertEqual(rows[0]["estado"],"anexo_incerto")
        self.assertEqual(len(list((self.root/MES/"REVISAR").rglob("*.pdf"))),1)
    def test_bloqueia_acao_nao_autorizada(self):
        api=API()
        with self.assertRaises(Bloqueio): api.post("/api/ciclo/resetar",{})
        with self.assertRaises(Bloqueio): api.get("https://fora.example")
    def test_limite_piloto(self):
        self.s.run(MES,limite=1)
        self.assertEqual(set(self.api.tries),{"100001"})
    def test_arquivo_alterado_nao_sobrescreve(self):
        rows,_=self.rodar()
        p=self.root/MES/rows[0]["arquivo"]
        p.write_bytes(b"alterado")
        rows,_=self.rodar()
        self.assertEqual(rows[0]["estado"],"revisar")
        self.assertEqual(p.read_bytes(),b"alterado")

if __name__=="__main__": unittest.main()
