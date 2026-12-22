import os
import shutil
import subprocess
from datetime import date
from pathlib import Path
from time import monotonic, sleep

from sinai.arquivo import salvar_pdf
from sinai.faturas import (
    MAX_BYTES,
    alvo_referencias_e_vencimentos,
    fatura_corresponde_alvo,
    ler_pdf,
    referencias_permitidas,
)
from sinai.sessao_portal import (
    CapturaPendente,
    SemFaturas,
    mensagem_sem_faturas,
    playwright_disponivel,
    sessao_portal,
)


MENSAGENS = {
    'ABA_PORTAL': 'A aba da Agência Virtual não foi localizada no Edge.',
    'ABAS_PORTAL': 'Há mais de uma aba da Agência Virtual. Deixe aberta apenas a sessão que será usada.',
    'DOCUMENTO_PORTAL': 'A aba foi localizada, mas o conteúdo da Agência Virtual ainda não está acessível.',
    'FOCO_PORTAL': 'O Edge não ficou em primeiro plano. Deixe a Agência Virtual visível durante a seleção.',
    'LOGIN_NECESSARIO': 'Entre na sua conta diretamente na Agência Virtual e tente novamente.',
    'PAGINA_FATURAS': 'O portal não abriu a página de segunda via nesta sessão.',
    'CONTROLE_TROCA': 'O controle de troca de matrícula não foi localizado no portal.',
    'MATRICULA_NAO_LISTADA': 'O número cadastrado não foi encontrado entre as matrículas desta sessão.',
    'MATRICULA_AMBIGUA': 'O portal mostrou mais de uma opção para a matrícula. Nenhuma fatura foi baixada.',
    'MATRICULA_NAO_CONFIRMADA': 'O portal não confirmou a matrícula ativa. Nenhuma fatura foi baixada.',
    'OPCAO_ENCOBERTA': 'A opção está encoberta. Deixe a aba do portal visível e tente novamente.',
    'FATURA_NAO_LOCALIZADA': 'O portal não exibiu uma segunda via nem confirmou a ausência de faturas.',
    'PORTAL_INACESSIVEL': 'Não foi possível controlar a aba do portal nesta sessão do Windows.',
}


def _edge_windows_disponivel() -> bool:
    return os.name == 'nt' and bool(shutil.which('powershell.exe'))


def disponivel() -> bool:
    return playwright_disponivel() or _edge_windows_disponivel()


def pasta_downloads() -> Path:
    if pasta := os.getenv('SINAI_DOWNLOADS'):
        return Path(pasta)
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders') as chave:
            pasta, _ = winreg.QueryValueEx(chave, '{374DE290-123F-4565-9164-39C4925E467B}')
        return Path(os.path.expandvars(pasta))
    except OSError:
        return Path.home() / 'Downloads'


def pdfs(pasta: Path) -> dict[Path, tuple[int, int, int]]:
    arquivos = {}
    for arquivo in pasta.glob('*.pdf'):
        try:
            info = arquivo.stat()
        except OSError:
            continue
        if arquivo.is_file() and not arquivo.is_symlink():
            arquivos[arquivo] = (info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return arquivos


def capturar_fatura(
    matricula: str,
    condominio: str,
    destino: Path,
    *,
    hoje: date | None = None,
    alvo: dict | None = None,
    sessao=None,
) -> list[Path]:
    sessao_alvo = sessao if sessao is not None else sessao_portal
    if sessao is not None or playwright_disponivel() or sessao_alvo.estado()['sessao_aberta']:
        return sessao_alvo.capturar(matricula, condominio, destino, hoje=hoje, alvo=alvo)
    if not _edge_windows_disponivel():
        raise CapturaPendente('A captura pela sessão do Edge exige Windows.')
    pasta = pasta_downloads()
    if not pasta.is_dir():
        raise CapturaPendente('A pasta de downloads do Edge não foi localizada.')
    anteriores = pdfs(pasta)
    script = Path(__file__).with_name('portal-edge.ps1')
    try:
        processo = subprocess.run(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(script), '-Matricula', matricula],
            capture_output=True, text=True, encoding='ascii', errors='replace', timeout=55,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as erro:
        raise CapturaPendente('A Agência Virtual não respondeu à captura dentro do prazo.') from erro
    eventos = processo.stdout.splitlines()
    codigo = eventos[-1].strip() if eventos else ''
    if codigo == 'SEM_FATURAS':
        raise SemFaturas('Sem faturas em aberto.')
    if processo.returncode or codigo != 'DOWNLOAD_SOLICITADO':
        raise CapturaPendente(MENSAGENS.get(codigo, MENSAGENS['PORTAL_INACESSIVEL']))

    limite = monotonic() + 25
    novos_nao_confirmados = False
    examinados = set()
    while monotonic() < limite:
        for arquivo, estado in pdfs(pasta).items():
            if anteriores.get(arquivo) == estado or (arquivo, estado) in examinados:
                continue
            if not 0 < estado[0] <= MAX_BYTES:
                continue
            try:
                with arquivo.open('rb') as entrada:
                    leitura = ler_pdf(entrada.read(MAX_BYTES + 1))
            except (ValueError, OSError):
                continue
            examinados.add((arquivo, estado))
            if leitura.concessionaria_identificada and leitura.matriculas == {matricula}:
                permitidas = referencias_permitidas(hoje)
                alvo_refs, alvo_vencs = alvo_referencias_e_vencimentos(alvo, hoje=hoje)
                if not fatura_corresponde_alvo(
                    leitura, alvo_refs, alvo_vencs, set(permitidas), hoje=hoje or date.today(),
                ):
                    raise SemFaturas(mensagem_sem_faturas(alvo, permitidas))
                return [salvar_pdf(arquivo, destino, condominio, matricula)]
            novos_nao_confirmados = True
        sleep(0.5)
    if novos_nao_confirmados:
        raise CapturaPendente('Houve um PDF novo, mas ele não confirmou a matrícula. O arquivo permanece em Downloads.')
    raise CapturaPendente('O portal não entregou um PDF identificável na pasta de downloads.')
