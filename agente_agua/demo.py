"""API e PDFs totalmente fictícios; não acessa a rede ou dados reais."""
from collections import Counter
from pathlib import Path
import argparse
import tempfile
import uuid
import pymupdf
from agente import Supervisor, DEFAULTS, local_parser, ApiErro

MES = "2026-12"
def pdf(mat, ref="12/2026", venc="20/12/2026"):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((60,60), "DOCUMENTO FICTICIO - TESTE DO AGENTE", fontsize=16)
        page.insert_text((60,100), "Aguas do Rio")
        page.insert_text((60,125), "Matricula: "+mat)
        page.insert_text((60,150), "Referencia: "+ref)
        page.insert_text((60,175), "Vencimento: "+venc)
        return doc.tobytes()

class FakeAPI:
    def __init__(self):
        self.condos = [{"id":str(i),"nome":f"Condomínio fictício {i:02}"} for i in range(1,9)]
        self.mats = [{"matricula":str(100000+i),"condominio":c["nome"],"id_condominio":c["id"]}
                     for i,c in enumerate(self.condos,1) if i!=6]
        self.exp = {}
        for i in range(1,9):
            self.exp[str(i)]=[dict(id=str(3000+i),eh_agua=True,matriculas=[str(100000+i)],
                                   competencia=MES,vencimento=MES+"-20",valor="100.00",
                                   tem_anexo=True if i==3 else None if i==4 else False)]
        self.job=None; self.calls=[]; self.tries=Counter(); self.files={}
        self.auth=True; self.fail_post=False; self.fail_get=False; self.busy=False
    def get(self,path,**p):
        self.calls.append(("GET",path,p))
        if path=="/api/superlogica/status": return {"configurado":True}
        if path=="/api/superlogica/condominios": return self.condos
        if path=="/api/matriculas": return self.mats
        if path=="/api/superlogica/despesas":
            if self.fail_get: raise ApiErro(503,"simulação de indisponibilidade")
            return dict(despesas=self.exp.get(str(p["condominio"]),[]),tem_proxima=False)
        if path=="/api/matriculas/sincronizacao": return {"ativo":False,"resultado":{}}
        if path=="/api/captura": return {"sessao_aberta":True,"autenticado":self.auth}
        if path=="/api/buscas/atual": return self.job
        raise AssertionError(path)
    def post(self,path,data):
        self.calls.append(("POST",path,data))
        if path=="/api/matriculas/sincronizar": return {"ativo":True}
        assert path=="/api/buscas",path
        if self.fail_post: raise ApiErro(0,"resposta de início perdida")
        items=[]; jid=uuid.uuid4().hex
        for m in data["matriculas"]:
            self.tries[m]+=1
            i=int(m)-100000
            item=dict(matricula=m,estado="salvo",mensagem="PDF salvo.",arquivos=["fatura.pdf"])
            payload=pdf(m)
            if i==2 and self.tries[m]==1:
                item.update(estado="pendente",mensagem="A Agência Virtual não respondeu durante a consulta.",arquivos=[])
            elif i==5:
                item.update(estado="em_dia",mensagem="Sem faturas no período.",arquivos=[])
            elif i==7:
                payload=pdf("999999")
            elif i==8:
                payload=pdf(m,ref="01/2027",venc="20/01/2027")
            self.files[(jid,m,0)]=payload
            items.append(item)
        self.job=dict(id=jid,ativo=False,itens=items)
        return {"id":jid}
    def pdf(self,jid,m,i): return self.files[(jid,m,i)]

def run_demo(out):
    api=FakeAPI()
    s=Supervisor(api,out,DEFAULTS,local_parser(),sleep=lambda _:None)
    rows,erros=s.run(MES,limite=None,demo=True)
    print("SIMULAÇÃO:",dict(Counter(r["estado"] for r in rows)),"avisos",erros)
    return rows,erros

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--saida",type=Path,default=Path(__file__).parent/"demonstracao")
    a=p.parse_args()
    if (a.saida/"estado.json").exists():
        a.saida=a.saida/uuid.uuid4().hex[:8]
    run_demo(a.saida)
    print("Relatório:",a.saida/MES/"RELATORIO.html")
