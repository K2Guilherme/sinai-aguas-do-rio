import base64
import ctypes
import os
from ctypes import wintypes

_CRYPTPROTECT_UI_FORBIDDEN = 0x1
_PREFIXO_DPAPI = 'dpapi:'

if os.name == 'nt':

    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ('cbData', wintypes.DWORD),
            ('pbData', ctypes.POINTER(ctypes.c_ubyte)),
        ]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


def dpapi_disponivel() -> bool:
    """Informa se a proteção local Windows DPAPI está disponível."""
    return os.name == 'nt'


def _criar_blob(dados: bytes) -> tuple[_DataBlob, ctypes.Array]:
    buffer = (ctypes.c_ubyte * len(dados)).from_buffer_copy(dados)
    return _DataBlob(len(dados), buffer), buffer


def proteger_texto(texto: str) -> str:
    """Criptografa um segredo para o usuário atual do Windows usando DPAPI."""
    if not dpapi_disponivel():
        raise RuntimeError('DPAPI disponível apenas no Windows.')
    if not isinstance(texto, str) or not texto:
        raise ValueError('Informe um texto não vazio para proteger.')

    dados = texto.encode('utf-8')
    blob_in, _buf = _criar_blob(dados)
    blob_out = _DataBlob()
    if not _crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        'Sinai Connect',
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    ):
        raise ctypes.WinError()
    try:
        protegido = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        if blob_out.pbData:
            _kernel32.LocalFree(blob_out.pbData)
    return _PREFIXO_DPAPI + base64.b64encode(protegido).decode('ascii')


def desproteger_texto(valor: str) -> str | None:
    """Descriptografa um segredo protegido via DPAPI; retorna None se inválido."""
    if not dpapi_disponivel() or not isinstance(valor, str) or not valor.startswith(_PREFIXO_DPAPI):
        return None
    try:
        bruto = base64.b64decode(valor[len(_PREFIXO_DPAPI) :], validate=True)
    except ValueError:
        return None
    if not bruto:
        return None

    blob_in, _buf = _criar_blob(bruto)
    blob_out = _DataBlob()
    if not _crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    ):
        return None
    try:
        decifrado = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        if blob_out.pbData:
            _kernel32.LocalFree(blob_out.pbData)
    try:
        return decifrado.decode('utf-8')
    except UnicodeDecodeError:
        return None
