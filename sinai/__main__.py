import argparse
from datetime import datetime
from pathlib import Path

from sinai.arquivo import salvar_pdf
from sinai.diagnostico import diagnosticar


def main() -> None:
    parser = argparse.ArgumentParser(prog='Sinai Connect')
    comandos = parser.add_subparsers(dest='comando', required=True)
    comandos.add_parser('abrir', help='iniciar a interface local na porta 8765')
    captura = comandos.add_parser('diagnosticar', help='observar o fluxo do portal em uma sessão manual')
    captura.add_argument('--somente-login', action='store_true', help='abrir a listagem de faturas automaticamente após o login')
    carimbo = datetime.now().strftime('%Y-%m-%d_%H-%M-%S-%f')
    captura.add_argument('--saida', type=Path, default=Path('dados/diagnostico') / f'{carimbo}.jsonl')
    organizar = comandos.add_parser('organizar', help='validar e salvar um PDF já baixado')
    organizar.add_argument('pdf', type=Path)
    organizar.add_argument('--condominio', required=True)
    organizar.add_argument('--matricula', required=True)
    organizar.add_argument('--destino', type=Path, default=Path('dados/faturas'))
    args = parser.parse_args()

    try:
        if args.comando == 'abrir':
            import uvicorn

            uvicorn.run('sinai.web:app', host='127.0.0.1', port=8765, access_log=False)
        elif args.comando == 'diagnosticar':
            try:
                diagnosticar(args.saida, somente_login=args.somente_login)
            except ModuleNotFoundError as erro:
                if erro.name != 'playwright':
                    raise
                parser.exit(1, 'Instale as dependências de requirements-diagnostico.txt.\n')
            print(f'Relatório salvo em {args.saida}')
        else:
            print(salvar_pdf(args.pdf, args.destino, args.condominio, args.matricula))
    except (ValueError, OSError) as erro:
        parser.exit(1, f'{erro}\n')


if __name__ == '__main__':
    main()
