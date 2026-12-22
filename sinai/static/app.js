const porId = (id) => document.getElementById(id);
const formulario = porId('cadastro');
const botaoSalvar = formulario.querySelector('button');
const botaoBuscar = porId('buscar');
const botaoCancelarBusca = porId('buscar-cancelar');
const inputCicloMes = porId('ciclo-mes');
const botaoResetarCiclo = porId('ciclo-resetar');
const inputUploadPdf = porId('upload-pdf-input');
const selectCadastroSl = porId('cadastro-condominio-sl');
const botaoSyncCancelar = porId('sync-cancelar');
const tabela = porId('matriculas');
let matriculaUploadAtual = null;
const condominiosSlMapa = new Map();
const todas = porId('todas');
const inputFiltroBusca = porId('filtro-busca');
const botoesFiltro = [...document.querySelectorAll('.chip-filtro')];
const selecionadas = new Set();
let vinculos = [];
let textoFiltro = '';
let filtroStatus = 'todos';
let buscando = false;
let timerBusca;

async function api(url, metodo = 'GET', dados) {
  const resposta = await fetch(url, {
    method: metodo,
    headers: dados ? {'Content-Type': 'application/json'} : {},
    body: dados ? JSON.stringify(dados) : undefined,
  });
  if (resposta.status === 204) return;
  const retorno = await resposta.json();
  if (!resposta.ok) {
    throw new Error(typeof retorno.detail === 'string' ? retorno.detail : 'Confira os dados informados e tente novamente.');
  }
  return retorno;
}

function avisar(id, mensagem, erro = false) {
  const elemento = porId(id);
  elemento.textContent = mensagem;
  elemento.hidden = !mensagem;
  elemento.classList.toggle('erro', erro);
}

function normalizarTexto(texto) {
  return String(texto || '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .trim();
}

function registrosVisiveis() {
  const termo = normalizarTexto(textoFiltro);
  const termoDigitos = termo && termo.replace(/[\d.\-/\s]/g, '') === '' ? termo.replace(/\D/g, '') : '';
  return vinculos.filter((registro) => {
    if (filtroStatus !== 'todos' && registro.estado !== filtroStatus) return false;
    if (!termo) return true;
    if (normalizarTexto(registro.condominio).includes(termo)) return true;
    if (normalizarTexto(registro.matricula).includes(termo)) return true;
    if (termoDigitos && String(registro.matricula || '').replace(/\D/g, '').includes(termoDigitos)) return true;
    return false;
  });
}

function atualizarKpis() {
  let salvos = 0;
  let emDia = 0;
  let pendentes = 0;
  for (const registro of vinculos) {
    if (registro.estado === 'salvo') salvos += 1;
    else if (registro.estado === 'em_dia') emDia += 1;
    else if (registro.estado === 'pendente') pendentes += 1;
  }
  porId('kpi-total').textContent = String(vinculos.length);
  porId('kpi-salvos').textContent = String(salvos);
  porId('kpi-em-dia').textContent = String(emDia);
  porId('kpi-pendentes').textContent = String(pendentes);
}

function atualizarSelecao(visiveis = registrosVisiveis()) {
  const filtrando = filtroStatus !== 'todos' || normalizarTexto(textoFiltro) !== '';
  const sufixo = vinculos.length === 1 ? 'matrícula' : 'matrículas';
  const resumoBase = filtrando
    ? `${visiveis.length} de ${vinculos.length} ${sufixo}`
    : `${vinculos.length} ${sufixo}`;
  porId('contador').textContent = `${resumoBase} · ${selecionadas.size} em seleção`;
  botaoBuscar.disabled = selecionadas.size === 0 || buscando;
  if (botaoCancelarBusca) {
    botaoCancelarBusca.hidden = !buscando;
    if (!buscando) botaoCancelarBusca.disabled = false;
  }
  if (botaoResetarCiclo) {
    botaoResetarCiclo.disabled = buscando;
  }
  const visiveisSelecionadas = visiveis.filter(({matricula}) => selecionadas.has(matricula)).length;
  todas.disabled = visiveis.length === 0;
  todas.checked = visiveis.length > 0 && visiveisSelecionadas === visiveis.length;
  todas.indeterminate = visiveisSelecionadas > 0 && visiveisSelecionadas < visiveis.length;
}

function celula(texto) {
  const elemento = document.createElement('td');
  elemento.textContent = texto;
  return elemento;
}

function hojeLocalIso() {
  const d = new Date();
  return [
    d.getFullYear(),
    String(d.getMonth() + 1).padStart(2, '0'),
    String(d.getDate()).padStart(2, '0'),
  ].join('-');
}

function vencimentoEstaVencido(vencStr) {
  if (!vencStr) return false;
  const partes = String(vencStr).split('-');
  const iso = partes.length === 3 && partes[0].length === 2
    ? `${partes[2]}-${partes[1]}-${partes[0]}`
    : String(vencStr);
  return iso < hojeLocalIso();
}

function formatarResumoVencida(fatura) {
  const partes = [];
  if (fatura && fatura.referencia) {
    const [aaaa, mm] = String(fatura.referencia).split('-');
    partes.push(mm && aaaa ? `REF ${mm}/${aaaa}` : `REF ${fatura.referencia}`);
  }
  if (fatura && fatura.vencimento) {
    const [aaaa, mm, dd] = String(fatura.vencimento).split('-');
    partes.push(dd && mm && aaaa ? `Venc. ${dd}/${mm}/${aaaa}` : `Venc. ${fatura.vencimento}`);
  }
  if (fatura && fatura.valor) {
    partes.push(String(fatura.valor));
  }
  return partes.join(' · ') || 'Fatura vencida';
}

function renderizar() {
  atualizarKpis();
  const visiveis = registrosVisiveis();
  tabela.replaceChildren();
  const rotulos = {
    em_dia: {texto: 'Sem faturas em aberto', classe: 'pill-em-dia'},
    salvo: {texto: 'PDF salvo', classe: 'pill-salvo'},
    pendente: {texto: 'Pendente', classe: 'pill-pendente'},
  };
  for (const {
    matricula, condominio, estado, origem, competencia, vencimento, mensagem,
    faturas_vencidas: faturasVencidas, id_condominio: idCondominio, cnpj,
  } of visiveis) {
    const linha = document.createElement('tr');
    const escolha = document.createElement('input');
    escolha.type = 'checkbox';
    escolha.checked = selecionadas.has(matricula);
    escolha.setAttribute('aria-label', `Selecionar matrícula ${matricula} de ${condominio}`);
    escolha.addEventListener('change', () => {
      if (escolha.checked) selecionadas.add(matricula);
      else selecionadas.delete(matricula);
      atualizarSelecao();
    });
    const primeira = celula('');
    primeira.append(escolha);
    const numero = celula(matricula);
    numero.className = 'numero';
    const acoes = celula('');
    acoes.className = 'acoes-linha';
    if (inputUploadPdf) {
      const arquivar = document.createElement('button');
      arquivar.type = 'button';
      arquivar.className = 'botao-texto botao-arquivar';
      arquivar.textContent = 'Arquivar PDF';
      arquivar.setAttribute('aria-label', `Validar e arquivar PDF da matrícula ${matricula}`);
      arquivar.addEventListener('click', () => {
        matriculaUploadAtual = {matricula, condominio};
        inputUploadPdf.value = '';
        inputUploadPdf.click();
      });
      acoes.append(arquivar);
    }
    const remover = document.createElement('button');
    remover.type = 'button';
    remover.className = 'botao-texto';
    remover.textContent = 'Remover';
    remover.setAttribute('aria-label', `Remover matrícula ${matricula}`);
    remover.addEventListener('click', async () => {
      if (!window.confirm(`Remover a matrícula ${matricula} do cadastro local?`)) return;
      remover.disabled = true;
      try {
        await api(`/api/matriculas/${encodeURIComponent(matricula)}`, 'DELETE');
        selecionadas.delete(matricula);
        vinculos = vinculos.filter((registro) => registro.matricula !== matricula);
        renderizar();
        avisar('busca-retorno', 'Matrícula removida do cadastro local.');
      } catch (erro) {
        avisar('busca-retorno', erro.message, true);
        remover.disabled = false;
      }
    });
    acoes.append(remover);
    const nome = celula(condominio);
    if (origem === 'superlogica') {
      const fonte = document.createElement('span');
      fonte.className = 'origem-cadastro';
      fonte.textContent = idCondominio ? `Superlógica · ID ${idCondominio}` : 'Superlógica';
      if (cnpj) fonte.title = `CNPJ: ${cnpj}`;
      nome.append(fonte);
    }
    const infoEstado = rotulos[estado] || {texto: '—', classe: 'pill-neutro'};
    const celulaEstado = celula('');
    const linhaStatus = document.createElement('div');
    linhaStatus.className = 'status-linha';
    const pillEstado = document.createElement('span');
    pillEstado.className = `pill-status ${infoEstado.classe}`;
    pillEstado.textContent = infoEstado.texto;
    linhaStatus.append(pillEstado);
    if (competencia && (estado === 'salvo' || estado === 'em_dia')) {
      const [anoComp, mesComp] = String(competencia).split('-');
      const refBr = mesComp && anoComp ? `${mesComp}/${anoComp}` : competencia;
      const metaComp = document.createElement('span');
      metaComp.className = 'meta-ciclo';
      metaComp.textContent = refBr;
      linhaStatus.append(metaComp);
    }
    const listaVencidas = Array.isArray(faturasVencidas) && faturasVencidas.length > 0
      ? faturasVencidas
      : (estado === 'salvo' && vencimento && vencimentoEstaVencido(vencimento)
        ? [{referencia: competencia, vencimento, valor: null}]
        : []);
    if (listaVencidas.length > 0) {
      const pillVencida = document.createElement('span');
      pillVencida.className = 'pill-status pill-vencida';
      pillVencida.textContent = listaVencidas.length === 1 ? '⚠ 1 vencida' : `⚠ ${listaVencidas.length} vencidas`;
      linhaStatus.append(pillVencida);
    }
    celulaEstado.append(linhaStatus);
    if (listaVencidas.length > 0) {
      const resumoVenc = document.createElement('p');
      resumoVenc.className = 'detalhe-status detalhe-vencida';
      const textoLista = listaVencidas.slice(0, 2).map(formatarResumoVencida).join(' · ');
      resumoVenc.textContent = listaVencidas.length > 2 ? `${textoLista}…` : textoLista;
      celulaEstado.append(resumoVenc);
    }
    if (mensagem && (estado === 'pendente' || estado === 'em_dia')) {
      const detalhe = document.createElement('p');
      detalhe.className = 'detalhe-status';
      detalhe.textContent = mensagem;
      celulaEstado.append(detalhe);
    }
    linha.append(primeira, nome, numero, celulaEstado, acoes);
    tabela.append(linha);
  }
  porId('tabela-wrap').hidden = visiveis.length === 0;
  let avisoVazio = '';
  if (vinculos.length === 0) {
    avisoVazio = 'Nenhuma matrícula cadastrada. Use a sincronização com o Superlógica ou cadastre manualmente.';
  } else if (visiveis.length === 0) {
    avisoVazio = 'Nenhuma matrícula encontrada para o filtro atual.';
  }
  avisar('lista-vazia', avisoVazio);
  atualizarSelecao(visiveis);
}

todas.addEventListener('change', () => {
  const visiveis = registrosVisiveis();
  for (const {matricula} of visiveis) {
    if (todas.checked) selecionadas.add(matricula);
    else selecionadas.delete(matricula);
  }
  tabela.querySelectorAll('input[type="checkbox"]').forEach((escolha) => {
    escolha.checked = todas.checked;
  });
  atualizarSelecao(visiveis);
});

if (inputFiltroBusca) {
  inputFiltroBusca.addEventListener('input', () => {
    textoFiltro = inputFiltroBusca.value;
    renderizar();
  });
}

for (const botao of botoesFiltro) {
  botao.addEventListener('click', () => {
    filtroStatus = botao.dataset.filtro || 'todos';
    for (const outro of botoesFiltro) {
      outro.setAttribute('aria-pressed', String(outro === botao));
    }
    renderizar();
  });
}

formulario.addEventListener('submit', async (evento) => {
  evento.preventDefault();
  botaoSalvar.disabled = true;
  try {
    const dadosForm = Object.fromEntries(new FormData(formulario));
    if (!dadosForm.id_condominio) delete dadosForm.id_condominio;
    const registro = await api('/api/matriculas', 'POST', dadosForm);
    await recarregarMatriculas();
    selecionadas.add(registro.matricula);
    renderizar();
    formulario.reset();
    avisar('cadastro-retorno', dadosForm.id_condominio ? 'Matrícula salva, vinculada ao Superlógica e selecionada.' : 'Matrícula salva e selecionada.');
    porId('condominio').focus();
  } catch (erro) {
    avisar('cadastro-retorno', erro.message, true);
  } finally {
    botaoSalvar.disabled = false;
  }
});

if (selectCadastroSl) {
  selectCadastroSl.addEventListener('change', () => {
    const escolhido = condominiosSlMapa.get(selectCadastroSl.value);
    if (escolhido) porId('condominio').value = escolhido.nome;
  });
}

if (inputUploadPdf) {
  inputUploadPdf.addEventListener('change', async () => {
    const arquivo = inputUploadPdf.files && inputUploadPdf.files[0];
    const alvoUpload = matriculaUploadAtual;
    matriculaUploadAtual = null;
    if (!arquivo || !alvoUpload) return;
    avisar('busca-retorno', `Validando e arquivando PDF de ${alvoUpload.condominio} (${alvoUpload.matricula})…`);
    try {
      const resp = await fetch(`/api/matriculas/${encodeURIComponent(alvoUpload.matricula)}/pdf`, {
        method: 'POST',
        headers: {'Content-Type': 'application/pdf'},
        body: arquivo,
      });
      const retorno = await resp.json();
      if (!resp.ok) {
        throw new Error(typeof retorno.detail === 'string' ? retorno.detail : 'Não foi possível validar o PDF selecionado.');
      }
      await recarregarMatriculas();
      avisar('busca-retorno', `${alvoUpload.condominio} · ${alvoUpload.matricula}: ${retorno.mensagem} (${retorno.arquivo})`);
    } catch (erro) {
      avisar('busca-retorno', erro.message, true);
    } finally {
      inputUploadPdf.value = '';
    }
  });
}

botaoBuscar.addEventListener('click', async () => {
  buscando = true;
  if (botaoCancelarBusca) botaoCancelarBusca.disabled = false;
  atualizarSelecao();
  const navegadores = obterNavegadoresSelecionados();
  avisar(
    'busca-retorno',
    navegadores > 1
      ? `Iniciando busca em paralelo com ${navegadores} navegadores do Edge…`
      : 'Iniciando busca na sessão do Edge…',
  );
  try {
    await api('/api/buscas', 'POST', {matriculas: [...selecionadas], navegadores});
    await mostrarBusca();
  } catch (erro) {
    avisar('busca-retorno', erro.message, true);
    buscando = false;
    atualizarSelecao();
  }
});

if (botaoCancelarBusca) {
  botaoCancelarBusca.addEventListener('click', async () => {
    botaoCancelarBusca.disabled = true;
    try {
      await api('/api/buscas/cancelar', 'POST');
      avisar('busca-retorno', 'Cancelando busca após a matrícula atual…');
    } catch (erro) {
      avisar('busca-retorno', erro.message, true);
      botaoCancelarBusca.disabled = false;
    }
  });
}

if (inputCicloMes) {
  const agora = new Date();
  inputCicloMes.value = `${agora.getFullYear()}-${String(agora.getMonth() + 1).padStart(2, '0')}`;
}

if (botaoResetarCiclo) {
  botaoResetarCiclo.addEventListener('click', async () => {
    const mes = inputCicloMes ? inputCicloMes.value : '';
    if (!mes) {
      avisar('busca-retorno', 'Informe o mês de referência do novo ciclo.', true);
      return;
    }
    const [aaaa, mm] = mes.split('-');
    const mesBr = mm && aaaa ? `${mm}/${aaaa}` : mes;
    const confirmado = window.confirm(
      `Resetar para o ciclo ${mesBr}?\n\n` +
      'Os arquivos de meses anteriores serão movidos para a subpasta Historico/ de cada condomínio e os status da tabela serão zerados.\n' +
      `Arquivos que já pertencem a ${mesBr} ou meses seguintes serão mantidos como PDF salvo, e suas matrículas cadastradas NÃO serão apagadas.`
    );
    if (!confirmado) return;
    botaoResetarCiclo.disabled = true;
    try {
      const resumo = await api('/api/ciclo/resetar', 'POST', {mes});
      clearTimeout(timerBusca);
      buscando = false;
      const lista = porId('resultados');
      lista.hidden = true;
      lista.replaceChildren();
      await recarregarMatriculas();
      const rotArq = resumo.arquivados === 1 ? '1 arquivo movido' : `${resumo.arquivados} arquivos movidos`;
      const rotMant = resumo.mantidos === 1 ? '1 mantido' : `${resumo.mantidos} mantidos`;
      let msg = `Ciclo ${mesBr} iniciado: ${rotArq} para Historico/ · ${rotMant} no ciclo atual.`;
      if (Array.isArray(resumo.erros) && resumo.erros.length > 0) {
        msg += ` (${resumo.erros.length} aviso(s) ao mover arquivos.)`;
      }
      avisar('busca-retorno', msg);
    } catch (erro) {
      avisar('busca-retorno', erro.message, true);
    } finally {
      atualizarSelecao();
    }
  });
}

async function mostrarBusca() {
  clearTimeout(timerBusca);
  const trabalho = await api('/api/buscas/atual');
  if (!trabalho) return;
  buscando = trabalho.ativo;
  atualizarSelecao();
  const lista = porId('resultados');
  lista.hidden = false;
  lista.replaceChildren();
  let salvas = 0;
  let emDia = 0;
  for (const item of trabalho.itens) {
    const linha = document.createElement('li');
    const nome = document.createElement('strong');
    nome.textContent = `${item.condominio} · ${item.matricula}`;
    linha.append(nome);
    if (item.alvo_texto) {
      const criterio = document.createElement('span');
      criterio.className = 'criterio-busca';
      criterio.textContent = item.alvo_texto;
      linha.append(criterio);
    }
    if (item.estado === 'salvo') {
      salvas += 1;
      const arquivos = Array.isArray(item.arquivos) && item.arquivos.length
        ? item.arquivos
        : (item.arquivo ? [item.arquivo] : []);
      if (
        item.mensagem &&
        (arquivos.length === 0 || /Divergência|Atenção:|Última paga|já anexado/i.test(item.mensagem))
      ) {
        const mensagem = document.createElement('span');
        mensagem.textContent = item.mensagem;
        linha.append(mensagem);
      }
      arquivos.forEach((nomeArquivo, indice) => {
        const textoArquivo = String(nomeArquivo || '');
        const ref = textoArquivo.match(/\bREF (\d{2}-\d{4})\b/);
        const venc = textoArquivo.match(/\bVENC (\d{2}-\d{2}-\d{4})\b/);
        const legacy = !ref && !venc ? textoArquivo.match(/ - (\d{2}-\d{4}|\d{4}-\d{2}) - /) : null;
        const vencida = Boolean(venc && vencimentoEstaVencido(venc[1]));
        const link = document.createElement('a');
        link.className = vencida ? 'link-arquivo link-vencida' : 'link-arquivo';
        link.href = `/api/buscas/${trabalho.id}/${item.matricula}/pdf?indice=${indice}`;
        if (ref && venc) {
          link.textContent = `Baixar PDF (REF ${ref[1]} · VENC ${venc[1]})${vencida ? ' · Vencida' : ''}`;
        } else if (ref) {
          link.textContent = `Baixar PDF (REF ${ref[1]})`;
        } else if (venc) {
          link.textContent = `Baixar PDF (VENC ${venc[1]})${vencida ? ' · Vencida' : ''}`;
        } else if (legacy) {
          link.textContent = `Baixar PDF (${legacy[1]})`;
        } else {
          link.textContent = arquivos.length === 1 ? 'Baixar PDF salvo' : `Baixar PDF ${indice + 1}`;
        }
        linha.append(link);
      });
    } else {
      if (item.estado === 'em_dia') emDia += 1;
      const mensagem = document.createElement('span');
      mensagem.textContent = item.mensagem;
      linha.append(mensagem);
      if (item.estado === 'em_dia' && item.arquivo) {
        const linkTxt = document.createElement('a');
        linkTxt.className = 'link-arquivo';
        linkTxt.href = `/api/buscas/${trabalho.id}/${item.matricula}/txt`;
        linkTxt.textContent = 'Baixar TXT (Faturas em dia)';
        linha.append(linkTxt);
      }
    }
    if (Array.isArray(item.faturas_vencidas) && item.faturas_vencidas.length > 0) {
      const avisoVenc = document.createElement('span');
      avisoVenc.className = 'aviso-vencidas';
      const listaFmt = item.faturas_vencidas.map(formatarResumoVencida).join(' · ');
      avisoVenc.textContent = `⚠ Faturas vencidas no portal: ${listaFmt}`;
      linha.append(avisoVenc);
    }
    lista.append(linha);
  }
  const pendentes = trabalho.itens.length - salvas - emDia;
  avisar('busca-retorno', trabalho.ativo ? 'Busca em andamento na Agência Virtual.' : `Busca encerrada. ${salvas} PDFs salvos · ${emDia} sem faturas em aberto · ${pendentes} pendentes.`);
  if (trabalho.ativo) {
    timerBusca = setTimeout(() => mostrarBusca().catch(() => {
      avisar('busca-retorno', 'A conexão local caiu. Recarregue a tela para ver a busca.', true);
    }), 1600);
  } else {
    for (const item of trabalho.itens) {
      const registro = vinculos.find(({matricula}) => matricula === item.matricula);
      if (registro && item.instante && (!registro.instante || registro.instante <= item.instante)) {
        Object.assign(registro, {
          estado: item.estado,
          instante: item.instante,
          mensagem: item.mensagem,
          faturas_vencidas: item.faturas_vencidas || [],
        });
      }
    }
    renderizar();
  }
}

async function recarregarMatriculas() {
  const registros = await api('/api/matriculas');
  vinculos = registros;
  const cadastradas = new Set(registros.map(({matricula}) => matricula));
  for (const matricula of selecionadas) {
    if (!cadastradas.has(matricula)) selecionadas.delete(matricula);
  }
  renderizar();
}

recarregarMatriculas().catch(() => avisar('contador', 'Não foi possível carregar o cadastro. Recarregue a página.', true));

const selectPortalNavegadores = porId('portal-navegadores');
const botaoPortalAbrir = porId('portal-abrir');
const botaoPortalEsconder = porId('portal-esconder');
const botaoPortalFechar = porId('portal-fechar');
let timerPortal;

function obterNavegadoresSelecionados() {
  const valor = Number(selectPortalNavegadores ? selectPortalNavegadores.value : 1);
  if (!Number.isFinite(valor)) return 1;
  return Math.max(1, Math.min(3, Math.trunc(valor)));
}

if (selectPortalNavegadores) {
  try {
    const salvo = Number(localStorage.getItem('sinai_portal_navegadores'));
    if (salvo >= 1 && salvo <= 3) selectPortalNavegadores.value = String(salvo);
  } catch (_) {}
  selectPortalNavegadores.addEventListener('change', () => {
    try {
      localStorage.setItem('sinai_portal_navegadores', String(obterNavegadoresSelecionados()));
    } catch (_) {}
  });
}

function aplicarEstadoPortal({disponivel, sessao_aberta: sessaoAberta, autenticado, modo, mensagem}) {
  clearTimeout(timerPortal);
  let rotulo = 'Indisponível';
  let classeEstado = 'estado-erro';
  if (sessaoAberta && autenticado) {
    rotulo = 'Pronto (2º plano)';
    classeEstado = 'estado-ok';
  } else if (sessaoAberta) {
    rotulo = 'Aguardando login';
    classeEstado = 'estado-aviso';
  } else if (disponivel) {
    rotulo = 'Sessão do Edge';
    classeEstado = 'estado-ok';
  }
  const badgeConexao = porId('conexao-estado');
  badgeConexao.textContent = rotulo;
  badgeConexao.classList.remove('estado-ok', 'estado-aviso', 'estado-erro');
  badgeConexao.classList.add(classeEstado);
  porId('conexao-texto').textContent = mensagem;
  const podeUsarPortal = disponivel && modo !== 'edge_legado';
  if (selectPortalNavegadores) selectPortalNavegadores.hidden = !podeUsarPortal;
  botaoPortalAbrir.hidden = !podeUsarPortal;
  botaoPortalAbrir.textContent = sessaoAberta ? 'Mostrar portal' : 'Abrir portal';
  botaoPortalEsconder.hidden = !sessaoAberta;
  botaoPortalFechar.hidden = !sessaoAberta;
  if (sessaoAberta && !autenticado) {
    timerPortal = setTimeout(() => {
      atualizarConexaoPortal().catch(() => {});
    }, 3000);
  }
}

async function atualizarConexaoPortal() {
  const dados = await api('/api/captura');
  aplicarEstadoPortal(dados);
}

async function acionarPortal(rota, corpo = undefined) {
  const botoes = [botaoPortalAbrir, botaoPortalEsconder, botaoPortalFechar, selectPortalNavegadores].filter(Boolean);
  botoes.forEach((b) => { b.disabled = true; });
  try {
    const dados = await api(rota, 'POST', corpo);
    aplicarEstadoPortal(dados);
  } catch (erro) {
    avisar('busca-retorno', erro.message, true);
  } finally {
    botoes.forEach((b) => { b.disabled = false; });
  }
}

botaoPortalAbrir.addEventListener('click', () => acionarPortal('/api/portal/abrir', {navegadores: obterNavegadoresSelecionados()}));
botaoPortalEsconder.addEventListener('click', () => acionarPortal('/api/portal/esconder'));
botaoPortalFechar.addEventListener('click', () => acionarPortal('/api/portal/fechar'));

atualizarConexaoPortal().catch(() => {
  const badgeConexao = porId('conexao-estado');
  badgeConexao.textContent = 'Indisponível';
  badgeConexao.classList.remove('estado-ok', 'estado-aviso');
  badgeConexao.classList.add('estado-erro');
  porId('conexao-texto').textContent = 'Não foi possível verificar a integração. Recarregue a página.';
});

mostrarBusca().catch(() => avisar('busca-retorno', 'Não foi possível consultar a última busca.', true));

const inputPastaDestino = porId('pasta-destino');
const botaoPastaEscolher = porId('pasta-escolher');
const botaoPastaSalvar = porId('pasta-salvar');
const botaoPastaAbrir = porId('pasta-abrir');
const botaoPastaPadrao = porId('pasta-padrao');
const botoesPasta = [botaoPastaEscolher, botaoPastaSalvar, botaoPastaAbrir, botaoPastaPadrao].filter(Boolean);

function aplicarPastaDestino({pasta, personalizada}) {
  inputPastaDestino.value = pasta || '';
  botaoPastaPadrao.hidden = !personalizada;
}

function definirBotoesPasta(ocupada) {
  botoesPasta.forEach((b) => { b.disabled = ocupada; });
}

api('/api/configuracao/pasta')
  .then(aplicarPastaDestino)
  .catch((erro) => avisar('pasta-retorno', erro.message, true));

async function salvarPastaDestino(pasta) {
  definirBotoesPasta(true);
  try {
    const dados = await api('/api/configuracao/pasta', 'PUT', {pasta});
    aplicarPastaDestino(dados);
    avisar('pasta-retorno', dados.personalizada ? 'Pasta de destino salva.' : 'Pasta padrão restaurada.');
  } catch (erro) {
    avisar('pasta-retorno', erro.message, true);
  } finally {
    definirBotoesPasta(false);
  }
}

porId('pasta-form').addEventListener('submit', (evento) => {
  evento.preventDefault();
  salvarPastaDestino(inputPastaDestino.value);
});

botaoPastaEscolher.addEventListener('click', async () => {
  definirBotoesPasta(true);
  try {
    const dados = await api('/api/configuracao/pasta/escolher', 'POST');
    if (!dados.cancelado) {
      aplicarPastaDestino(dados);
      avisar('pasta-retorno', dados.personalizada ? 'Pasta de destino salva.' : 'Pasta padrão restaurada.');
    }
  } catch (erro) {
    avisar('pasta-retorno', erro.message, true);
  } finally {
    definirBotoesPasta(false);
  }
});

botaoPastaPadrao.addEventListener('click', () => salvarPastaDestino(''));

if (botaoPastaAbrir) {
  botaoPastaAbrir.addEventListener('click', async () => {
    botaoPastaAbrir.disabled = true;
    try {
      await api('/api/configuracao/pasta/abrir', 'POST');
      avisar('pasta-retorno', 'Pasta aberta no Windows Explorer.');
    } catch (erro) {
      avisar('pasta-retorno', erro.message, true);
    } finally {
      botaoPastaAbrir.disabled = false;
    }
  });
}

const hojeSync = new Date();
const dataSync = (data) => [data.getFullYear(), data.getMonth() + 1, data.getDate()].map((n) => String(n).padStart(2, '0')).join('-');
porId('sync-inicio').value = dataSync(new Date(hojeSync.getFullYear(), hojeSync.getMonth(), hojeSync.getDate() - 89));
porId('sync-fim').value = dataSync(new Date(hojeSync.getFullYear(), hojeSync.getMonth(), hojeSync.getDate() + 30));
const condominioSync = porId('sync-condominio');
const inputAnexoMes = porId('anexo-mes');
const botaoAnexo = porId('anexo-botao');
inputAnexoMes.value = `${hojeSync.getFullYear()}-${String(hojeSync.getMonth() + 1).padStart(2, '0')}`;
let sincronizando = false;
let timerSync;
let consultandoSemAnexo = false;
let timerAnexo;

function atualizarFormularioSync() {
  condominioSync.disabled = sincronizando || condominioSync.options.length < 2;
  porId('sync-botao').disabled = condominioSync.disabled || !condominioSync.value;
  for (const id of ['sync-inicio', 'sync-fim']) porId(id).disabled = sincronizando;
  if (botaoSyncCancelar) {
    botaoSyncCancelar.hidden = !sincronizando;
    if (!sincronizando) botaoSyncCancelar.disabled = false;
  }
}

function atualizarFormularioAnexo() {
  const temCondominios = condominioSync.options.length >= 2;
  inputAnexoMes.disabled = consultandoSemAnexo;
  botaoAnexo.disabled = consultandoSemAnexo || !temCondominios || !inputAnexoMes.value;
}

condominioSync.addEventListener('change', atualizarFormularioSync);
inputAnexoMes.addEventListener('input', atualizarFormularioAnexo);
inputAnexoMes.addEventListener('change', atualizarFormularioAnexo);

async function acompanharSincronizacao() {
  clearTimeout(timerSync);
  const estado = await api('/api/matriculas/sincronizacao');
  if (!estado) return;
  sincronizando = estado.ativo;
  atualizarFormularioSync();
  const prefixoAuto = estado.automatica ? 'Sincronização automática · ' : '';
  if (estado.ativo) {
    const etapa = estado.total > 1 ? ` (${estado.indice}/${estado.total})` : '';
    const pagina = estado.pagina ? ` · página ${estado.pagina}` : '';
    avisar('sync-retorno', `${prefixoAuto}Consultando ${estado.condominio}${etapa}${pagina}…`);
    timerSync = setTimeout(() => acompanharSincronizacao().catch(() => {
      avisar('sync-retorno', 'A conexão local caiu. Recarregue a tela para acompanhar a sincronização.', true);
    }), 1600);
    return;
  }
  if (estado.erro) {
    avisar('sync-retorno', estado.erro, true);
    return;
  }
  if (estado.cancelada) {
    avisar('sync-retorno', `${prefixoAuto}Sincronização cancelada pelo usuário.`);
    return;
  }
  if (!estado.resultado) return;
  const {
    inseridas,
    existentes,
    conflitos = [],
    matriculas_inseridas: matriculasInseridas = [],
    detalhes_inseridas: detalhesInseridas = [],
  } = estado.resultado;
  const falhas = Array.isArray(estado.falhas) ? estado.falhas : [];
  const diagnosticoAgua = Array.isArray(estado.diagnostico_agua) ? estado.diagnostico_agua : [];
  const pendencias = [...conflitos, ...falhas];
  const lista = porId('sync-detalhes');
  lista.replaceChildren();

  function adicionarLinhaRevisao(condominioNome, rotulo, classePill, detalheTexto) {
    const tr = document.createElement('tr');
    tr.append(celula(condominioNome));
    const tdTipo = celula('');
    const pill = document.createElement('span');
    pill.className = `pill-status ${classePill}`;
    pill.textContent = rotulo;
    tdTipo.append(pill);
    tr.append(tdTipo, celula(detalheTexto));
    lista.append(tr);
  }

  for (const nova of detalhesInseridas) {
    adicionarLinhaRevisao(nova.condominio, 'Nova matrícula', 'pill-salvo', `Matrícula ${nova.matricula} importada.`);
  }
  for (const problema of pendencias) {
    adicionarLinhaRevisao(
      problema.condominio || '—',
      'Pendência',
      'pill-pendente',
      `${problema.matricula ? `Matrícula ${problema.matricula} · ` : ''}${problema.mensagem}`,
    );
  }
  const semMatricula = Number(estado.sem_matricula || 0);
  const semMatriculaLista = Array.isArray(estado.sem_matricula_lista) ? estado.sem_matricula_lista : [];
  const conjuntoSemMatricula = new Set(semMatriculaLista.map((nome) => normalizarTexto(nome)));
  const diagnosticoAguaExibir = estado.total > 1
    ? diagnosticoAgua.filter((diag) => conjuntoSemMatricula.has(normalizarTexto(diag.condominio)))
    : diagnosticoAgua;
  const mostradosDiag = new Set();

  for (const diag of diagnosticoAguaExibir) {
    mostradosDiag.add(normalizarTexto(diag.condominio));
    const qtd = diag.despesas === 1
      ? '1 despesa de água sem matrícula reconhecida'
      : `${diag.despesas} despesas de água sem matrícula reconhecida`;
    adicionarLinhaRevisao(diag.condominio, 'Água sem matrícula', 'pill-pendente', `${qtd}.`);
  }
  for (const nomeCond of semMatriculaLista) {
    if (mostradosDiag.has(normalizarTexto(nomeCond))) continue;
    adicionarLinhaRevisao(
      nomeCond,
      'Sem matrícula',
      'pill-neutro',
      'Nenhuma matrícula de água identificada no cadastro ou nas despesas do período.',
    );
  }
  porId('sync-pendencias').hidden = (
    detalhesInseridas.length === 0
    && pendencias.length === 0
    && diagnosticoAguaExibir.length === 0
    && semMatriculaLista.length === 0
  );
  const alvo = estado.total > 1 ? `Todos os condomínios (${estado.total})` : estado.condominio;
  let resumo;
  if (inseridas === 0 && existentes === 0 && pendencias.length === 0 && diagnosticoAguaExibir.length === 0 && semMatricula === 0) {
    resumo = 'Nenhuma matrícula de água foi identificada no cadastro ou nas despesas desse período.';
  } else {
    const partes = [`${inseridas} importadas`, `${existentes} já cadastradas`, `${pendencias.length} pendências`];
    if (semMatricula > 0 && estado.total > 1) {
      partes.push(`${semMatricula} sem matrícula identificada`);
    }
    if (diagnosticoAguaExibir.length > 0) {
      partes.push(`${diagnosticoAguaExibir.length} ${diagnosticoAguaExibir.length === 1 ? 'condomínio com água sem matrícula' : 'condomínios com água sem matrícula'}`);
    }
    resumo = `${partes.join(' · ')}.`;
  }
  avisar('sync-retorno', `${prefixoAuto}${alvo}: ${resumo}`);
  await recarregarMatriculas();
  if (Array.isArray(matriculasInseridas) && matriculasInseridas.length > 0) {
    const cadastradas = new Set(vinculos.map(({matricula}) => matricula));
    let selecionou = false;
    for (const matricula of matriculasInseridas) {
      if (cadastradas.has(matricula) && !selecionadas.has(matricula)) {
        selecionadas.add(matricula);
        selecionou = true;
      }
    }
    if (selecionou) renderizar();
  }
}

async function acompanharSemAnexo() {
  clearTimeout(timerAnexo);
  const estado = await api('/api/superlogica/sem-anexo');
  if (!estado) {
    consultandoSemAnexo = false;
    atualizarFormularioAnexo();
    return;
  }
  consultandoSemAnexo = Boolean(estado.ativo);
  atualizarFormularioAnexo();
  if (estado.ativo) {
    if (estado.condominio) {
      const etapa = estado.total ? ` (${estado.indice}/${estado.total})` : '';
      const pagina = estado.pagina ? ` · página ${estado.pagina}` : '';
      avisar('anexo-retorno', `Consultando ${estado.condominio}${etapa}${pagina}…`);
    } else {
      avisar('anexo-retorno', 'Consultando despesas sem anexo no Superlógica…');
    }
    timerAnexo = setTimeout(() => acompanharSemAnexo().catch(() => {
      avisar('anexo-retorno', 'A conexão local caiu. Recarregue a tela para acompanhar a consulta.', true);
      consultandoSemAnexo = false;
      atualizarFormularioAnexo();
    }), 1600);
    return;
  }
  if (estado.erro) {
    avisar('anexo-retorno', estado.erro, true);
    return;
  }
  if (!Array.isArray(estado.matriculas_selecionar)) return;
  await recarregarMatriculas();
  const cadastradas = new Set(vinculos.map(({matricula}) => matricula));
  selecionadas.clear();
  for (const matricula of estado.matriculas_selecionar) {
    if (cadastradas.has(matricula)) selecionadas.add(matricula);
  }
  renderizar();
  const mesRef = String(estado.mes || inputAnexoMes.value || '');
  const [aaaa, mm] = mesRef.split('-');
  const etiquetaMes = mm && aaaa ? `${mm}/${aaaa}` : mesRef || 'Mês selecionado';
  const totalDespesas = Number(estado.total_despesas_sem_anexo || 0);
  const rotuloMatriculas = selecionadas.size === 1 ? 'matrícula sem anexo selecionada' : 'matrículas sem anexo selecionadas';
  const rotuloDespesas = totalDespesas === 1 ? '1 despesa' : `${totalDespesas} despesas`;
  let mensagem = selecionadas.size > 0
    ? `${etiquetaMes}: ${selecionadas.size} ${rotuloMatriculas} (${rotuloDespesas}) · prontas para Buscar faturas.`
    : `${etiquetaMes}: nenhuma matrícula sem anexo selecionada (${rotuloDespesas}).`;
  if (estado.campo_anexo_detectado === false) {
    mensagem += ' A API não informou campo de anexo; todas as despesas de água do mês foram incluídas.';
  }
  if (Array.isArray(estado.falhas) && estado.falhas.length > 0) {
    mensagem += ` (${estado.falhas.length} ${estado.falhas.length === 1 ? 'condomínio com falha' : 'condomínios com falha'})`;
  }
  avisar('anexo-retorno', mensagem);
}

botaoAnexo.addEventListener('click', async () => {
  const mes = inputAnexoMes.value;
  if (consultandoSemAnexo || condominioSync.options.length < 2) return;
  if (!mes) {
    avisar('anexo-retorno', 'Informe o mês de vencimento.', true);
    return;
  }
  consultandoSemAnexo = true;
  atualizarFormularioAnexo();
  avisar('anexo-retorno', 'Iniciando consulta de despesas sem anexo…');
  try {
    await api('/api/superlogica/sem-anexo', 'POST', {mes});
    await acompanharSemAnexo();
  } catch (erro) {
    avisar('anexo-retorno', erro.message, true);
    consultandoSemAnexo = false;
    atualizarFormularioAnexo();
  }
});

porId('sync-form').addEventListener('submit', async (evento) => {
  evento.preventDefault();
  const condominio = condominioSync.value;
  if (!condominio || sincronizando) return;
  sincronizando = true;
  atualizarFormularioSync();
  porId('sync-pendencias').hidden = true;
  avisar('sync-retorno', 'Iniciando sincronização…');
  try {
    await api('/api/matriculas/sincronizar', 'POST', {condominio: Number(condominio), inicio: porId('sync-inicio').value, fim: porId('sync-fim').value});
    await acompanharSincronizacao();
  } catch (erro) {
    avisar('sync-retorno', erro.message, true);
    sincronizando = false;
    atualizarFormularioSync();
  }
});

api('/api/superlogica/status').then(async ({configurado}) => {
  porId('sync-conectar').hidden = configurado;
  if (!configurado) {
    avisar('sync-retorno', 'Conecte sua conta para importar as matrículas.');
    return;
  }
  avisar('sync-retorno', 'Carregando a lista de condomínios…');
  const registros = await api('/api/superlogica/condominios');
  const contagens = new Map();
  for (const registro of registros) {
    const chave = normalizarTexto(registro.nome);
    contagens.set(chave, (contagens.get(chave) || 0) + 1);
  }
  if (registros.length > 0) {
    condominioSync.append(new Option(`Todos os condomínios (${registros.length})`, '0'));
  }
  if (botaoSyncCancelar) {
    botaoSyncCancelar.addEventListener('click', async () => {
      botaoSyncCancelar.disabled = true;
      try {
        await api('/api/matriculas/sincronizar/cancelar', 'POST');
        avisar('sync-retorno', 'Cancelando sincronização após o condomínio atual…');
      } catch (erro) {
        avisar('sync-retorno', erro.message, true);
        botaoSyncCancelar.disabled = false;
      }
    });
  }

  for (const registro of registros) {
    condominiosSlMapa.set(String(registro.id), registro);
    const duplicado = (contagens.get(normalizarTexto(registro.nome)) || 0) > 1;
    const rotulo = duplicado ? `${registro.nome} (ID ${registro.id})` : registro.nome;
    condominioSync.append(new Option(rotulo, registro.id));
    if (selectCadastroSl) selectCadastroSl.append(new Option(rotulo, registro.id));
  }
  if (registros.length > 0) condominioSync.value = '0';
  atualizarFormularioSync();
  atualizarFormularioAnexo();
  avisar('sync-retorno', registros.length ? '' : 'Nenhum condomínio acessível na conta conectada.');
  if (registros.length > 0) {
    await api('/api/matriculas/sincronizar-auto', 'POST').catch(() => null);
  }
  await acompanharSincronizacao();
  await acompanharSemAnexo();
}).catch((erro) => avisar('sync-retorno', erro.message, true));

const formIa = porId('ia-form');
const inputIaChave = porId('ia-chave');
const botaoIaSalvar = porId('ia-salvar');
const botaoIaRemover = porId('ia-remover');
const badgeIa = porId('ia-badge');

function aplicarEstadoIa({configurado, modelo}) {
  if (badgeIa) {
    badgeIa.textContent = configurado ? `Ativo · ${modelo}` : 'Desativado';
    badgeIa.classList.toggle('ia-ativa', Boolean(configurado));
  }
  if (botaoIaRemover) botaoIaRemover.hidden = !configurado;
}

if (formIa) {
  api('/api/configuracao/ia')
    .then(aplicarEstadoIa)
    .catch(() => {});

  formIa.addEventListener('submit', async (evento) => {
    evento.preventDefault();
    const apiKey = inputIaChave ? inputIaChave.value.trim() : '';
    if (!apiKey) return;
    botaoIaSalvar.disabled = true;
    if (botaoIaRemover) botaoIaRemover.disabled = true;
    avisar('ia-retorno', 'Validando chave com o Google Gemini…');
    try {
      const dados = await api('/api/configuracao/ia', 'PUT', {api_key: apiKey});
      aplicarEstadoIa(dados);
      formIa.reset();
      avisar('ia-retorno', `Chave validada e salva com criptografia (${dados.modelo}).`);
    } catch (erro) {
      avisar('ia-retorno', erro.message, true);
    } finally {
      botaoIaSalvar.disabled = false;
      if (botaoIaRemover) botaoIaRemover.disabled = false;
    }
  });
}

const inputFaturasBusca = porId('faturas-salvas-busca');
const selectFaturasTipo = porId('faturas-salvas-tipo');
const checkFaturasHistorico = porId('faturas-salvas-historico');
const botaoFaturasAtualizar = porId('faturas-salvas-atualizar');
const botaoFaturasLimpar = porId('faturas-salvas-limpar');
const resumoFaturasSalvas = porId('faturas-salvas-resumo');
const wrapFaturasSalvas = porId('faturas-salvas-wrap');
const tbodyFaturasSalvas = porId('faturas-salvas-lista');
let timerFaturasSalvas = null;

function formatarCompetenciaCurta(ym) {
  if (!ym || !/^\d{4}-\d{2}$/.test(ym)) return '—';
  return `${ym.slice(5, 7)}/${ym.slice(0, 4)}`;
}

function formatarVencimentoIso(iso) {
  if (!iso || !/^\d{4}-\d{2}-\d{2}$/.test(iso)) return '—';
  return `${iso.slice(8, 10)}/${iso.slice(5, 7)}/${iso.slice(0, 4)}`;
}

async function consultarFaturasSalvas(forcarLista = false) {
  if (!inputFaturasBusca || !tbodyFaturasSalvas) return;
  const termo = inputFaturasBusca.value.trim();
  const tipo = selectFaturasTipo ? selectFaturasTipo.value : 'todos';
  const incluirHist = checkFaturasHistorico ? checkFaturasHistorico.checked : true;
  if (botaoFaturasLimpar) botaoFaturasLimpar.hidden = !termo;

  if (!termo && !forcarLista) {
    wrapFaturasSalvas.hidden = true;
    tbodyFaturasSalvas.replaceChildren();
    resumoFaturasSalvas.textContent =
      'Digite o nome do condomínio ou a matrícula para localizar e abrir os PDFs e comprovantes salvos (ou clique em Atualizar para listar todos).';
    return;
  }

  const params = new URLSearchParams({
    q: termo,
    tipo,
    incluir_historico: incluirHist ? 'true' : 'false',
  });
  resumoFaturasSalvas.textContent = 'Buscando arquivos salvos…';
  try {
    const dados = await api(`/api/faturas?${params.toString()}`);
    const itens = Array.isArray(dados.itens) ? dados.itens : [];
    tbodyFaturasSalvas.replaceChildren();

    if (!itens.length) {
      wrapFaturasSalvas.hidden = true;
      resumoFaturasSalvas.textContent = termo
        ? `Nenhuma fatura encontrada para "${termo}".`
        : 'Nenhuma fatura salva na pasta de destino.';
      return;
    }

    const sufixoLimite = dados.limite_atingido ? ` (exibindo os primeiros ${itens.length})` : '';
    const rotQtd = dados.total === 1 ? '1 arquivo encontrado' : `${dados.total} arquivos encontrados`;
    resumoFaturasSalvas.textContent = termo
      ? `${rotQtd} para "${termo}"${sufixoLimite}.`
      : `${rotQtd} na pasta de faturas${sufixoLimite}.`;

    const hojeIso = new Date().toISOString().slice(0, 10);
    for (const item of itens) {
      const tr = document.createElement('tr');

      const tdCondo = document.createElement('td');
      const strongCondo = document.createElement('strong');
      strongCondo.textContent = item.condominio;
      tdCondo.append(strongCondo);
      if (item.historico) {
        const badgeHist = document.createElement('span');
        badgeHist.className = 'origem-cadastro';
        badgeHist.textContent = 'Histórico';
        tdCondo.append(document.createTextNode(' '), badgeHist);
      }
      tr.append(tdCondo);

      const tdMat = document.createElement('td');
      const codeMat = document.createElement('code');
      codeMat.textContent = item.matricula || '—';
      tdMat.append(codeMat);
      tr.append(tdMat);

      const tdRef = document.createElement('td');
      const refTxt = formatarCompetenciaCurta(item.competencia);
      const vencTxt = formatarVencimentoIso(item.vencimento);
      const vencida = item.tipo === 'pdf' && Boolean(item.vencimento && item.vencimento < hojeIso);
      tdRef.textContent = `REF ${refTxt} · Venc. ${vencTxt}`;
      if (vencida) {
        const tagVenc = document.createElement('span');
        tagVenc.className = 'aviso-vencidas';
        tagVenc.textContent = 'Vencida';
        tdRef.append(document.createTextNode(' '), tagVenc);
      }
      tr.append(tdRef);

      const tdNome = document.createElement('td');
      const smallNome = document.createElement('small');
      smallNome.className = 'op-caminho';
      smallNome.textContent = item.nome;
      tdNome.append(smallNome);
      tr.append(tdNome);

      const tdAcoes = document.createElement('td');
      tdAcoes.className = 'acoes-fatura-salva';
      const urlBase = `/api/faturas/arquivo?caminho=${encodeURIComponent(item.caminho_rel)}`;

      const linkAbrir = document.createElement('a');
      linkAbrir.className = 'link-arquivo';
      linkAbrir.href = urlBase;
      linkAbrir.target = '_blank';
      linkAbrir.rel = 'noopener';
      linkAbrir.textContent = item.tipo === 'pdf' ? 'Abrir PDF' : 'Abrir TXT';

      const linkBaixar = document.createElement('a');
      linkBaixar.className = 'link-arquivo';
      linkBaixar.href = `${urlBase}&baixar=true`;
      linkBaixar.textContent = 'Baixar';

      tdAcoes.append(linkAbrir, linkBaixar);
      tr.append(tdAcoes);
      tbodyFaturasSalvas.append(tr);
    }
    wrapFaturasSalvas.hidden = false;
  } catch (erro) {
    wrapFaturasSalvas.hidden = true;
    resumoFaturasSalvas.textContent = erro.message;
  }
}

if (inputFaturasBusca) {
  inputFaturasBusca.addEventListener('input', () => {
    clearTimeout(timerFaturasSalvas);
    timerFaturasSalvas = setTimeout(() => consultarFaturasSalvas(false), 220);
  });
  inputFaturasBusca.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      clearTimeout(timerFaturasSalvas);
      consultarFaturasSalvas(true);
    }
  });
}
if (selectFaturasTipo) selectFaturasTipo.addEventListener('change', () => consultarFaturasSalvas(true));
if (checkFaturasHistorico) checkFaturasHistorico.addEventListener('change', () => consultarFaturasSalvas(true));
if (botaoFaturasAtualizar) botaoFaturasAtualizar.addEventListener('click', () => consultarFaturasSalvas(true));
if (botaoFaturasLimpar) {
  botaoFaturasLimpar.addEventListener('click', () => {
    inputFaturasBusca.value = '';
    consultarFaturasSalvas(false);
    inputFaturasBusca.focus();
  });
}

if (botaoIaRemover) {
  botaoIaRemover.addEventListener('click', async () => {
    if (!window.confirm('Remover a chave da API do Google Gemini salva neste computador?')) return;
    botaoIaRemover.disabled = true;
    botaoIaSalvar.disabled = true;
    try {
      const dados = await api('/api/configuracao/ia', 'DELETE');
      aplicarEstadoIa(dados);
      avisar('ia-retorno', 'Chave da API do Gemini removida.');
    } catch (erro) {
      avisar('ia-retorno', erro.message, true);
    } finally {
      botaoIaRemover.disabled = false;
      botaoIaSalvar.disabled = false;
    }
  });
}
