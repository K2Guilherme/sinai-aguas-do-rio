"""Instala somente os arquivos Bob Água em um projeto Sinai Connect existente."""
from __future__ import annotations
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKAGE = (
    "01_TESTAR.cmd", "02_PLANEJAR.cmd", "03_TESTE_REAL.cmd", "04_AUTOMATICO.cmd",
    "05_INSTALAR_MCP.cmd", "06_CONECTAR_TUNEL.cmd", "07_LIBERAR_PILOTO.cmd",
    "08_BLOQUEAR_CAPTURAS.cmd", "09_STATUS_MCP.cmd", "INSTRUCOES_AGENTE_MCP.txt",
    "LEIA_PRIMEIRO_MCP.md", "README.md", "agente.py", "conectar_tunel.py",
    "config.json", "demo.py", "instalar_bob_agua.py", "mcp_local.py", "mcp_server.py",
    "mcp_worker.py", "ponte_mcp.py", "requirements-mcp.txt", "test_agente.py",
    "test_mcp.py", "test_transporte_mcp.py"
)

def is_project(path: Path) -> bool:
    return all((path / item).is_file() for item in
               ("iniciar.py", "sinai/faturas.py", "sinai/web.py"))

def candidates(src: Path, home: Path):
    paths = [*list(src.resolve().parents)[:5], home/"Pictures"/"Projeto fatura AGUA",
             home/"OneDrive"/"Pictures"/"Projeto fatura AGUA"]
    result = []
    for p in paths:
        if is_project(p) and p.resolve() not in result:
            result.append(p.resolve())
    return result

def select_project(src: Path):
    found = candidates(src, Path.home())
    if len(found) == 1:
        p = found[0]
        print(f"Projeto encontrado: {p}")
        if input("Instalar neste projeto? [S/n]: ").strip().lower() in ("","s","sim"):
            return p
    elif found:
        print("Projetos encontrados:")
        for i, p in enumerate(found,1): print(f"  {i}. {p}")
        ans = input("Digite o número ou Enter para informar outra pasta: ").strip()
        if ans.isdigit() and 1 <= int(ans) <= len(found): return found[int(ans)-1]
    raw = input("Cole o caminho da pasta ORIGINAL Projeto fatura AGUA (sem agente_agua): ").strip().strip('"')
    if not raw: raise RuntimeError("Nenhuma pasta selecionada.")
    p = Path(raw).expanduser().resolve()
    if not is_project(p): raise RuntimeError("Pasta inválida: iniciar.py, sinai/faturas.py ou sinai/web.py não encontrados.")
    return p

def install_files(src: Path, project: Path):
    target = project/"agente_agua"
    # Não segue atalhos de pasta para outro projeto.
    if target.exists() and target.resolve() != target:
        raise RuntimeError("Pasta agente_agua é um link ou aponta para outro local.")
    for name in PACKAGE:
        if not (src/name).is_file():
            raise RuntimeError(f"Pacote incompleto: {name}. Extraia o ZIP inteiro antes de executar.")
    if target.resolve() == src.resolve():
        return target, None
    target.mkdir(exist_ok=True)
    backup = None
    for name in PACKAGE:
        dest = target/name
        if dest.is_symlink(): raise RuntimeError(f"Arquivo de destino é link: {name}.")
        if dest.exists():
            if name == "config.json": continue
            if not dest.is_file(): raise RuntimeError(f"Destino não é um arquivo: {name}.")
            if dest.read_bytes() == (src/name).read_bytes(): continue
            if backup is None:
                backup = target/("backup_instalacao_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
                backup.mkdir()
            shutil.copy2(dest,backup/name)
        shutil.copy2(src/name,dest)
    return target, backup

def run(args, cwd):
    subprocess.run([str(x) for x in args], cwd=cwd, check=True)

def main():
    print("=== Bob Água — instalador MCP v0.3 ===")
    print("Não altera o código, o banco nem as credenciais do Sinai Connect.")
    if sys.version_info < (3,10): raise RuntimeError("É necessário Python 3.10 ou superior.")
    project = select_project(HERE)
    target, backup = install_files(HERE, project)
    print("Agente:", target)
    if backup: print("Backup dos arquivos anteriores do agente:", backup)
    venv = target/".venv-mcp"
    py = venv/"Scripts"/"python.exe" if os.name=="nt" else venv/"bin"/"python"
    if not py.is_file():
        run([sys.executable,"-m","venv",venv],target)
    print("Instalando dependências no ambiente isolado (MCP e leitor de PDF)...")
    run([py,"-m","pip","install","-r",target/"requirements-mcp.txt"], target)
    print("Executando os testes com dados fictícios...")
    run([py,"-m","unittest","discover","-s",target,"-p","test_agente.py","-v"],target)
    run([py,"-m","unittest","discover","-s",target,"-p","test_mcp.py","-v"],target)
    run([py,target/"test_transporte_mcp.py"],target)
    print("Testes concluídos. Consultando status do Sinai Connect (somente leitura)...")
    run([py,target/"mcp_local.py","status"],target)
    print(f"\nINSTALAÇÃO CONCLUÍDA: {target}")
    print("Continue pela pasta indicada acima. A captura real permanece desabilitada por padrão.")
    print("Não execute os arquivos do ZIP em Downloads depois de instalar.")
if __name__ == "__main__":
    try: main()
    except (RuntimeError,OSError,subprocess.CalledProcessError,KeyboardInterrupt) as e:
        print(f"\nInstalação não concluída: {e}",file=sys.stderr)
        sys.exit(1)
