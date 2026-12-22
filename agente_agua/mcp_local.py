"""Controles exclusivos do operador, nunca expostos como ferramentas MCP."""
import argparse,json
from ponte_mcp import Bridge,save,now
from agente import Bloqueio,trava

def main():
    p=argparse.ArgumentParser()
    p.add_argument("acao",choices=["status","liberar-piloto","bloquear-capturas","liberar-completo","reconciliar"])
    p.add_argument("--operacao")
    a=p.parse_args(); b=Bridge()
    if a.acao=="status":
        print(json.dumps(b.health(),ensure_ascii=False,indent=2)); return
    if a.acao=="reconciliar":
        if not a.operacao: p.error("Informe --operacao ID")
        if input("Confirme que inspecionou o painel e encerrou o executor interrompido. Digite RECONCILIAR: ")!="RECONCILIAR": return
        with trava(b.jobs/"dispatch.lock"),trava(b.out/"agente.lock"):
            cur=b.api.get("/api/buscas/atual")
            if cur and cur.get("ativo"): raise Bloqueio("Ainda há busca em andamento. Aguarde.")
            j=b.get(a.operacao)
            if j["estado"] not in {"pendente","executando"}: raise Bloqueio("Operação já finalizada.")
            j.update(estado="atencao",atualizado=now(),mensagem="Reconciliada manualmente. Memória de captura preservada.")
            save(b.path(j["id"]),j)
            print("Operação liberada. A memória de captura foi preservada; confira antes de prosseguir.")
        return
    settings=b.policy()
    if a.acao=="liberar-piloto":
        if input("Permitir capturas de 1 a 3 matrículas por operação? Digite PILOTO: ")!="PILOTO": return
        settings["permitir_piloto"]=True
    elif a.acao=="liberar-completo":
        if input("Permitir todos os condomínios elegíveis quando o agente solicitar? Digite COMPLETO: ")!="COMPLETO": return
        settings["permitir_ciclo_completo"]=True
    else:
        settings["permitir_piloto"]=settings["permitir_ciclo_completo"]=False
    save(b.base/"permissoes_mcp.json",settings)
    print(json.dumps(settings,ensure_ascii=False,indent=2))
    print("Permissões atualizadas. Não cancelam uma busca já iniciada.")
if __name__=="__main__":
    try: main()
    except Bloqueio as e: raise SystemExit(str(e))
