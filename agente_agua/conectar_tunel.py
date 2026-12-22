"""Inicializa e mantém o cliente oficial OpenAI. Chave digitada localmente, sem arquivo."""
import getpass, os, re, shutil, subprocess, sys
from pathlib import Path

HERE=Path(__file__).resolve().parent
PROFILE="bob-agua-sinai"
def call(args,env=None):
    print("Executando:",args[1],flush=True)
    subprocess.run(args,cwd=HERE,env=env,check=True)
def main():
    if os.name!="nt": raise SystemExit("Este instalador foi preparado para Windows.")
    python=HERE/".venv-mcp"/"Scripts"/"python.exe"
    if not python.is_file(): raise SystemExit("Execute primeiro 05_INSTALAR_MCP.cmd.")
    cli=HERE/"tunnel-client.exe"
    if not cli.is_file():
        found=shutil.which("tunnel-client") or shutil.which("tunnel-client.exe")
        if not found:
            raise SystemExit("Baixe o cliente oficial em https://github.com/openai/tunnel-client/releases/latest e coloque tunnel-client.exe nesta pasta.")
        cli=Path(found)
    cli=str(cli)
    env={k:v for k,v in os.environ.items() if k.upper() not in {"CONTROL_PLANE_API_KEY","OPENAI_API_KEY","OPENAI_ADMIN_KEY"}}
    # Evita barras invertidas interpretadas como escapes pelo parser de comando stdio.
    command=f'"{python.as_posix()}" "{(HERE/"mcp_server.py").as_posix()}"'
    mode=input("Digite 1 para configurar novo perfil, 2 para iniciar perfil existente [1]: ").strip() or "1"
    if mode=="1":
        tid=input("Tunnel ID (obtido em platform.openai.com/settings/organization/tunnels): ").strip()
        if not re.fullmatch(r"tunnel_(?:[a-z0-9]{4}_)?[a-z0-9]{32}",tid):
            raise SystemExit("Tunnel ID inválido. Copie o ID completo da plataforma.")
        call([cli,"init","--sample","sample_mcp_stdio_local","--profile",PROFILE,
              "--tunnel-id",tid,"--mcp-command",command],env)
    elif mode!="2": raise SystemExit("Opção inválida.")
    secret=getpass.getpass("Chave de execução do túnel (não aparece na tela): ").strip()
    if not secret: raise SystemExit("Chave não informada.")
    env["CONTROL_PLANE_API_KEY"]=secret
    del secret
    try:
        call([cli,"doctor","--profile",PROFILE,"--explain"],env)
        print("Deixe esta janela aberta. Ctrl+C encerra o túnel.",flush=True)
        call([cli,"run","--profile",PROFILE],env)
    finally: env.pop("CONTROL_PLANE_API_KEY",None)
if __name__=="__main__":
    try: main()
    except KeyboardInterrupt: print("\nTúnel encerrado. O Sinai Connect permanece independente.")
    except subprocess.CalledProcessError as e: raise SystemExit(f"Cliente oficial retornou código {e.returncode}. Confira as mensagens anteriores.")
