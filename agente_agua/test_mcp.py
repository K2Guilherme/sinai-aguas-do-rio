import os, sys, tempfile, unittest
from pathlib import Path
from agente import Bloqueio, local_parser
from demo import FakeAPI, MES
from ponte_mcp import Bridge, save

class BridgeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name); self.api=FakeAPI(); self.started=[]
        self.b=Bridge(self.base,self.api,self.started.append)
    def plan(self,condo=None):
        j=self.b.enqueue("planejar",MES,condo,None,"solicita-plano1")
        self.b.execute(j["id"]); return self.b.get(j["id"])
    def enable(self,**args):
        save(self.base/"permissoes_mcp.json",args)
    def pilot(self,plan,request="captura-piloto1",limit=1):
        return self.b.enqueue("piloto",MES,plan["condominio"],limit,request,plan["id"])
    def test_read_plan_no_post_and_redaction(self):
        p=self.plan(); self.assertEqual(p["estado"],"concluido")
        self.assertEqual(p["contagens"]["buscar"],5)
        self.assertFalse(any(c[0]=="POST" for c in self.api.calls))
        self.assertIn("matricula_final",p["itens"][0])
        self.assertNotIn("valor",p["itens"][0]); self.assertNotIn("matricula",p["itens"][0])
        self.assertTrue((self.base/p["relatorio_local"].removeprefix("agente_agua/")).exists())
    def test_double_request_and_concurrency(self):
        a=self.b.enqueue("planejar",MES,None,None,"chave1234")
        self.assertEqual(a,self.b.enqueue("planejar",MES,None,None,"chave1234"))
        self.assertEqual(len(self.started),1)
        with self.assertRaises(Bloqueio): self.b.enqueue("planejar",MES,"1",None,"chave1234")
        with self.assertRaises(Bloqueio): self.b.enqueue("planejar",MES,None,None,"nova12345")
    def test_disabled_by_default(self):
        p=self.plan()
        with self.assertRaises(Bloqueio): self.pilot(p)
    def test_pilot_real_flow_fake(self):
        p=self.plan("1"); self.enable(permitir_piloto=True)
        j=self.pilot(p); self.b.execute(j["id"],local_parser(),lambda _:None)
        j=self.b.get(j["id"]); self.assertEqual(j["contagens"],{"pronto":1})
        self.assertEqual(len(list((self.b.out/MES/"PARA_ANEXAR").rglob("*.pdf"))),1)
        self.assertFalse(any(c[:2]==("POST","/api/matriculas/sincronizar") for c in self.api.calls))
    def test_plan_filter_mismatch(self):
        p=self.plan("1"); self.enable(permitir_piloto=True)
        with self.assertRaises(Bloqueio): self.b.enqueue("piloto",MES,"2",1,"captura-piloto1",p["id"])
    def test_permission_revoked_after_dispatch(self):
        p=self.plan("1"); self.enable(permitir_piloto=True)
        j=self.pilot(p); self.enable(permitir_piloto=False)
        self.b.execute(j["id"],local_parser())
        self.assertEqual(self.b.get(j["id"])["estado"],"atencao")
        self.assertFalse(any(c[0]=="POST" for c in self.api.calls))
    def test_complete_independent(self):
        p=self.plan(); self.enable(permitir_piloto=True)
        with self.assertRaises(Bloqueio): self.b.enqueue("completo",MES,None,None,"captura-completa",p["id"])
    def test_incomplete_plan_blocks_capture(self):
        self.api.fail_get=True; p=self.plan(); self.enable(permitir_piloto=True)
        self.assertEqual(p["estado"],"atencao")
        with self.assertRaises(Bloqueio): self.pilot(p)
    def test_invalid_input(self):
        with self.assertRaises(Bloqueio): self.b.get("../estado")
        with self.assertRaises(Bloqueio): self.b.enqueue("planejar",MES,"x",None,"chave1234")
        with self.assertRaises(Bloqueio): self.b.enqueue("planejar","2026-99",None,None,"chave1234")
    def test_no_credentials_in_health(self):
        r=self.b.health(); self.assertTrue(r["superlogica_configurado"])
        self.assertEqual(r["operacoes_ativas"],[])
        self.assertEqual(set(r),{"ponte","versao","permitir_piloto","permitir_ciclo_completo","sincronizar_vinculos",
            "superlogica_configurado","busca_em_andamento","sinai_connect","operacoes_ativas"})
    def test_launch_failure(self):
        def fail(_): raise OSError("segredo")
        self.b.launch=fail
        r=self.b.enqueue("planejar",MES,None,None,"chave1234")
        self.assertEqual(r["estado"],"falhou"); self.assertNotIn("segredo",str(r))
    def test_worker_does_not_reexecute_completed(self):
        p=self.plan(); n=len(self.api.calls)
        self.b.execute(p["id"]); self.assertEqual(len(self.api.calls),n)

if __name__=="__main__": unittest.main()
