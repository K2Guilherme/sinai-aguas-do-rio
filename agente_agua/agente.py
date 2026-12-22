"""Agente local sobre a API do Sinai Connect. Não escreve no Superlógica."""
from __future__ import annotations

import argparse
import calendar
import csv
import hashlib
import html
import io
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, quote
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler, Request

BASE = "http://127.0.0.1:8765"
HERE = Path(__file__).resolve().parent
MAX_PDF = 15 * 1024 * 1024
MAT = re.compile(r"^[0-9]{3,15}$")
JOB = re.compile(r"^[a-fA-F0-9]{32}$")
DEFAULTS = dict(intervalo_min=60, lote_inicial=3, lote_max=5, espera_job_seg=1800,
                consulta_seg=5, cooldown_h=4, abrir_portal=True, sincronizar_vinculos=True)

class Bloqueio(Exception):
    """Interrupção segura; não representa sucesso."""

class ApiErro(Bloqueio):
    def __init__(self, code, detail):
        super().__init__(f"API local {code}: {detail}")
        self.code = code

class SemRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

class API:
    """Somente loopback. Não segue redirects, proxies ou envia credenciais."""
    GET = {"/api/superlogica/status", "/api/superlogica/condominios",
           "/api/superlogica/despesas", "/api/matriculas", "/api/captura",
           "/api/buscas/atual", "/api/matriculas/sincronizacao"}
    POST = {"/api/buscas", "/api/portal/abrir", "/api/portal/esconder", "/api/matriculas/sincronizar"}
    def __init__(self):
        self.opener = build_opener(ProxyHandler({}), SemRedirect())
    def _request(self, path, params=None, data=None, binary=False):
        method = "GET" if data is None else "POST"
        pdf = re.fullmatch(r"/api/buscas/[a-fA-F0-9]{32}/[0-9]{3,15}/pdf", path)
        if not ((method == "GET" and path in self.GET) or
                (method == "POST" and path in self.POST) or
                (method == "GET" and binary and pdf)):
            raise Bloqueio("Operação fora da lista autorizada.")
        url = BASE + path + ("?" + urlencode(params) if params else "")
        req = Request(url, method=method, data=json.dumps(data).encode() if data is not None else None,
                      headers={"Accept": "application/pdf" if binary else "application/json",
                               "Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=35) as resp:
                payload = resp.read(MAX_PDF + 1)
                if len(payload) > MAX_PDF:
                    raise Bloqueio("Resposta acima do limite de segurança.")
                return payload if binary else json.loads(payload)
        except HTTPError as e:
            # Mensagens do servidor são dados; nunca são executadas como instruções.
            raise ApiErro(e.code, "requisição recusada ou indisponível") from None
        except (URLError, OSError, TimeoutError, ValueError) as e:
            raise ApiErro(0, "sem resposta válida; verifique o Sinai Connect") from None
    def get(self, path, **params):
        return self._request(path, params)
    def post(self, path, data):
        return self._request(path, data=data)
    def pdf(self, job, mat, index):
        return self._request(f"/api/buscas/{job}/{mat}/pdf", {"indice": index}, binary=True)

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def atomico(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(data); f.flush(); os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if temp and temp.exists():
            temp.unlink()

def digest(data):
    return hashlib.sha256(data).hexdigest()

def normal(s):
    return "".join(c for c in unicodedata.normalize("NFKD", str(s)) if not unicodedata.combining(c)).lower()

def nome_seguro(s):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(s)).strip(" .")[:45].strip(" .")
    if not s or re.match(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", s, re.I):
        s = "Condominio_" + s
    return s

def mes_periodo(mes):
    if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", mes):
        raise Bloqueio("Mês inválido. Use AAAA-MM.")
    a, m = map(int, mes.split("-"))
    return f"{mes}-01", f"{mes}-{calendar.monthrange(a,m)[1]:02}"

def local_parser():
    raiz = Path(os.environ.get("SINAI_PROJETO", str(HERE.parent))).resolve()
    sys.path.insert(0, str(raiz))
    try:
        from sinai.faturas import ler_pdf
    except ImportError:
        raise Bloqueio("Instale esta pasta dentro do projeto e execute com o Python do ambiente Bob Água.") from None
    return ler_pdf

@contextmanager
def trava(path):
    """Trava do processo: liberada automaticamente se o processo morrer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as f:
        f.seek(0, 2)
        if f.tell() == 0: f.write(b"0"); f.flush()
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Bloqueio("Outra instância do agente está em execução.") from None
        try:
            yield
        finally:
            f.seek(0)
            if os.name == "nt":
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)

class Memoria:
    def __init__(self, path, cfg):
        self.path, self.cfg = path, cfg
        self.d = dict(versao=1, ativo=None, resultados={}, lote=cfg["lote_inicial"],
                      bons=0, eventos=[], contadores={})
        if path.exists():
            try:
                self.d = json.loads(path.read_text(encoding="utf-8"))
                if self.d.get("versao") != 1 or not isinstance(self.d["resultados"], dict):
                    raise ValueError
            except (OSError, ValueError, KeyError, TypeError):
                raise Bloqueio("Memória inválida. Preserve o arquivo e revise antes de continuar.") from None
    def salvar(self):
        atomico(self.path, json.dumps(self.d, ensure_ascii=False, indent=2).encode())
    def evento(self, tipo, detalhe):
        self.d["eventos"].append(dict(quando=now(), tipo=tipo, detalhe=detalhe))
        self.d["eventos"] = self.d["eventos"][-200:]
        self.d["contadores"][tipo] = self.d["contadores"].get(tipo, 0) + 1
        self.salvar()
    def adaptar(self, ruim):
        antigo = int(self.d["lote"])
        if ruim:
            self.d["lote"] = max(1, antigo // 2); self.d["bons"] = 0
        else:
            self.d["bons"] += 1
            if self.d["bons"] >= 3:
                self.d["lote"] = min(antigo + 1, self.cfg["lote_max"])
                self.d["bons"] = 0
        if antigo != self.d["lote"]:
            self.evento("autoajuste_lote", f"Lote {antigo} → {self.d['lote']}")
        else:
            self.salvar()

def planejar(api, mes, filtro=None):
    """Usa despesas completas paginadas, não a lista truncada do filtro sem anexo."""
    ini, fim = mes_periodo(mes)
    if api.get("/api/superlogica/status").get("configurado") is not True:
        raise Bloqueio("Conecte o Superlógica no Sinai Connect.")
    condos = api.get("/api/superlogica/condominios")
    cadastradas = api.get("/api/matriculas")
    if not isinstance(condos, list) or not isinstance(cadastradas, list):
        raise Bloqueio("Resposta de cadastro não reconhecida.")
    local = {str(x["matricula"]):x for x in cadastradas}
    por_cond = defaultdict(list)
    for m, v in local.items():
        if MAT.fullmatch(m) and v.get("id_condominio"):
            por_cond[str(v["id_condominio"])].append(m)
    rows, metas, erros = [], {}, []
    for c in condos:
        cid, nome = str(c["id"]), str(c["nome"])
        if filtro and cid != str(filtro): continue
        metas[cid] = nome
        vistos = set()
        for pagina in range(1, 101):
            try:
                resp = api.get("/api/superlogica/despesas", condominio=cid, inicio=ini, fim=fim, pagina=pagina)
            except ApiErro as e:
                erros.append(f"{nome}: consulta interrompida ({e.code}).")
                # Falha de autenticação, limite, rede etc.: evite novas chamadas em lote.
                return rows, erros
            despesas = resp["despesas"]
            if not isinstance(despesas, list): raise Bloqueio("Despesas em formato inesperado.")
            ids = {str(d["id"]) for d in despesas if d.get("id")}
            if despesas and ids and ids.issubset(vistos):
                erros.append(f"{nome}: paginação repetida; consulta incompleta."); break
            for d in despesas:
                if d.get("eh_agua") is not True: continue
                did = str(d.get("id") or "")
                if did and did in vistos: continue
                if did: vistos.add(did)
                mats = sorted({str(x) for x in d.get("matriculas", [])})
                m = mats[0] if len(mats) == 1 else (por_cond[cid][0] if not mats and len(por_cond[cid]) == 1 else "")
                comp = d.get("competencia")
                comp = str(comp)[:7] if comp else ""
                if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", comp): comp = ""
                venc = str(d.get("vencimento") or "")
                row = dict(chave=f"{mes}:{cid}:{did or 'sem-id-'+str(len(rows))}", id_despesa=did,
                           id_condominio=cid, condominio=nome, matricula=m, competencia=comp,
                           vencimento=venc, valor=str(d.get("valor") or ""), estado="buscar",
                           detalhe="Despesa sem anexo confirmado; aguardando captura.", arquivo="")
                if d.get("tem_anexo") is True:
                    row.update(estado="ja_anexado", detalhe="API do Superlógica indica anexo existente.")
                elif d.get("tem_anexo") is not False:
                    row.update(estado="anexo_incerto", detalhe="API não confirma a presença ou ausência de anexo.")
                elif not did or not MAT.fullmatch(m) or str(local.get(m,{}).get("id_condominio") or "") != cid:
                    row.update(estado="vinculo_pendente", detalhe="Matrícula não vinculada de forma inequívoca no cadastro local.")
                elif len(mats) > 1:
                    row.update(estado="vinculo_pendente", detalhe="Mais de uma matrícula na mesma despesa.")
                elif not (ini <= venc <= fim and re.fullmatch(r"\d{4}-\d{2}-\d{2}", venc)):
                    row.update(estado="revisar", detalhe="Data de vencimento não confirmada no mês solicitado.")
                rows.append(row)
            vistos.update(ids)
            if not resp.get("tem_proxima"): break
        else:
            erros.append(f"{nome}: limite de paginação alcançado.")
    if filtro and str(filtro) not in metas:
        erros.append("Condomínio selecionado não localizado.")
    # Uma única segunda via não pode ser atribuída automaticamente a duas despesas.
    grupos = defaultdict(list)
    for r in rows:
        if r["estado"] == "buscar":
            grupos[(r["id_condominio"], r["matricula"], r["vencimento"])].append(r)
    for grupo in grupos.values():
        if len(grupo) > 1:
            for r in grupo:
                r.update(estado="revisar", detalhe="Mais de uma despesa com mesma matrícula e vencimento.")
    return rows, erros

def classificar(item):
    msg = normal(item.get("mensagem", ""))
    if ("login" in msg or "autentic" in msg or "entre na sua conta" in msg):
        return "login"
    if item.get("estado") == "em_dia":
        # A versão atual do coletor conflita 'sem faturas no período' com 'em dia'.
        # e admite confirmação visual por IA. Nunca emitimos quitação automática.
        return "sem_fatura"
    if ("divergencia" in msg or "vencid" in msg and "atraso" in msg or "mais de uma" in msg):
        return "revisar"
    if item.get("estado") == "salvo":
        return "salvo"
    if any(t in msg for t in ("nao respondeu", "tempo", "carreg", "portal nao exibiu", "erro inesperado", "inacessivel")):
        return "transitorio"
    return "pendente"

def csv_seguro(v):
    s = str(v or "")
    return "'" + s if s.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")) else s

def relatorio(ciclo, rows, erros, mem, *, plano=False, demo=False):
    prefix = "PLANO" if plano else "RELATORIO"
    campos = ["estado","condominio","id_condominio","id_despesa","matricula","competencia","vencimento","valor","detalhe","arquivo"]
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(campos)
    for r in rows: w.writerow([csv_seguro(r.get(c)) for c in campos])
    atomico(ciclo / f"{prefix}.csv", buf.getvalue().encode("utf-8-sig"))
    esc = lambda x: html.escape(str(x or ""))
    counts = Counter(r["estado"] for r in rows)
    labels = dict(pronto="PDF validado para revisão/anexo", ja_anexado="Já anexado", buscar="A buscar",
                  sem_fatura="Sem PDF localizado — conferir", anexo_incerto="Anexo não confirmado",
                  vinculo_pendente="Vínculo pendente", revisar="Revisão necessária", pendente="Pendente",
                  transitorio="Falha temporária", login="Login necessário", adiado="Adiado / limite do piloto",
                  ocupado="Sinai Connect ocupado")
    title = ("SIMULAÇÃO — " if demo else "") + ("Plano de captura" if plano else "Relatório de captura")
    cards = "".join(f"<article><strong>{n}</strong><span>{esc(labels.get(s,s))}</span></article>" for s,n in sorted(counts.items()))
    alerts = "".join(f"<li>{esc(e)}</li>" for e in erros)
    tbody = "".join("<tr>" + "".join(f"<td>{esc(labels.get(r.get(c),r.get(c)) if c=='estado' else r.get(c))}</td>" for c in campos) + "</tr>" for r in rows)
    status = "Consulta incompleta / atenção" if erros else "Consulta concluída" if plano else "Resultados registrados (ver pendências)"
    page = f"""<!doctype html><html lang="pt-BR"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)}</title>
<style>body{{font:15px system-ui;background:#f4f7f8;color:#132e36;margin:0}}main{{max-width:1450px;margin:auto;padding:28px}}header{{border-bottom:3px solid #137e78;margin-bottom:20px}}h1{{margin-bottom:6px}}.muted{{color:#52656a}}.cards{{display:flex;gap:12px;flex-wrap:wrap;margin:20px 0}}article{{background:white;padding:16px;border:1px solid #dbe4e5;border-radius:12px;min-width:145px;flex:1}}strong{{display:block;font-size:32px;color:#0b6c67}}span{{display:block}}.alert{{background:#fff1d3;padding:12px;border-radius:8px}}.scroll{{overflow:auto;background:white;border-radius:12px}}table{{border-collapse:collapse;width:100%;font-size:13px}}td,th{{padding:10px;text-align:left;vertical-align:top;border-bottom:1px solid #e0e8e9}}th{{background:#dcebe9;white-space:nowrap}}td:last-child{{overflow-wrap:anywhere}}footer{{margin-top:24px;color:#52656a}}</style>
<main><header><p class="muted">SINAI CONNECT / AGENTE ÁGUA</p><h1>{esc(title)} · {esc(ciclo.name)}</h1><p>{esc(status)} · {esc(now())}</p></header><p>Total de despesas identificadas: <b>{len(rows)}</b>. Conferência pelo vencimento e pela matrícula; valide valor e correspondência da despesa antes do anexo manual.</p><section class="cards">{cards}</section>
{f'<section class="alert"><b>Atenção</b><ul>{alerts}</ul></section>' if alerts else ''}
<h2>Despesas e resultados</h2><div class="scroll"><table><thead><tr>{''.join(f'<th>{esc(c.replace("_"," ").title())}</th>' for c in campos)}</tr></thead><tbody>{tbody}</tbody></table></div>
<footer>Arquivos em PARA_ANEXAR são cópias de PDFs originais; "sem PDF" não é declaração de quitação. Nenhuma despesa foi alterada no Superlógica. Lote adaptativo: {mem.d['lote']}.</footer></main></html>"""
    atomico(ciclo / f"{prefix}.html", page.encode("utf-8"))

class Supervisor:
    def __init__(self, api, root, cfg, parser, sleep=time.sleep):
        self.api, self.root, self.cfg, self.parser, self.sleep = api, root.resolve(), cfg, parser, sleep
        self.mem = Memoria(self.root / "estado.json", cfg)
    def ciclo(self, mes): return self.root / mes
    def _validar(self, payload, row):
        if not 0 < len(payload) <= MAX_PDF:
            raise ValueError("PDF inválido ou acima do limite.")
        l = self.parser(payload)
        if not l.concessionaria_identificada or l.matriculas != {row["matricula"]}:
            raise ValueError("Concessionária ou matrícula divergente.")
        if l.vencimento != row["vencimento"]:
            raise ValueError("Vencimento divergente.")
        if row["competencia"] and l.competencia != row["competencia"]:
            raise ValueError("Competência divergente.")
        return l
    def _local_file(self, mes, rel):
        p = (self.ciclo(mes) / rel).resolve()
        if not p.is_relative_to(self.ciclo(mes).resolve()):
            raise ValueError("Caminho inválido.")
        return p
    def _persistir(self, row):
        row["atualizado"] = now()
        self.mem.d["resultados"][row["chave"]] = row.copy()
        self.mem.salvar()
    def _guardar(self, mes, row, payload, l):
        # ID e matrícula evitam colisão entre condomínios de nomes iguais.
        dirn = nome_seguro(row["condominio"]) + " [" + nome_seguro(row["id_condominio"]) + "]"
        ref = l.competencia or "nao-identificada"
        fn = f"REF {ref} - VENC {l.vencimento} - MAT {row['matricula']} - DESP {nome_seguro(row['id_despesa'])}.pdf"
        rel = (Path("PARA_ANEXAR") / dirn / fn).as_posix()
        p = self._local_file(mes, rel)
        h = digest(payload)
        if p.exists() and digest(p.read_bytes()) != h:
            raise ValueError("Já existe PDF diferente para a mesma despesa. Não sobrescrevido.")
        if not p.exists(): atomico(p, payload)
        row.update(estado="pronto", detalhe="PDF original validado por matrícula, vencimento e referência quando disponível; confira valor antes de anexar.", arquivo=rel, sha256=h)
    def _separar_revisao(self, mes, antigo):
        try:
            p = self._local_file(mes, antigo["arquivo"])
            base = (self.ciclo(mes)/"PARA_ANEXAR").resolve()
            if not p.is_file() or not p.is_relative_to(base): return
            if digest(p.read_bytes()) != antigo.get("sha256"):
                return  # não move arquivo editado pelo operador
            dst = self.ciclo(mes)/"REVISAR"/p.relative_to(base)
            dst.parent.mkdir(parents=True,exist_ok=True)
            if not dst.exists():
                p.rename(dst)
                self.mem.evento("pdf_em_revisao", "Cópia do agente deixou de corresponder ao plano atual.")
        except (OSError, ValueError, KeyError):
            return
    def _reusar(self, mes, row):
        antigo = self.mem.d["resultados"].get(row["chave"])
        if not antigo: return False
        if row["estado"] == "ja_anexado" and antigo.get("arquivo"):
            # Só move cópia própria, após confirmação da API e hash intacto.
            try:
                p = self._local_file(mes, antigo["arquivo"])
                if p.is_file() and digest(p.read_bytes()) == antigo.get("sha256") and p.is_relative_to((self.ciclo(mes)/"PARA_ANEXAR").resolve()):
                    dst = self.ciclo(mes)/"ARQUIVADOS"/p.relative_to(self.ciclo(mes)/"PARA_ANEXAR")
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if not dst.exists(): p.rename(dst)
                    self.mem.evento("anexo_confirmado", "Cópia própria arquivada após confirmação do ERP.")
            except (ValueError, OSError): pass
            return False
        if antigo.get("estado") != "pronto" or not antigo.get("arquivo"): return False
        if row["estado"] != "buscar":
            self._separar_revisao(mes, antigo)
            return False
        try:
            p = self._local_file(mes, antigo["arquivo"])
            payload = p.read_bytes()
            if digest(payload) != antigo.get("sha256"): return False
            self._validar(payload, row)
            row.update(estado="pronto", detalhe="PDF previamente validado e revalidado nesta consulta.", arquivo=antigo["arquivo"], sha256=antigo["sha256"])
            return True
        except (ValueError, OSError):
            self._separar_revisao(mes, antigo)
            return False
    def _esperar(self, job):
        limite = time.monotonic() + self.cfg["espera_job_seg"]
        while time.monotonic() < limite:
            atual = self.api.get("/api/buscas/atual")
            if not atual or atual.get("id") != job:
                raise Bloqueio("Busca anterior não está disponível; resultado não confirmado. A fila foi preservada.")
            if not atual.get("ativo"): return atual
            self.sleep(self.cfg["consulta_seg"])
        raise Bloqueio("Busca ainda em andamento; a próxima execução retomará o mesmo ID.")
    def _resultado(self, mes, job, rows, atual):
        itens = {str(x["matricula"]):x for x in atual["itens"]}
        ruim = False
        for row in rows:
            item = itens.get(row["matricula"], {})
            classe = classificar(item)
            msg = str(item.get("mensagem") or "Matrícula sem resultado confirmado.")[:600]
            row.update(estado=classe, detalhe=msg)
            if classe == "salvo":
                validos = {}
                # Cada resultado pode conter mais de uma referência; só publica correspondência exata.
                arquivos = item.get("arquivos") or ([item["arquivo"]] if item.get("arquivo") else [])
                falhas = []
                for i, a in enumerate(arquivos):
                    if not str(a).lower().endswith(".pdf"): continue
                    try:
                        data = self.api.pdf(job, row["matricula"], i)
                        l = self._validar(data, row)
                        validos[digest(data)] = (data, l)
                    except (ValueError, ApiErro) as e:
                        falhas.append(str(e))
                if len(validos) == 1:
                    try:
                        self._guardar(mes, row, *next(iter(validos.values())))
                    except (ValueError, OSError) as e:
                        row.update(estado="revisar", detalhe=str(e))
                else:
                    row.update(estado="revisar", detalhe="Nenhum PDF corresponde à despesa." if not validos else "Mais de um PDF diferente corresponde à despesa.")
                    if falhas: row["detalhe"] += " " + falhas[0]
            elif classe == "sem_fatura":
                row["detalhe"] = "O coletor informou ausência de fatura. Não confirma quitação. " + msg
            elif classe in ("transitorio","login"):
                ruim = True
            self._persistir(row)
        self.mem.adaptar(ruim)
        return rows
    def _retomar(self):
        ativo = self.mem.d.get("ativo")
        if not ativo: return
        if not ativo.get("id"):
            raise Bloqueio("Envio anterior sem confirmação de ID. Confira a interface antes de usar --reconciliar.")
        atual = self._esperar(ativo["id"])
        self._resultado(ativo["mes"], ativo["id"], ativo["rows"], atual)
        self.mem.d["ativo"] = None; self.mem.evento("retomada", "Busca confirmada e resultados recuperados.")
    def _busca(self, mes, rows):
        atual = self.api.get("/api/buscas/atual")
        if atual and atual.get("ativo"): raise Bloqueio("Outra busca está em andamento. Não será interrompida.")
        # Journal antes do POST. Nunca repete automaticamente POST sem resposta.
        ativo = dict(mes=mes, rows=rows, id=None, anterior=atual.get("id") if atual else None)
        self.mem.d["ativo"] = ativo; self.mem.salvar()
        try:
            ret = self.api.post("/api/buscas", {"matriculas":sorted({r["matricula"] for r in rows}),"navegadores":1})
        except ApiErro as e:
            if e.code in (409,422,503):
                self.mem.d["ativo"] = None; self.mem.salvar()
            raise
        job = ret.get("id")
        if not isinstance(job,str) or not JOB.fullmatch(job):
            raise Bloqueio("Resposta de início sem ID válido; não será reenviada.")
        ativo["id"] = job; self.mem.salvar()
        atual = self._esperar(job)
        self._resultado(mes, job, rows, atual)
        self.mem.d["ativo"] = None; self.mem.salvar()
    def _sincronizar_se_necessario(self, mes, rows, condominio):
        if not self.cfg.get("sincronizar_vinculos") or not any(r["estado"]=="vinculo_pendente" for r in rows):
            return False
        ultima = self.mem.d.get("ultima_sync")
        if ultima:
            try:
                if (datetime.now(timezone.utc)-datetime.fromisoformat(ultima)).total_seconds()<12*3600:
                    return False
            except ValueError: pass
        atual = self.api.get("/api/matriculas/sincronizacao")
        if atual and atual.get("ativo"):
            return False  # não interfere na sincronização externa
        ini, fim = mes_periodo(mes)
        self.mem.d["ultima_sync"] = now()
        self.mem.salvar()  # intenção limitada: não repete após resposta perdida
        self.api.post("/api/matriculas/sincronizar",
                      {"condominio":int(condominio) if condominio else 0,"inicio":ini,"fim":fim})
        prazo = time.monotonic() + self.cfg["espera_job_seg"]
        while time.monotonic()<prazo:
            atual = self.api.get("/api/matriculas/sincronizacao")
            if atual and not atual.get("ativo"):
                if atual.get("erro") or atual.get("falhas") or atual.get("cancelada"):
                    raise Bloqueio("Sincronização de matrículas não confirmada. Confira o painel.")
                self.mem.evento("sincronizacao", "Cadastro sincronizado pelo Sinai Connect.")
                return True
            self.sleep(self.cfg["consulta_seg"])
        raise Bloqueio("A sincronização de matrículas ainda está em andamento.")
    def _portal(self):
        s = self.api.get("/api/captura")
        if not s.get("sessao_aberta") and self.cfg["abrir_portal"]:
            s = self.api.post("/api/portal/abrir", {"navegadores":1})
            if s.get("autenticado"):
                self.api.post("/api/portal/esconder", {})
        if not s.get("autenticado"):
            raise Bloqueio("Faça login na Agência Virtual do Edge. O agente retomará na próxima execução.")
    def run(self, mes, *, plano=False, limite=3, condominio=None, demo=False):
        erros = []; rows = []
        mes_periodo(mes)
        ciclo = self.ciclo(mes); (ciclo / "PARA_ANEXAR").mkdir(parents=True,exist_ok=True)
        try:
            if not plano:
                self._retomar()
                atual = self.api.get("/api/buscas/atual")
                if atual and atual.get("ativo"): raise Bloqueio("Busca externa em andamento. Aguarde a conclusão; agente não interfere.")
            rows, erros = planejar(self.api, mes, condominio)
            if plano:
                return rows, erros
            if erros:
                raise Bloqueio("Consulta incompleta. Nenhuma nova captura iniciada neste ciclo.")
            if self._sincronizar_se_necessario(mes, rows, condominio):
                rows, erros = planejar(self.api, mes, condominio)
                if erros: raise Bloqueio("Consulta após sincronização incompleta.")
            # Despesas removidas do plano: não mantenha cópia própria como pronta.
            chaves = {r["chave"] for r in rows}
            for k, ant in list(self.mem.d["resultados"].items()):
                if k.startswith(mes+":") and k not in chaves and ant.get("estado")=="pronto" and (not condominio or ant.get("id_condominio")==str(condominio)):
                    self._separar_revisao(mes, ant)
                    ant.update(estado="revisar", detalhe="Despesa não consta no plano atualizado.")
                    self.mem.salvar()
                    erros.append("Uma despesa anteriormente capturada deixou de constar no plano. Confira a pasta REVISAR.")
            for r in rows:
                if self._reusar(mes, r): continue
                if r["estado"] != "buscar":
                    self._persistir(r); continue
                ant = self.mem.d["resultados"].get(r["chave"], {})
                if (ant.get("estado") in ("pendente", "transitorio", "sem_fatura", "revisar") and ant.get("atualizado")
                    and all(ant.get(k)==r.get(k) for k in ("vencimento","competencia","matricula","id_condominio"))):
                    try:
                        age = (datetime.now(timezone.utc)-datetime.fromisoformat(ant["atualizado"])).total_seconds()
                        if age < self.cfg["cooldown_h"]*3600:
                            r.update(estado=ant["estado"], detalhe="Em intervalo de nova tentativa. "+ant.get("detalhe","")); continue
                    except ValueError: pass
            candidatos = [r for r in rows if r["estado"]=="buscar"]
            mats = list(dict.fromkeys(r["matricula"] for r in candidatos))
            if limite is not None: mats = mats[:limite]
            for r in candidatos:
                if r["matricula"] not in mats: r.update(estado="adiado", detalhe="Fora do limite do piloto.")
            if mats:
                self._portal()
                fila = mats[:]
                repetidos = set()
                while fila:
                    qtd = max(1, min(self.cfg["lote_max"], int(self.mem.d["lote"])))
                    lote, fila = fila[:qtd], fila[qtd:]
                    atuais = [r for r in rows if r["matricula"] in lote and r["estado"] in ("buscar","transitorio")]
                    self._busca(mes, atuais)
                    if any(r["estado"]=="login" for r in atuais):
                        raise Bloqueio("Sessão expirou durante a captura. Faça login para continuar.")
                    for m in lote:
                        if m not in repetidos and any(r["matricula"]==m and r["estado"]=="transitorio" for r in atuais):
                            repetidos.add(m); fila.append(m)
                    if fila: self.sleep(min(3, self.cfg["consulta_seg"]))
            self.mem.evento("ciclo_concluido", f"Despesas consultadas: {len(rows)}")
        except (Bloqueio, OSError, KeyError, TypeError, ValueError, AttributeError) as e:
            erros.append(str(e)[:500])
            if not plano: self.mem.evento("ciclo_pausado", "Ver relatório de execução.")
        finally:
            # Mesmo pausado ou parcial, nunca declarar sucesso global.
            relatorio(ciclo, rows, erros, self.mem, plano=plano, demo=demo)
        return rows, erros

def config(path):
    cfg = DEFAULTS.copy()
    if path.exists(): cfg.update(json.loads(path.read_text(encoding="utf-8")))
    if not (1<=cfg["lote_inicial"]<=cfg["lote_max"]<=10 and 1<=cfg["intervalo_min"]<=1440
            and 1<=cfg["consulta_seg"]<=60 and 60<=cfg["espera_job_seg"]<=7200 and 1<=cfg["cooldown_h"]<=48):
        raise Bloqueio("Configuração fora dos limites permitidos.")
    return cfg

def main():
    p = argparse.ArgumentParser(description="Agente Água - Sinai Connect local")
    p.add_argument("modo", choices=["planejar","rodar","automatico"])
    p.add_argument("--mes", help="Mês de vencimento AAAA-MM; padrão mês atual")
    p.add_argument("--condominio", help="ID do condomínio para um piloto direcionado")
    p.add_argument("--limite", type=int, default=3, help="Matrículas máximas por ciclo")
    p.add_argument("--todos", action="store_true", help="Autorizar todas as matrículas do plano")
    p.add_argument("--saida", type=Path, default=HERE/"saida")
    p.add_argument("--reconciliar", action="store_true", help="Após conferir na interface: limpar busca não recuperável, somente se não houver busca ativa")
    a = p.parse_args()
    if a.limite < 1: p.error("--limite deve ser positivo")
    if a.modo=="automatico" and not a.todos: p.error("Modo automático completo exige --todos")
    cfg = config(HERE/"config.json")
    root = a.saida.resolve()
    root.mkdir(parents=True, exist_ok=True)
    with trava(root/"agente.lock"):
        s = Supervisor(API(), root, cfg, local_parser())
        if a.reconciliar:
            if a.modo=="planejar": raise Bloqueio("Reconciliação exige modo rodar.")
            atual = s.api.get("/api/buscas/atual")
            if atual and atual.get("ativo"): raise Bloqueio("Existe busca ativa; não reconciliada.")
            antigo_id = (s.mem.d.get("ativo") or {}).get("id")
            if antigo_id and atual and atual.get("id")==antigo_id:
                raise Bloqueio("Busca confirmada ainda está disponível: aguarde a retomada normal.")
            s.mem.d["ativo"]=None; s.mem.evento("reconciliacao_manual", "Operador confirmou a interface.")
        while True:
            mes = a.mes or date.today().strftime("%Y-%m")
            rows, erros = s.run(mes, plano=a.modo=="planejar", limite=None if a.todos else a.limite, condominio=a.condominio)
            print("Resultados:", dict(Counter(r["estado"] for r in rows)), "Avisos:", len(erros), flush=True)
            print("Relatório:", s.ciclo(mes)/("PLANO.html" if a.modo=="planejar" else "RELATORIO.html"), flush=True)
            for e in erros: print("ATENÇÃO:", e, flush=True)
            if a.modo!="automatico": return 2 if erros else 0
            print(f"Próximo ciclo em {cfg['intervalo_min']} minutos. Ctrl+C encerra o agente.", flush=True)
            time.sleep(cfg["intervalo_min"]*60)

if __name__ == "__main__":
    try: sys.exit(main())
    except KeyboardInterrupt:
        print("\nAgente encerrado. Buscas já iniciadas não são canceladas; a memória será usada na retomada.")
        sys.exit(130)
    except (Bloqueio, OSError, ValueError, KeyError) as e:
        print("ATENÇÃO:", e, file=sys.stderr); sys.exit(2)
