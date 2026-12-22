"""Teste de integração real do protocolo MCP, via stdio, sem disparar captura."""
import asyncio, sys, os
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    server=Path(__file__).with_name("mcp_server.py")
    params=StdioServerParameters(command=sys.executable,args=[str(server)],env=dict(os.environ,PYTHONUTF8="1"))
    async with stdio_client(params) as (read,write):
        async with ClientSession(read,write) as client:
            init=await client.initialize()
            print("MCP inicializado:",init.serverInfo.name,init.protocolVersion)
            listed=await client.list_tools()
            names={t.name for t in listed.tools}
            assert names=={"verificar_conexao","listar_condominios","planejar_ciclo","iniciar_captura_piloto",
                "iniciar_ciclo_completo","acompanhar_operacao","consultar_resultados"}
            # ID inexistente: exercita chamada real sem ler dados do ERP e sem iniciar job.
            result=await client.call_tool("acompanhar_operacao",{"operacao":"0"*32})
            assert not result.isError
            assert "Operação não encontrada" in str(result.structuredContent or result.content)
            invalid=await client.call_tool("iniciar_captura_piloto",{"mes":"2026-99","plano_id":"x","solicitacao":"x","limite":999})
            assert invalid.isError
            print("7 ferramentas descobertas; chamada RPC e validação de argumentos aprovadas.")
if __name__=="__main__": asyncio.run(main())
