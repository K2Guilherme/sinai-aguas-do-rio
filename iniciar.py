import json
import subprocess
import sys
from pathlib import Path
from threading import Thread
from time import sleep
from urllib import error, request
import webbrowser

HOST = '127.0.0.1'
PORTA = 8765
ORIGEM = f'http://{HOST}:{PORTA}'


if __name__ == '__main__':
    raiz = Path(__file__).resolve().parent
    python_local = raiz / '.venv' / 'Scripts' / 'python.exe'
    if python_local.is_file() and Path(sys.executable).resolve() != python_local.resolve():
        raise SystemExit(subprocess.call([str(python_local), str(raiz / 'iniciar.py')], cwd=raiz))

import uvicorn  # noqa: E402


def em_execucao() -> bool:
    try:
        req = request.Request(f'{ORIGEM}/api/captura', method='GET')
        with request.urlopen(req, timeout=1.0) as resp:
            if resp.status != 200:
                return False
            dados = json.loads(resp.read().decode('utf-8'))
            return isinstance(dados, dict) and 'disponivel' in dados
    except (error.URLError, OSError, ValueError):
        return False


def abrir_navegador() -> None:
    for _ in range(40):
        if em_execucao():
            webbrowser.open(ORIGEM)
            return
        sleep(0.25)


if __name__ == '__main__':
    if em_execucao():
        webbrowser.open(ORIGEM)
        raise SystemExit(0)
    print(f'Sinai Connect em {ORIGEM} - mantenha esta janela aberta enquanto usar o painel.')
    Thread(target=abrir_navegador, daemon=True).start()
    uvicorn.run('sinai.web:app', host=HOST, port=PORTA, access_log=False, proxy_headers=False)
